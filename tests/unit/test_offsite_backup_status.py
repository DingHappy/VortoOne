"""Desktop 看异地备份状态（docs/OFFSITE_BACKUP.md）：只给所有者，只看不改，不给对象名、摘要和密钥。"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from src.utils.state_dir import state_dir
from src.workflow import offsite_backup
from tests.unit.test_admin_audit_batch3 import people  # noqa: F401  (夹具)
from tests.unit.test_member_login import TOKEN, home  # noqa: F401  (夹具)

_VARS = ("VORTOONE_BACKUP_S3_ENDPOINT", "VORTOONE_BACKUP_S3_BUCKET", "VORTOONE_BACKUP_S3_REGION",
         "VORTOONE_BACKUP_S3_ACCESS_KEY_ID", "VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY", "VORTOONE_BACKUP_PUBLIC_KEY",
         "VORTOONE_BACKUP_OFFSITE", "VORTOONE_BACKUP_KEEP", "VORTOONE_BACKUP_HOUR", "VORTOONE_BACKUP_S3_PREFIX")


@pytest.fixture(autouse=True)
def _no_backup_settings(monkeypatch):
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


def _status(client, home):
    return client.get(f"{home['base']}/backup/offsite")


def _configure(monkeypatch):
    _pem, public = offsite_backup_keys()
    for name, value in {"VORTOONE_BACKUP_S3_ENDPOINT": "https://oss-cn-hangzhou.aliyuncs.com",
                        "VORTOONE_BACKUP_S3_BUCKET": "family-backups", "VORTOONE_BACKUP_S3_REGION": "cn-hangzhou",
                        "VORTOONE_BACKUP_S3_ACCESS_KEY_ID": "LTAI-access-id",
                        "VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY": "very-secret-storage-key",
                        "VORTOONE_BACKUP_PUBLIC_KEY": public}.items():
        monkeypatch.setenv(name, value)


def offsite_backup_keys():
    from src.utils.backup_crypto import generate_keypair
    return generate_keypair()


def test_off_by_default_and_says_so(home):
    answer = _status(home["owner"], home)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["state"] == "off" and body["paused"] is False
    assert body["backup"] is None and body["drill"] is None and body["running"] is False
    assert not (state_dir(home["root"]) / offsite_backup.STATE_FILE).exists()      # 看一眼不写任何记录


def test_paused_and_incomplete_are_told_apart(home, monkeypatch):
    _configure(monkeypatch)
    assert _status(home["owner"], home).json()["state"] == "on"
    monkeypatch.setenv("VORTOONE_BACKUP_OFFSITE", "off")
    body = _status(home["owner"], home).json()
    assert body["state"] == "off" and body["paused"] is True
    monkeypatch.delenv("VORTOONE_BACKUP_OFFSITE")
    monkeypatch.setenv("VORTOONE_BACKUP_PUBLIC_KEY", "not-a-key")
    body = _status(home["owner"], home).json()
    assert body["state"] == "incomplete" and "公钥" in body["problem"]


def test_the_last_runs_show_without_object_names_digests_or_keys(home, monkeypatch):
    _configure(monkeypatch)
    path = state_dir(home["root"]) / offsite_backup.STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "backup": {"ok": True, "at": "2026-12-14T03:05:00+00:00", "lastOk": "2026-12-14T03:05:00+00:00",
                   "failures": 0, "object": "vortoone-backups/home-1/vortoone-backup-x.vobak", "bytes": 1234,
                   "sha256": "ab" * 32, "removed": 1},
        "drill": {"ok": False, "at": "2026-12-13T03:15:00+00:00", "lastOk": "2026-12-06T03:15:00+00:00",
                  "failures": 2, "error": "存储里最新那份和上传时不一样",
                  "object": "vortoone-backups/home-1/vortoone-backup-y.vobak", "copies": 3},
        "uploads": [{"key": "vortoone-backups/home-1/x", "sha256": "cd" * 32}],
        "fullDrillRemindedAt": "2026-12-01T03:00:00+00:00"}), encoding="utf-8")
    body = _status(home["owner"], home).json()
    assert body["backup"] == {"ok": True, "at": "2026-12-14T03:05:00+00:00", "lastOk": "2026-12-14T03:05:00+00:00",
                              "failures": 0, "error": None, "bytes": 1234}
    assert body["drill"] == {"ok": False, "at": "2026-12-13T03:15:00+00:00", "lastOk": "2026-12-06T03:15:00+00:00",
                             "failures": 2, "error": "存储里最新那份和上传时不一样", "copies": 3}
    assert body["store"] == {"endpoint": "https://oss-cn-hangzhou.aliyuncs.com", "bucket": "family-backups",
                             "prefix": "vortoone-backups/"}
    assert body["fullDrillRemindedAt"] == "2026-12-01T03:00:00+00:00"
    text = json.dumps(body)
    for hidden in ("very-secret-storage-key", "LTAI-access-id", "ab" * 32, "cd" * 32, ".vobak", "home-1"):
        assert hidden not in text


@pytest.mark.parametrize("who", ["admin", "viewer", "plain"])
def test_only_the_owner_sees_it(home, people, who):
    answer = _status(people[who], home)
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "forbidden"     # 不是「缺证明」


def test_the_owner_needs_proof(home):
    from src.web.auth import SESSION_COOKIE
    stranger = TestClient(home["app"], headers={"Origin": "https://elsewhere.example"})
    stranger.cookies.set(SESSION_COOKIE, TOKEN)
    answer = _status(stranger, home)
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "owner_proof_required"


def test_not_through_the_phone(home, monkeypatch):
    from src.web.routers.app_api import workspace
    monkeypatch.setattr(workspace, "_via_bridge", lambda request: True)
    assert _status(home["owner"], home).status_code == 403
