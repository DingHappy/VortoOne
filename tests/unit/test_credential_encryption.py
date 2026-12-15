"""凭据加密存储（docs/CREDENTIAL_ENCRYPTION.md，主人 2026-12-14 定）。

主密钥在家目录外的钥匙文件里；正式装的自动加密已有的明文凭据；家备份里只有密文、没有钥匙。
钥匙不见了或不对：读不出来、改不了，绝不拿空记录或新钥匙的密文把原来的冲掉。
"""
from __future__ import annotations

import base64
import json
import os
import tarfile
from pathlib import Path

import pytest

from src.utils import secret_box
from src.utils.state_dir import state_dir
from src.web import app_credentials, provider_keys
from src.workflow.members.mailboxes import MailboxError, Mailboxes

MODEL_KEY = "sk-model-key-that-must-not-leak-123"
GIPHY_KEY = "giphy0123456789abcdefABCDEF012345"
MAIL_CODE = "mailbox-auth-code-must-not-leak"


def _credentials() -> dict:
    return {"credentials": [{"id": "cred-0123456789ab", "label": "中转站", "key": MODEL_KEY, "status": "active",
                             "endpoint": {"baseURL": "https://relay.example/v1",
                                          "models": [{"id": "relay-model",
                                                      "prices": {"input": 1.0, "output": 2.0}}]}}],
            "default": None}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """一个装好的服务器：家在 <安装目录>/home，钥匙在 <安装目录>/master.key。凭据先是明文（升级前的样子）。"""
    install = tmp_path / "install"
    root = install / "home"
    state = state_dir(str(root))
    state.mkdir(parents=True)
    (state / "model_credentials.json").write_text(json.dumps(_credentials()), encoding="utf-8")
    (state / "provider_keys.json").write_text(json.dumps({"giphy": GIPHY_KEY}), encoding="utf-8")
    mailbox = Mailboxes(str(root)).add(Mailboxes.connection(
        {"preset": "custom", "address": "team@example.com", "password": MAIL_CODE, "imapHost": "imap.example.com"}),
        "owner")
    assert MAIL_CODE.encode() in (state / "members/mailboxes.json").read_bytes()     # 升级前：明文
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", str(install / "master.key"))
    monkeypatch.setenv("VORTOONE_MASTER_KEY", "")
    return {"root": str(root), "state": state, "key": install / "master.key", "mailbox": mailbox["id"]}


def _raw(home, name):
    return (home["state"] / name).read_bytes()


def _readable(home):
    endpoints = app_credentials.endpoint_credentials(home["root"])
    giphy = provider_keys.read(home["root"])
    return endpoints, giphy


# ── 默认不加密（没配钥匙位置：开发、测试） ────────────────────────────────────────────────────────────

def test_without_a_key_location_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", "")
    root = str(tmp_path / "dev")
    path = state_dir(root) / "provider_keys.json"
    provider_keys.update(root, lambda data: data.__setitem__("giphy", GIPHY_KEY))
    assert json.loads(path.read_text())["giphy"] == GIPHY_KEY
    assert secret_box.prepare(root)["state"] == "off"
    assert json.loads(path.read_text())["giphy"] == GIPHY_KEY
    assert oct(path.stat().st_mode & 0o777) == "0o600"


# ── 升级后第一次启动：生成钥匙，把明文加密 ────────────────────────────────────────────────────────────

def test_first_start_makes_a_key_outside_the_home_and_seals_what_is_there(home):
    state = secret_box.prepare(home["root"])
    assert state["state"] == "on"
    assert state["files"] == {"model_credentials.json": "sealed", "provider_keys.json": "sealed",
                              "mailboxes.json": "sealed"}
    key = home["key"]
    assert key.is_file() and oct(key.stat().st_mode & 0o777) == "0o600"
    assert not key.resolve().is_relative_to(home["state"].parent.resolve())
    assert len(base64.b64decode(key.read_text().strip())) == 32
    for name, secret in (("model_credentials.json", MODEL_KEY), ("provider_keys.json", GIPHY_KEY),
                         ("members/mailboxes.json", MAIL_CODE)):
        blob = _raw(home, name)
        assert blob.startswith(secret_box.MAGIC) and secret.encode() not in blob
        assert oct((home["state"] / name).stat().st_mode & 0o777) == "0o600"
    endpoints, (keys, ok) = _readable(home)
    assert endpoints[0][3] == MODEL_KEY and ok and keys["giphy"] == GIPHY_KEY
    assert Mailboxes(home["root"]).get(home["mailbox"])["password"] == MAIL_CODE


def test_starting_again_keeps_the_key_and_the_files(home):
    secret_box.prepare(home["root"])
    key, sealed = home["key"].read_bytes(), _raw(home, "model_credentials.json")
    assert secret_box.prepare(home["root"])["state"] == "on"
    assert home["key"].read_bytes() == key and _raw(home, "model_credentials.json") == sealed


def test_saving_writes_sealed_and_every_reader_still_reads(home):
    from src.llm.prices import price_table
    secret_box.prepare(home["root"])
    provider_keys.update(home["root"], lambda data: data.__setitem__("voice", {"key": "voice-secret-key"}))
    assert b"voice-secret-key" not in _raw(home, "provider_keys.json")
    assert provider_keys.read(home["root"])[0]["voice"] == {"key": "voice-secret-key"}
    assert any("relay-model" in name for name in price_table(home["root"]))      # 美元总闸读单价
    data = _credentials()
    data["credentials"][0]["key"] = "sk-another-model-key-456"
    app_credentials._write(home["root"], data)
    assert b"sk-another-model-key-456" not in _raw(home, "model_credentials.json")
    assert _readable(home)[0][0][3] == "sk-another-model-key-456"
    mailboxes = Mailboxes(home["root"])
    mailboxes.update(home["mailbox"], {}, password="a-new-mailbox-auth-code")
    assert b"a-new-mailbox-auth-code" not in _raw(home, "members/mailboxes.json")
    assert mailboxes.get(home["mailbox"])["password"] == "a-new-mailbox-auth-code"


def test_a_broken_plain_file_is_not_sealed(home):
    (home["state"] / "provider_keys.json").write_text("{not json", encoding="utf-8")
    assert secret_box.prepare(home["root"])["files"]["provider_keys.json"] == "plain"
    assert provider_keys.read(home["root"]) == ({}, False)


# ── 钥匙不见了、不对 ──────────────────────────────────────────────────────────────────────────────────

def test_a_lost_key_is_not_replaced_and_nothing_is_overwritten(home):
    secret_box.prepare(home["root"])
    home["key"].unlink()
    before = {name: _raw(home, name) for name in secret_box.SEALED_STATE_FILES}
    state = secret_box.prepare(home["root"])
    assert state["state"] == "key_missing" and not home["key"].exists()   # 有密文就不生成新钥匙
    with pytest.raises(app_credentials.CredentialError) as caught:
        app_credentials.listing(home["root"])
    assert caught.value.code == "credentials.locked" and caught.value.status == 409
    assert provider_keys.read(home["root"]) == ({}, False)
    with pytest.raises(secret_box.SecretBoxError):
        provider_keys.update(home["root"], lambda data: data.__setitem__("giphy", "new"))
    with pytest.raises(app_credentials.CredentialError):
        app_credentials._write(home["root"], {"credentials": [], "default": None})
    mailboxes = Mailboxes(home["root"])
    for attempt in (lambda: mailboxes.get(home["mailbox"]), mailboxes.accounts,
                    lambda: mailboxes.update(home["mailbox"], {}, password="new-code"),
                    lambda: mailboxes.remove(home["mailbox"])):
        with pytest.raises(MailboxError) as refused:
            attempt()
        assert refused.value.status == 503 and MAIL_CODE not in str(refused.value)
    assert {name: _raw(home, name) for name in secret_box.SEALED_STATE_FILES} == before


def test_another_key_cannot_read_or_overwrite(home):
    secret_box.prepare(home["root"])
    before = _raw(home, "provider_keys.json")
    home["key"].write_text(base64.b64encode(os.urandom(32)).decode() + "\n")
    assert secret_box.status(home["root"])["state"] == "wrong_key"
    assert provider_keys.read(home["root"]) == ({}, False)
    with pytest.raises(secret_box.SecretBoxError) as named:
        secret_box.read_json(home["state"] / "provider_keys.json")
    assert named.value.code == "wrong_key"                         # 说「钥匙不对」，不说「文件坏了」
    with pytest.raises(secret_box.SecretBoxError) as caught:
        provider_keys.update(home["root"], lambda data: data.__setitem__("giphy", "new"))
    assert caught.value.code == "wrong_key"
    assert _raw(home, "provider_keys.json") == before


def test_putting_the_old_key_back_restores_everything(home):
    secret_box.prepare(home["root"])
    saved = home["key"].read_bytes()
    home["key"].unlink()
    assert secret_box.prepare(home["root"])["state"] == "key_missing"
    home["key"].write_bytes(saved)
    os.chmod(home["key"], 0o600)
    assert secret_box.prepare(home["root"])["state"] == "on"
    assert _readable(home)[0][0][3] == MODEL_KEY


# ── 密文本身 ──────────────────────────────────────────────────────────────────────────────────────────

def test_a_sealed_file_moved_to_another_name_does_not_open(home):
    secret_box.prepare(home["root"])
    sealed = _raw(home, "model_credentials.json")
    (home["state"] / "provider_keys.json").write_bytes(sealed)
    with pytest.raises(secret_box.SecretBoxError) as caught:
        secret_box.read_json(home["state"] / "provider_keys.json")
    assert caught.value.code == "damaged"


def test_a_changed_byte_is_caught(home):
    secret_box.prepare(home["root"])
    blob = bytearray(_raw(home, "model_credentials.json"))
    blob[-1] ^= 1
    (home["state"] / "model_credentials.json").write_bytes(bytes(blob))
    with pytest.raises(secret_box.SecretBoxError) as caught:
        secret_box.read_json(home["state"] / "model_credentials.json")
    assert caught.value.code == "damaged"


def test_each_save_is_sealed_afresh(home):
    secret_box.prepare(home["root"])
    path = home["state"] / "provider_keys.json"
    secret_box.write_json(path, {"giphy": GIPHY_KEY})
    first = path.read_bytes()
    secret_box.write_json(path, {"giphy": GIPHY_KEY})
    assert path.read_bytes() != first


# ── 钥匙文件 ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("damage", ["group_readable", "symlink", "directory", "not_base64", "short"])
def test_a_key_file_that_is_not_private_or_not_a_key_is_refused(home, tmp_path, damage):
    good = base64.b64encode(os.urandom(32)).decode()
    if damage == "directory":
        home["key"].mkdir(mode=0o700)
    elif damage == "symlink":
        real = tmp_path / "real.key"
        real.write_text(good)
        os.chmod(real, 0o600)
        home["key"].symlink_to(real)
    else:
        text = {"not_base64": "this is not a key!!", "short": base64.b64encode(b"x" * 16).decode()}.get(damage, good)
        home["key"].write_text(text)
        os.chmod(home["key"], 0o640 if damage == "group_readable" else 0o600)
    assert secret_box.prepare(home["root"])["state"] == "bad_key"
    assert json.loads(_raw(home, "model_credentials.json"))["credentials"][0]["key"] == MODEL_KEY   # 没动


def test_a_host_can_hand_over_the_key_itself(home, monkeypatch):
    """宿主从系统钥匙串里取出来放进 VORTOONE_MASTER_KEY（Desktop 用），不生成文件。"""
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", "")
    monkeypatch.setenv("VORTOONE_MASTER_KEY", base64.b64encode(os.urandom(32)).decode())
    assert secret_box.prepare(home["root"])["state"] == "on"
    assert not home["key"].exists()
    assert MODEL_KEY.encode() not in _raw(home, "model_credentials.json")
    assert _readable(home)[0][0][3] == MODEL_KEY


# ── 备份、子进程、启动 ────────────────────────────────────────────────────────────────────────────────

def test_a_home_backup_holds_ciphertext_and_no_key(home, tmp_path):
    from src.workflow import home_backup
    secret_box.prepare(home["root"])
    made = home_backup.backup(home["root"], str(tmp_path / "backups"), keep=1)
    with tarfile.open(made["path"]) as archive:
        names = archive.getnames()
        blob = b"".join(archive.extractfile(m).read() for m in archive.getmembers() if m.isfile())
    assert not any(name.endswith("master.key") for name in names)
    assert MODEL_KEY.encode() not in blob and GIPHY_KEY.encode() not in blob
    assert home["key"].read_bytes() not in blob


def test_the_key_never_reaches_child_processes(monkeypatch):
    from src.sandbox.policy import child_env
    monkeypatch.setenv("VORTOONE_MASTER_KEY", "a2V5")
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", "/srv/master.key")
    env = child_env()
    assert "VORTOONE_MASTER_KEY" not in env and "VORTOONE_MASTER_KEY_FILE" not in env


def test_status_says_where_the_key_is_but_not_the_key(home):
    secret_box.prepare(home["root"])
    text = json.dumps(secret_box.status(home["root"]))
    assert str(home["key"]) in text and home["key"].read_text().strip() not in text


def test_the_server_tells_the_owner_when_the_key_is_lost(home, monkeypatch):
    from src.scheduling import notices
    from src.web.runtime import _prepare_secrets
    told = []
    monkeypatch.setattr(notices, "record_notice", lambda root, text, **kw: told.append(text))
    _prepare_secrets(home["root"])
    assert told == []
    home["key"].unlink()
    _prepare_secrets(home["root"])
    assert len(told) == 1 and "master.key" in told[0]


@pytest.mark.parametrize("now", ["no_key_configured", "another_key"])
def test_a_write_never_replaces_ciphertext_it_cannot_open(home, monkeypatch, now):
    """存盘这一层自己也守着：不靠先读失败，明文或新钥匙的密文都不能盖掉打不开的密文。"""
    secret_box.prepare(home["root"])
    path = home["state"] / "provider_keys.json"
    before = path.read_bytes()
    if now == "no_key_configured":
        monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", "")
    else:
        monkeypatch.setenv("VORTOONE_MASTER_KEY", base64.b64encode(os.urandom(32)).decode())
    with pytest.raises(secret_box.SecretBoxError) as caught:
        secret_box.write_json(path, {"giphy": "replacement"})
    assert caught.value.code == ("key_missing" if now == "no_key_configured" else "wrong_key")
    assert path.read_bytes() == before


async def test_the_server_seals_before_anything_starts(home, monkeypatch):
    """服务启动时，在宿主运行时（任务、IM、例行工作）起来之前，凭据已经是密文、且读得出来。

    走 web 的启动流程本身；把这几样换成替身，免得改动进程级的状态、带到同一进程里后面的用例：
    宿主运行时和共享 runner（真的宿主会把 runner 绑到这个临时家），以及登记模型端点（真的会把端点写进
    进程环境变量，2026-12-14 CI 上就漏到了用同一个凭据 id 的用例里）。"""
    import contextlib
    from src.gateway import runtime as gateway_runtime
    from src.web import runtime as web_runtime
    from src.web.routers import tasks

    class Started(Exception):
        pass

    seen = {}

    def apply(root, **_kw):                   # 登记模型端点那一刻：凭据已经是密文，而且读得出来
        seen["raw"] = _raw(home, "model_credentials.json")
        seen["endpoints"] = app_credentials.endpoint_credentials(root)

    @contextlib.asynccontextmanager
    async def host(root, **_kw):
        seen["host"] = True
        raise Started
        yield  # pragma: no cover

    monkeypatch.setattr(gateway_runtime, "runtime_lifespan", host)
    monkeypatch.setattr(app_credentials, "apply", apply)
    monkeypatch.setattr(tasks, "get_runner", lambda: None)
    monkeypatch.chdir(home["root"])
    with pytest.raises(Started):
        async with web_runtime.runtime_lifespan():
            pass  # pragma: no cover
    assert seen["host"] and MODEL_KEY.encode() not in seen["raw"] and seen["raw"].startswith(secret_box.MAGIC)
    assert seen["endpoints"][0][3] == MODEL_KEY


# ── 主密钥找不回来：挪开读不出来的，重新填 ──────────────────────────────────────────────────────────────

def test_a_home_that_was_sealed_but_has_no_key_set_up_says_so(home, monkeypatch):
    """原来配过主密钥、现在环境里没了：不能报「没开」（那样启动时不会提醒所有者）。"""
    secret_box.prepare(home["root"])
    monkeypatch.setenv("VORTOONE_MASTER_KEY_FILE", "")
    state = secret_box.status(home["root"])
    assert state["state"] == "key_missing" and state["problem"]
    assert sorted(secret_box.unreadable(home["root"])) == sorted(secret_box.SEALED_STATE_FILES)


def test_setting_aside_keeps_the_old_files_and_lets_the_owner_start_again(home):
    secret_box.prepare(home["root"])
    old_key = secret_box.load_key()
    before = {name: _raw(home, name) for name in secret_box.SEALED_STATE_FILES}
    home["key"].unlink()
    assert secret_box.status(home["root"])["state"] == "key_missing"

    result = secret_box.set_aside(home["root"])
    assert sorted(result["setAside"]) == sorted(secret_box.SEALED_STATE_FILES)
    assert result["state"] == "on" and home["key"].is_file()               # 家里没有密文了：生成新钥匙
    folder = Path(result["folder"])
    assert folder.parent == home["state"] / secret_box.ASIDE_DIR
    assert oct(folder.stat().st_mode & 0o777) == "0o700"
    assert oct(folder.parent.stat().st_mode & 0o777) == "0o700"
    for name, blob in before.items():
        kept = folder / name
        assert kept.read_bytes() == blob and not (home["state"] / name).exists()     # 原样挪走，不删
        assert secret_box.open_sealed(blob, old_key, kept.name)                      # 找回旧钥匙还能解开

    # 重新填：都能存，存的是新钥匙的密文
    app_credentials._write(home["root"], _credentials())
    provider_keys.update(home["root"], lambda data: data.__setitem__("giphy", GIPHY_KEY))
    Mailboxes(home["root"]).add(Mailboxes.connection(
        {"preset": "custom", "address": "again@example.com", "password": "new-code", "imapHost": "imap.example.com"}),
        "owner")
    assert _readable(home)[0][0][3] == MODEL_KEY and secret_box.unreadable(home["root"]) == []
    assert secret_box.status(home["root"])["state"] == "on"


def test_only_what_cannot_be_opened_is_set_aside(home):
    secret_box.prepare(home["root"])
    other = os.urandom(32)
    (home["state"] / "provider_keys.json").write_bytes(
        secret_box.seal(json.dumps({"giphy": "other"}).encode(), other, "provider_keys.json"))
    assert secret_box.status(home["root"])["state"] == "wrong_key"
    assert secret_box.unreadable(home["root"]) == ["provider_keys.json"]
    model_before = _raw(home, "model_credentials.json")
    result = secret_box.set_aside(home["root"])
    assert result["setAside"] == ["provider_keys.json"] and result["state"] == "on"
    assert _raw(home, "model_credentials.json") == model_before                # 读得出来的不动
    assert _readable(home)[0][0][3] == MODEL_KEY


def test_nothing_is_set_aside_while_the_key_file_itself_is_broken(home):
    """钥匙文件坏了：先修它。挪开凭据也写不进去，还会让找回旧钥匙后少一份可用的。"""
    secret_box.prepare(home["root"])
    before = {name: _raw(home, name) for name in secret_box.SEALED_STATE_FILES}
    home["key"].write_text("not a key\n")
    result = secret_box.set_aside(home["root"])
    assert result["state"] == "bad_key" and result["setAside"] == []
    assert {name: _raw(home, name) for name in secret_box.SEALED_STATE_FILES} == before
    assert not (home["state"] / secret_box.ASIDE_DIR).exists()


def test_setting_aside_twice_keeps_both_sets(home, monkeypatch):
    secret_box.prepare(home["root"])
    home["key"].unlink()
    first = secret_box.set_aside(home["root"])
    provider_keys.update(home["root"], lambda data: data.__setitem__("giphy", GIPHY_KEY))
    home["key"].unlink()
    monkeypatch.setattr(secret_box.time, "strftime", lambda *_a: Path(first["folder"]).name)   # 同一秒再挪一次
    second = secret_box.set_aside(home["root"])
    assert second["setAside"] == ["provider_keys.json"] and second["folder"] != first["folder"]
    assert (Path(first["folder"]) / "provider_keys.json").exists()
    assert (Path(second["folder"]) / "provider_keys.json").exists()


def test_the_command_lists_first_and_moves_only_when_told(home, monkeypatch, capsys):
    from src import runtime_entry
    monkeypatch.chdir(home["root"])
    monkeypatch.setattr(runtime_entry, "prepare_runtime", lambda: None)
    secret_box.prepare(home["root"])
    home["key"].unlink()
    assert runtime_entry.main(["secrets-reset"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert sorted(listed["wouldSetAside"]) == sorted(secret_box.SEALED_STATE_FILES)
    assert all((home["state"] / name).exists() for name in secret_box.SEALED_STATE_FILES)
    assert runtime_entry.main(["secrets-reset", "--yes"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert done["ok"] and sorted(done["setAside"]) == sorted(secret_box.SEALED_STATE_FILES)
    assert not any((home["state"] / name).exists() for name in secret_box.SEALED_STATE_FILES)
