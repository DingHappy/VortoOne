"""统一只读在办事项投影（Framework Review 5.2）离线契约测试。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.gateway.work_projection import collect_work_projection, render_work_status
from src.scheduling import work_status
from src.workflow.workbench.personal_goals import PersonalGoals

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


def test_projection_empty_workspace_is_structured_and_clean(tmp_path):
    proj = collect_work_projection(str(tmp_path), now=NOW)
    data = proj.to_dict()
    assert data["generatedAt"] == "2026-11-30T09:00:00Z"
    assert data["counts"] == {
        "waiting": 0,
        "goals": 0,
        "live": 0,
        "scheduleTrouble": 0,
        "unavailable": 0,
    }
    assert data["unavailable"] == []
    assert "codex" not in data                                         # Codex 观察已按 ADR-035 删除


def test_projection_collects_structured_items_and_matches_work_status_render(tmp_path, monkeypatch):
    root = str(tmp_path)
    goal = PersonalGoals(root).create(
        {
            "request_id": "req-proj-1",
            "objective": "发布周报",
            "acceptance_criteria": ["已发给团队"],
            "next_action": "汇总指标",
        },
        origin="owner",
    )
    moment = NOW + timedelta(minutes=1)

    proj = collect_work_projection(root, now=moment)
    data = proj.to_dict()

    assert "dispatches" not in data                                    # 任务单已按 ADR-034 删除
    assert [item["id"] for item in data["goals"]] == [goal["id"]]
    assert data["counts"]["live"] == 1

    # work_status 文本输出与统一投影渲染完全一致
    assert render_work_status(proj) == work_status.work_status(root, now=moment)


def test_projection_isolates_broken_source(tmp_path, monkeypatch):
    root = str(tmp_path)

    def broken(self):
        raise OSError("corrupt goal store")

    monkeypatch.setattr(PersonalGoals, "list", broken)
    proj = collect_work_projection(root, now=NOW)
    data = proj.to_dict()
    assert data["unavailable"] == ["个人目标"]
    assert data["counts"]["unavailable"] == 1
    rendered = render_work_status(proj)
    assert "暂时读不到：个人目标" in rendered
