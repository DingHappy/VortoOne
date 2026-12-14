"""审计导出与保留期限（ADR-037 第 2 步第 4 项，主人 2026-12-14 定）。

- 导出：CSV 与 JSON Lines 都给；能看审计的就能导出，范围同审计页（看审计的管理员只有团队审计）；
  按时间段读全台账（含归档），不只是审计页那最近一段；每次导出本身记一笔团队审计，只记时间段、格式、条数。
- 保留：所有者可改，6 个月到 7 年；缩短不当场删。
"""
import csv
import io
import json

import pytest

from src.gateway import audit
from src.gateway.audit import append_audit, audit_snapshot, record_tool_audit
from src.utils.state_dir import state_dir
from src.web import app_audit
from tests.unit.test_admin_audit_batch3 import SECRET_PATH, _id, _rows, people  # noqa: F401  (people 是夹具)
from tests.unit.test_member_login import ORIGIN, home  # noqa: F401  (home 是夹具)

WIDE = {"since": "2000-01-01", "until": "2099-12-31"}


def _export(client, home, fmt="csv", **query):
    return client.get(f"{home['base']}/audit/export", params={"format": fmt, **WIDE, **query})


def _csv_rows(answer):
    text = answer.content.decode("utf-8")
    assert text.startswith("﻿")                                 # Excel 要 BOM 才认中文
    return list(csv.DictReader(io.StringIO(text[1:])))


def _jsonl_rows(answer):
    return [json.loads(line) for line in answer.text.splitlines() if line]


def _decision(root, ts, label):
    assert append_audit(root, {"category": "decision", "ts": ts, "session": f"s-{label}", "mode": "build",
                               "operation": f"op-{label}", "decision": "allowed", "tainted": False})


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("viewer", True), ("plain", False)])
def test_whoever_can_see_the_audit_can_export_it(home, people, who, allowed):
    for fmt in ("csv", "jsonl"):
        assert _export(people[who], home, fmt).status_code == (200 if allowed else 403)


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_an_admin_exports_only_the_team_part(home, people, who):
    record_tool_audit(home["root"], session="staff:helper", mode="build", name="read_file",
                      args={"path": SECRET_PATH}, result="...")
    assert people["admin"].post(f"{home['base']}/roles", json={"name": "值班"}).status_code == 200
    owners = _jsonl_rows(_export(home["owner"], home, "jsonl"))
    assert any(row["action"] == "tool.call" for row in owners)
    for fmt in ("csv", "jsonl"):
        answer = _export(people[who], home, fmt)
        assert answer.status_code == 200 and SECRET_PATH not in answer.text
    rows = _jsonl_rows(_export(people[who], home, "jsonl"))
    assert any(row["action"] == "role.created" for row in rows)
    assert all(row["action"] != "tool.call" and not row["action"].startswith("approval.") for row in rows)


def test_the_files_are_what_they_say(home, people):
    assert people["admin"].post(f"{home['base']}/roles", json={"name": "值班"}).status_code == 200
    answer = _export(home["owner"], home, "csv")
    assert answer.headers["content-type"].startswith("text/csv")
    assert answer.headers["content-disposition"] == 'attachment; filename="audit-2000-01-01-to-2099-12-31.csv"'
    assert answer.headers["cache-control"] == "no-store"
    rows = _csv_rows(answer)
    assert list(rows[0]) == list(app_audit.CSV_COLUMNS)
    [made] = [row for row in rows if row["action"] == "role.created" and row["actorName"] == "管理员"]
    assert made["actorName"] == "管理员" and json.loads(made["details"])["item"] == "space.manage_posts"
    jsonl = _export(home["owner"], home, "jsonl")
    assert jsonl.headers["content-type"].startswith("application/x-ndjson")
    later = [row["id"] for row in _jsonl_rows(jsonl)]
    assert later[:-1] == [row["id"] for row in rows]           # 同样的行、同样的顺序，旧的在前
    assert _jsonl_rows(jsonl)[-1]["action"] == "audit.exported"  # 多出来的是刚才那次 CSV 导出


def test_a_cell_that_looks_like_a_formula_is_not_one(home):
    """工具名、参数、名字都可能是别人写的：表格软件会执行以 = + - @ 开头的单元格（CSV 注入）。"""
    record_tool_audit(home["root"], session="owner-chat", mode="build", name="=HYPERLINK(\"http://x\")",
                      args={}, result="")
    [row] = [row for row in _csv_rows(_export(home["owner"], home)) if row["action"] == "tool.call"]
    assert row["targetId"].startswith("'=")


def test_the_period_reads_the_whole_ledger_oldest_first(home, tmp_path):
    """归档到别的月份的也读得到；时间段两头都算；旧的在前。审计页只读最近那一段，导出读全。"""
    for month in ("2026-01", "2026-02", "2026-03", "2026-04"):
        for day in ("01", "28"):
            _decision(home["root"], f"{month}-{day}T10:00:00+00:00", f"{month}-{day}")
    assert len(list((state_dir(home["root"]) / "audit-archive").iterdir())) >= 3
    answer = _export(home["owner"], home, "jsonl", since="2026-02-01", until="2026-03-28")
    assert answer.status_code == 200, answer.text
    assert answer.headers["x-audit-export"] == "current"
    rows = [row for row in _jsonl_rows(answer) if row["action"].startswith("approval.")]
    assert [row["at"][:10] for row in rows] == ["2026-02-01", "2026-02-28", "2026-03-01", "2026-03-28"]


def test_too_many_rows_are_cut_and_say_so(home, monkeypatch):
    monkeypatch.setattr(app_audit, "EXPORT_MAX_ROWS", 3)
    for day in range(1, 6):
        _decision(home["root"], f"2026-05-{day:02d}T10:00:00+00:00", f"d{day}")
    answer = _export(home["owner"], home, "jsonl", since="2026-05-01", until="2026-05-31")
    assert answer.headers["x-audit-export"] == "truncated"
    assert [row["at"][:10] for row in _jsonl_rows(answer)] == ["2026-05-01", "2026-05-02", "2026-05-03"]


def test_an_export_is_itself_recorded_without_its_content(home, people):
    record_tool_audit(home["root"], session="owner-chat", mode="build", name="read_file",
                      args={"path": SECRET_PATH}, result="...")
    before = len(audit_snapshot(home["root"], 500)["entries"])
    answer = _export(people["viewer"], home, "csv", since="2026-01-01", until="2099-12-31")
    assert answer.status_code == 200
    assert len(audit_snapshot(home["root"], 500)["entries"]) == before + 1
    [row] = [r for r in _rows(home["owner"], home) if r["action"] == "audit.exported"]
    assert row["actor"]["id"] == _id(people["viewer"])
    assert row["details"]["export"] == {"since": "2026-01-01", "until": "2099-12-31", "format": "csv",
                                        "rows": len(_csv_rows(answer)), "scope": "team"}
    # 看审计的人也看得到有人导出过（团队审计）
    assert any(r["action"] == "audit.exported" for r in _rows(people["viewer"], home))


def test_a_refused_export_is_not_recorded(home, people):
    before = len(audit_snapshot(home["root"], 500)["entries"])
    assert _export(people["plain"], home).status_code == 403
    assert _export(home["owner"], home, "xlsx").status_code == 400
    assert len(audit_snapshot(home["root"], 500)["entries"]) == before


@pytest.mark.parametrize("query", [{"format": "xlsx"}, {"since": "2026-13-01"}, {"since": "2026-02-30"},
                                   {"since": "2026-03-01", "until": "2026-02-01"}, {"since": "26-01-01"},
                                   {"kind": "everything"}])
def test_a_bad_query_is_refused(home, query):
    answer = home["owner"].get(f"{home['base']}/audit/export", params={"format": "csv", **WIDE, **query})
    assert answer.status_code == 400, answer.text


def test_without_a_period_it_is_the_last_30_days():
    from datetime import date
    assert app_audit.export_range("", "", today=date(2026, 12, 14)) == ("2026-11-15", "2026-12-14")


# ── 保留期限 ──────────────────────────────────────────────────────────────────────────────────────────

def _retention(client, home):
    return client.get(f"{home['base']}/audit/retention")


def test_who_sees_and_who_changes_the_retention(home, people, monkeypatch):
    monkeypatch.delenv("VORTOONE_AUDIT_RETENTION_MONTHS", raising=False)
    assert _retention(home["owner"], home).json() == {"months": 6, "source": "default", "min": 6, "max": 84,
                                                      "canChange": True}
    for who in ("admin", "viewer"):
        answer = _retention(people[who], home)
        assert answer.status_code == 200 and answer.json()["canChange"] is False
        assert people[who].put(f"{home['base']}/audit/retention", json={"months": 12}).status_code == 403
    assert _retention(people["plain"], home).status_code == 403
    assert _retention(home["owner"], home).json()["months"] == 6


def test_the_owner_changes_it_and_it_is_recorded(home, people):
    answer = home["owner"].put(f"{home['base']}/audit/retention", json={"months": 24}, headers=ORIGIN)
    assert answer.status_code == 200, answer.text
    assert answer.json()["months"] == 24 and answer.json()["source"] == "setting"
    assert _retention(people["viewer"], home).json()["months"] == 24
    [row] = [r for r in _rows(people["viewer"], home) if r["action"] == "audit.retention_set"]
    assert row["details"]["retention"] == {"from": 6, "to": 24}
    # 同样的值再存一次不再记
    assert home["owner"].put(f"{home['base']}/audit/retention", json={"months": 24},
                             headers=ORIGIN).status_code == 200
    assert len([r for r in _rows(home["owner"], home) if r["action"] == "audit.retention_set"]) == 1


@pytest.mark.parametrize("body, status", [({"months": 5}, 400), ({"months": 85}, 400), ({"months": "12"}, 422),
                                          ({"months": 12.5}, 422), ({"months": True}, 422), ({}, 422),
                                          ({"months": 12, "x": 1}, 422)])
def test_out_of_range_or_not_a_number_is_refused(home, body, status):
    answer = home["owner"].put(f"{home['base']}/audit/retention", json=body, headers=ORIGIN)
    assert answer.status_code == status, answer.text
    assert _retention(home["owner"], home).json()["months"] == 6


def test_the_owners_setting_wins_over_the_environment_and_drives_pruning(home, monkeypatch):
    monkeypatch.setenv("VORTOONE_AUDIT_RETENTION_MONTHS", "6")
    audit.set_retention(home["root"], 7)
    assert audit.retention(home["root"])["source"] == "setting"
    for month in range(1, 12):                                        # 2026-01 … 2026-11
        _decision(home["root"], f"2026-{month:02d}-15T10:00:00+00:00", f"m{month}")
    kept = sorted(path.name for path in (state_dir(home["root"]) / "audit-archive").iterdir())
    assert kept == [f"audit-2026-{month:02d}.log" for month in range(4, 11)]      # 当月之前 7 个月


def test_shortening_does_not_delete_on_the_spot(home):
    audit.set_retention(home["root"], 24)
    for month in range(1, 12):
        _decision(home["root"], f"2025-{month:02d}-15T10:00:00+00:00", f"m{month}")
    archived = sorted(path.name for path in (state_dir(home["root"]) / "audit-archive").iterdir())
    audit.set_retention(home["root"], 6)
    assert sorted(path.name for path in (state_dir(home["root"]) / "audit-archive").iterdir()) == archived


def test_an_unreadable_setting_keeps_the_default_rather_than_deleting(home, monkeypatch):
    monkeypatch.delenv("VORTOONE_AUDIT_RETENTION_MONTHS", raising=False)
    path = state_dir(home["root"]) / "audit-retention.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    for broken in ("not json", '{"months": 0}', '{"months": "1"}', "[]"):
        path.write_text(broken, encoding="utf-8")
        assert audit.retention(home["root"]) == {"months": 6, "source": "default", "min": 6, "max": 84}


def test_the_page_filters_apply_to_the_export(home, people):
    record_tool_audit(home["root"], session="owner-chat", mode="build", name="read_file", args={}, result="")
    assert people["admin"].post(f"{home['base']}/roles", json={"name": "值班"}).status_code == 200
    tools = _jsonl_rows(_export(home["owner"], home, "jsonl", kind="tool"))
    assert tools and all(row["action"] == "tool.call" for row in tools)
    admin = _id(people["admin"])
    theirs = _jsonl_rows(_export(home["owner"], home, "jsonl", actorType="person", actorId=admin))
    assert theirs and all(row["actor"]["id"] == admin for row in theirs)
