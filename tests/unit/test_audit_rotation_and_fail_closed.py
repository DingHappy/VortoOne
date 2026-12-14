"""审计日志按月/容量轮转、保留期清理、写失败告警与高风险动作 fail-closed（Framework Review 8.13）。"""
from __future__ import annotations

import json
import pytest

from src.agents.gate import AUDIT_FAILED_REASON, make_confirm_gate
from src.agents.tool import PreparedToolCall, Tool
from src.agents.tool_runtime import invoke_tool_handler
from src.agents.trust import DELIVER, IRREVERSIBLE, WRITE
from src.gateway import audit, host_health
from src.scheduling import notices
from src.utils.state_dir import state_dir


KEPT = ("nov", "oct", "sep", "aug", "jul", "jun", "may")      # 新的在前：当月加保留的 6 个月归档


def test_monthly_rotation_prunes_expired_archives_and_reads_seamlessly(tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setenv("VORTOONE_AUDIT_RETENTION_MONTHS", "6")
    audit._reset_health_for_tests(root)

    # 跨 9 个月写入：2026-03 -> … -> 2026-11
    for month, label in (
        ("2026-03", "mar"),
        ("2026-04", "apr"),
        ("2026-05", "may"),
        ("2026-06", "jun"),
        ("2026-07", "jul"),
        ("2026-08", "aug"),
        ("2026-09", "sep"),
        ("2026-10", "oct"),
        ("2026-11", "nov"),
    ):
        assert audit.append_audit(
            root,
            {
                "category": "decision",
                "ts": f"{month}-15T10:00:00+00:00",
                "session": f"s-{label}",
                "mode": "build",
                "operation": f"op-{label}",
                "decision": "allowed",
                "tainted": False,
            },
        )

    archive_dir = state_dir(root) / "audit-archive"
    archived_names = sorted(p.name for p in archive_dir.iterdir() if p.is_file())
    # 当前 2026-11，保留 6 个月（cutoff = 2026-05）：03、04 被清理，05～10 保留
    assert archived_names == [f"audit-2026-{month:02d}.log" for month in range(5, 11)]

    # 活跃文件里只有当月记录
    active_lines = (state_dir(root) / "audit.log").read_text(encoding="utf-8").splitlines()
    assert len(active_lines) == 1
    assert json.loads(active_lines[0])["operation"] == "op-nov"

    # audit_snapshot 与 approval_history 跨活跃+归档无缝读取
    snap = audit.audit_snapshot(root, limit=10)
    assert snap["status"] == "current"
    assert [row["operation"] for row in snap["entries"]] == [f"op-{label}" for label in KEPT]

    hist = audit.approval_history(root)
    assert hist["status"] == "current"
    assert [row["session"] for row in hist["entries"]] == [f"s-{label}" for label in reversed(KEPT)]

    # host_health 统计把归档体积也纳入 audit 台账
    health = host_health.snapshot(root)
    assert health["audit"]["archiveFiles"] == 6
    assert health["audit"]["archiveBytes"] > 0
    assert health["storage"]["ledgers"]["audit"] == (
        health["audit"]["activeBytes"] + health["audit"]["archiveBytes"]
    )


def test_size_rotation_preserves_chunks_and_newest_first_order(tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setenv("VORTOONE_AUDIT_MAX_BYTES", "4096")
    audit._reset_health_for_tests(root)

    # 在同一个月内写入足够多条以触发至少两次按容量轮转
    for idx in range(45):
        assert audit.append_audit(
            root,
            {
                "category": "event",
                "ts": f"2026-11-20T00:{idx // 60:02d}:{idx % 60:02d}+00:00",
                "session": "bulk",
                "mode": "build",
                "event": f"ev-{idx:02d}",
                "data": {"note": "x" * 160},
            },
        )

    archive_dir = state_dir(root) / "audit-archive"
    archived = sorted(p.name for p in archive_dir.iterdir() if p.is_file())
    assert "audit-2026-11.log" in archived
    assert any(name.startswith("audit-2026-11.") and name != "audit-2026-11.log" for name in archived)

    snap = audit.audit_snapshot(root, limit=45)
    assert snap["status"] == "current"
    events = [row["event"] for row in snap["entries"]]
    assert events == [f"ev-{i:02d}" for i in range(44, -1, -1)]


def test_consecutive_write_failures_notify_once_surface_in_host_health_and_recover(tmp_path, monkeypatch):
    root = str(tmp_path)
    audit._reset_health_for_tests(root)

    broadcasts: list[str] = []
    monkeypatch.setattr(notices, "_notice_broadcaster", broadcasts.append)

    # 把 audit.log 建为目录，稳定触发跨平台 OSError，不依赖 chmod 权限语义
    blocking = state_dir(root) / "audit.log"
    blocking.mkdir(parents=True)

    assert audit.append_audit(root, {"category": "event", "event": "fail-1"}) is False
    assert audit.append_audit(root, {"category": "event", "event": "fail-2"}) is False
    assert broadcasts == []

    # 第 2 次失败已经能在 host_health 看到 error 与告警
    h2 = host_health.snapshot(root)
    assert h2["status"] == "error"
    assert h2["audit"]["consecutiveFailures"] == 2
    assert any("审计日志连续写入失败" in w for w in h2["warnings"])

    # 第 3 次达到阈值：通知主人一次（台账 + WS 广播）
    assert audit.append_audit(root, {"category": "event", "event": "fail-3"}) is False
    assert len(broadcasts) == 1
    assert "审计日志连续写入失败 3 次" in broadcasts[0]
    saved_notices = notices.load_notices(root, limit=5)
    assert any(row.get("source") == "audit-health" for row in saved_notices)

    # 第 4 次连续失败不再重复刷屏通知
    assert audit.append_audit(root, {"category": "event", "event": "fail-4"}) is False
    assert len(broadcasts) == 1
    assert audit.audit_health(root)["consecutiveFailures"] == 4
    assert audit.audit_health(root)["totalFailures"] == 4

    # 恢复可写：清零连续失败计数，host_health 回到 ok
    blocking.rmdir()
    assert audit.append_audit(root, {"category": "event", "event": "ok-1"}) is True
    h_ok = host_health.snapshot(root)
    assert h_ok["audit"]["consecutiveFailures"] == 0
    assert h_ok["audit"]["status"] == "ok"
    assert not any("审计日志" in w for w in h_ok["warnings"])

    # 下一次新的故障周期（再次连续失败 3 次）应能重新通知一次
    (state_dir(root) / "audit.log").unlink()
    blocking.mkdir()
    for i in range(3):
        assert audit.append_audit(root, {"category": "event", "event": f"again-{i}"}) is False
    assert len(broadcasts) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DELIVER, IRREVERSIBLE])
async def test_high_risk_actions_fail_closed_when_audit_write_fails(tmp_path, kind):
    root = str(tmp_path)
    audit._reset_health_for_tests(root)
    (state_dir(root) / "audit.log").mkdir(parents=True)

    executed = False

    async def ask_yes(_msg, _kind=None):
        return True

    def on_decision(op, ok, tainted):
        return audit.record_decision_audit(
            root, session="s1", mode="build", operation=op, decision=ok, tainted=tainted
        )

    gate = make_confirm_gate(ask_yes, can_ask_human=True, on_decision=on_decision)

    async def prepare(_args):
        async def apply():
            nonlocal executed
            executed = True
            return "sent"

        return PreparedToolCall(apply, f"执行高风险操作（{kind}）？", kind, denied_result="用户取消")

    async def _unused(_args):
        return "unused"

    tool = Tool(
        name=f"test_{kind}",
        description="high risk test",
        args={},
        handler=_unused,
        read_only=False,
        operation_kind=kind,
        prepare=prepare,
        confirm=gate,
    )

    result = await invoke_tool_handler(tool, {})
    assert executed is False
    assert getattr(result, "status", None) == "blocked"
    assert AUDIT_FAILED_REASON in str(getattr(result, "text", result))


@pytest.mark.asyncio
async def test_non_high_risk_write_still_proceeds_when_audit_fails_and_high_risk_succeeds_when_writable(tmp_path):
    root = str(tmp_path)
    audit._reset_health_for_tests(root)
    blocking = state_dir(root) / "audit.log"
    blocking.mkdir(parents=True)

    async def ask_yes(_msg, _kind=None):
        return True

    def on_decision(op, ok, tainted):
        return audit.record_decision_audit(
            root, session="s1", mode="build", operation=op, decision=ok, tainted=tainted
        )

    gate = make_confirm_gate(ask_yes, can_ask_human=True, on_decision=on_decision)

    # 普通 WRITE 在审计写失败时不阻塞正常产品工作（仅记录失败计数）
    assert await gate("写入本地草稿", WRITE) is True
    assert audit.audit_health(root)["consecutiveFailures"] == 1

    # 恢复可写后，DELIVER 与 IRREVERSIBLE 正常放行并落盘
    blocking.rmdir()
    assert await gate("发送对外消息", DELIVER) is True
    assert await gate("删除制品", IRREVERSIBLE) is True
    assert audit.audit_health(root)["consecutiveFailures"] == 0
    rows = audit.audit_snapshot(root, limit=10)["entries"]
    assert [r["operation_kind"] for r in rows[:2]] == [IRREVERSIBLE, DELIVER]


@pytest.mark.asyncio
async def test_legacy_none_returning_on_decision_keeps_compatibility_for_high_risk():
    seen: list[tuple[str, bool]] = []

    async def ask_yes(_msg, _kind=None):
        return True

    def legacy_printer(op, ok, _tainted):
        seen.append((op, ok))
        return None

    gate = make_confirm_gate(ask_yes, can_ask_human=True, on_decision=legacy_printer)
    assert await gate("对外发送", DELIVER) is True
    assert seen == [("对外发送", True)]


@pytest.mark.parametrize(("raw", "months"), [("1", 6), ("2", 6), ("12", 12), ("999", 84), ("x", 6), ("", 6)])
def test_retention_from_the_environment_never_goes_below_six_months(tmp_path, monkeypatch, raw, months):
    """主人 2026-12-14 定：最少 6 个月（网络日志留存不少于六个月），最多 7 年；环境变量也守这条。"""
    monkeypatch.setenv("VORTOONE_AUDIT_RETENTION_MONTHS", raw)
    assert audit.retention(str(tmp_path))["months"] == months
