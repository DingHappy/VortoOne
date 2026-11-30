"""常驻主机健康快照（src/gateway/host_health.py）与 vc doctor 集成单测。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.gateway import doctor, host_health
from src.scheduling import notices, ops_heartbeats

T0 = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)


def test_clean_workspace_reports_ok_and_no_warnings(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    for key in (
        "VORTOONE_DAILY_TOKEN_LIMIT",
        "VORTOONE_DAILY_USD_LIMIT",
        "VORTOONE_MONTHLY_USD_LIMIT",
        "VORTOONE_BG_DAILY_TOKEN_LIMIT",
        "VORTOONE_BG_DAILY_USD_LIMIT",
    ):
        monkeypatch.delenv(key, raising=False)

    snap = host_health.snapshot(str(tmp_path), now=T0)
    assert snap["status"] == "ok"
    assert snap["warnings"] == []
    assert snap["patrols"] == {"total": 0, "failing": 0, "severe": 0, "items": []}
    assert snap["heartbeats"] == {"total": 0, "ok": 0, "failed": 0, "overdue": 0, "items": []}
    assert snap["notifications"] == {"undelivered": 0, "quietHeld": 0}
    assert snap["spendingCap"]["status"] == "ok"
    assert snap["spendingCap"]["active"] is False

    check = doctor._check_host_health(str(tmp_path))
    assert check.name == "host-health" and check.level == "ok"


def test_patrol_failures_and_undelivered_notices_degrade_then_error(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    patrols_file = tmp_path / ".vortoone" / "dispatches" / "patrols.json"
    patrols_file.parent.mkdir(parents=True)
    patrols_file.write_text(json.dumps({
        "calendar-watch": {
            "last_run": T0.isoformat(),
            "last_ok": (T0 - timedelta(hours=1)).isoformat(),
            "last_status": "failed",
            "failures": 1,
            "last_error": "TimeoutError",
        }
    }), encoding="utf-8")
    notices.queue_undelivered(str(tmp_path), "待补发通知", source="cron:test")
    notices.hold_for_quiet(str(tmp_path), "安静时段暂存", source="cron:quiet")

    snap = host_health.snapshot(str(tmp_path), now=T0)
    assert snap["status"] == "degraded"
    assert snap["patrols"]["failing"] == 1 and snap["patrols"]["severe"] == 0
    assert snap["notifications"] == {"undelivered": 1, "quietHeld": 1}
    assert any("后台巡检最近失败" in w for w in snap["warnings"])
    assert any("1 条通知尚未送达" in w for w in snap["warnings"])
    assert doctor._check_host_health(str(tmp_path)).level == "warn"

    # 连续失败达到 3 次升级为 error
    patrols_file.write_text(json.dumps({
        "calendar-watch": {
            "last_run": T0.isoformat(),
            "last_status": "timed_out",
            "failures": 3,
            "last_error": "TimeoutError",
        }
    }), encoding="utf-8")
    severe = host_health.snapshot(str(tmp_path), now=T0)
    assert severe["status"] == "error"
    assert severe["patrols"]["severe"] == 1
    assert doctor._check_host_health(str(tmp_path)).level == "fail"


def test_overdue_and_failed_ops_heartbeats_surface_as_error_without_mutating_state(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    ops_heartbeats.record(str(tmp_path), "assistant-backup", ok=True, text="ok", expect_hours=26, now=T0)
    ops_heartbeats.record(str(tmp_path), "assistant-backup-drill", ok=False, text="db corrupt", expect_hours=192, now=T0)
    before = (tmp_path / ".vortoone" / "ops_heartbeats.json").read_text(encoding="utf-8")

    snap = host_health.snapshot(str(tmp_path), now=T0 + timedelta(hours=30))
    assert snap["status"] == "error"
    assert snap["heartbeats"]["failed"] == 1
    assert snap["heartbeats"]["overdue"] == 1
    assert any("assistant-backup-drill" in w for w in snap["warnings"])
    assert any("assistant-backup" in w for w in snap["warnings"])
    # 只读：绝不修改运维心跳文件
    assert (tmp_path / ".vortoone" / "ops_heartbeats.json").read_text(encoding="utf-8") == before


def test_storage_skips_symlinks_and_flags_oversized_ledgers(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x" * 1024)
    state = tmp_path / ".vortoone"
    state.mkdir()
    (state / "audit.log").write_bytes(b"a" * 512)
    (state / "escape-link").symlink_to(outside)

    monkeypatch.setattr(host_health, "LEDGER_WARN_BYTES", 256)
    snap = host_health.snapshot(str(tmp_path), now=T0)
    assert snap["storage"]["ledgers"]["audit"] == 512
    assert snap["storage"]["stateDirBytes"] == 512   # 跳过符号链接，不算入外部文件
    assert snap["storage"]["oversizedLedgers"] == ["audit"]
    assert snap["status"] == "degraded"
    assert any("台账体积偏大" in w for w in snap["warnings"])


def test_invalid_spending_cap_config_surfaces_as_error_in_health_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    monkeypatch.setenv("VORTOONE_DAILY_USD_LIMIT", "not-a-number")
    snap = host_health.snapshot(str(tmp_path), now=T0)
    assert snap["status"] == "error"
    assert snap["spendingCap"]["status"] == "error"
    assert any("花费总闸异常" in w for w in snap["warnings"])
    assert doctor._check_host_health(str(tmp_path)).level == "fail"
