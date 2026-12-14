"""定时异地备份与恢复演练（ADR-037 第 2 步第 4 项，主人 2026-12-14 定，docs/OFFSITE_BACKUP.md）。

默认不开；开了以后每天加密给所有者的公钥、传到 S3 兼容存储，每周自动演练核对异地那份完整，每月提醒在有私钥的
电脑上做完整演练。存储用本机的假 S3（127.0.0.1，路径风格），测试不联网。
"""
from __future__ import annotations

import hashlib
import io
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape

import pytest

from src.utils import backup_crypto as crypto
from src.utils.s3_client import EMPTY_SHA256, S3, S3Error, signature_v4
from src.utils.state_dir import state_dir
from src.workflow import home_backup
from src.workflow import offsite_backup as offsite

SECRET = "sk-very-secret-model-key-123"
BUCKET = "backups"


# ── 假 S3 ────────────────────────────────────────────────────────────────────────────────────────────

class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.requests: list[tuple[str, str]] = []
        self.fail_put = False
        self.short_head = False
        store = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _key(self) -> str:
                path = unquote(urlsplit(self.path).path)
                assert path.startswith(f"/{BUCKET}")
                return path[len(BUCKET) + 2:]

            def _send(self, status: int, body: bytes = b"", headers=None) -> None:
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _signed(self) -> bool:
                return self.headers.get("authorization", "").startswith("AWS4-HMAC-SHA256 Credential=AK/")

            def do_PUT(self):
                store.requests.append(("PUT", self.path))
                body = self.rfile.read(int(self.headers["content-length"]))
                if not self._signed():
                    return self._send(403, b"<Error><Code>AccessDenied</Code></Error>")
                if store.fail_put:
                    return self._send(500, b"<Error><Code>InternalError</Code></Error>")
                if hashlib.sha256(body).hexdigest() != self.headers["x-amz-content-sha256"]:
                    return self._send(400, b"<Error><Code>XAmzContentSHA256Mismatch</Code></Error>")
                store.objects[self._key()] = body
                self._send(200)

            def do_GET(self):
                store.requests.append(("GET", self.path))
                query = parse_qs(urlsplit(self.path).query)
                if query.get("list-type") == ["2"]:
                    prefix = query.get("prefix", [""])[0]
                    rows = "".join(
                        f"<Contents><Key>{escape(key)}</Key><Size>{len(value)}</Size>"
                        f"<LastModified>2026-12-14T00:00:00.000Z</LastModified></Contents>"
                        for key, value in sorted(store.objects.items()) if key.startswith(prefix))
                    body = (f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                            f"<IsTruncated>false</IsTruncated>{rows}</ListBucketResult>").encode()
                    return self._send(200, body)
                key = self._key()
                if key not in store.objects:
                    return self._send(404, b"<Error><Code>NoSuchKey</Code></Error>")
                self._send(200, store.objects[key])

            def do_HEAD(self):
                key = self._key()
                self.send_response(200 if key in store.objects else 404)
                size = len(store.objects.get(key, b"")) - (1 if store.short_head else 0)
                self.send_header("Content-Length", str(size))
                self.end_headers()

            def do_DELETE(self):
                store.requests.append(("DELETE", self.path))
                store.objects.pop(self._key(), None)
                self._send(204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_address[1]}"

    def client(self) -> S3:
        return S3(endpoint=self.endpoint, bucket=BUCKET, region="cn-test", access_key="AK", secret_key="SK",
                  path_style=True)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def s3():
    fake = FakeS3()
    yield fake
    fake.close()


@pytest.fixture
def keys(tmp_path):
    pem, public = crypto.generate_keypair()
    return {"pem": pem, "public": public}


@pytest.fixture
def home(tmp_path, monkeypatch, s3, keys):
    root = tmp_path / "home"
    state = state_dir(str(root))
    state.mkdir(parents=True)
    (state / "credentials.json").write_text(json.dumps({"model": SECRET}), encoding="utf-8")
    (state / "notes.md").write_text("家里的笔记\n", encoding="utf-8")
    for name, value in {"VORTOONE_BACKUP_S3_ENDPOINT": s3.endpoint, "VORTOONE_BACKUP_S3_BUCKET": BUCKET,
                        "VORTOONE_BACKUP_S3_REGION": "cn-test", "VORTOONE_BACKUP_S3_ACCESS_KEY_ID": "AK",
                        "VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY": "SK", "VORTOONE_BACKUP_S3_PATH_STYLE": "1",
                        "VORTOONE_BACKUP_PUBLIC_KEY": keys["public"]}.items():
        monkeypatch.setenv(name, value)
    for name in ("VORTOONE_BACKUP_OFFSITE", "VORTOONE_BACKUP_KEEP", "VORTOONE_BACKUP_HOUR",
                 "VORTOONE_BACKUP_S3_PREFIX"):
        monkeypatch.delenv(name, raising=False)
    return str(root)


# ── 加密 ─────────────────────────────────────────────────────────────────────────────────────────────

def _seal(data: bytes, public: str, chunk: int = 8) -> bytes:
    out = io.BytesIO()
    crypto.encrypt_stream(io.BytesIO(data), out, public, chunk=chunk)
    return out.getvalue()


def _open(blob: bytes, pem: bytes) -> bytes:
    out = io.BytesIO()
    crypto.decrypt_stream(io.BytesIO(blob), out, pem)
    return out.getvalue()


@pytest.mark.parametrize("size", [0, 1, 7, 8, 9, 16, 25])
def test_any_size_goes_round(keys, size):
    data = (b"PLAINTEXT-" * 3)[:size]
    blob = _seal(data, keys["public"])
    assert _open(blob, keys["pem"]) == data
    assert size < 8 or data not in blob


def test_each_backup_is_sealed_differently(keys):
    assert _seal(b"same", keys["public"]) != _seal(b"same", keys["public"])


def test_another_key_cannot_open_it(keys):
    other, _public = crypto.generate_keypair()
    with pytest.raises(crypto.BackupCryptoError):
        _open(_seal(b"secret data here", keys["public"]), other)


@pytest.mark.parametrize("damage", ["flip", "drop_last", "drop_middle", "swap", "header", "append"])
def test_a_changed_cut_or_reordered_file_is_refused(keys, damage):
    blob = bytearray(_seal(b"A" * 8 + b"B" * 8 + b"C" * 5, keys["public"]))
    head, size = len(crypto.MAGIC) + 43, 8 + 16
    chunks = [bytes(blob[head + i:head + i + size]) for i in range(0, len(blob) - head, size)]
    if damage == "flip":
        blob[-1] ^= 1
    elif damage == "drop_last":
        blob = blob[:head] + b"".join(chunks[:-1])
    elif damage == "drop_middle":
        blob = blob[:head] + chunks[0] + chunks[2]
    elif damage == "swap":
        blob = blob[:head] + chunks[1] + chunks[0] + chunks[2]
    elif damage == "header":
        blob[len(crypto.MAGIC) + 40] ^= 1
    else:
        blob += b"\0" * 24
    with pytest.raises(crypto.BackupCryptoError):
        _open(bytes(blob), keys["pem"])


def test_not_a_backup_is_named_as_such(keys):
    assert not crypto.looks_like_backup(io.BytesIO(b"PK\x03\x04 zip file"))
    assert crypto.looks_like_backup(io.BytesIO(_seal(b"x", keys["public"])))
    with pytest.raises(crypto.BackupCryptoError, match="文件头"):
        _open(b"PK\x03\x04 zip file" * 10, keys["pem"])


@pytest.mark.parametrize("public", ["", "abc", "zz" * 32, "00" * 31])
def test_a_bad_public_key_is_refused(public):
    with pytest.raises(crypto.BackupCryptoError):
        crypto.check_public_key(public)


def test_the_private_key_names_its_public_key(keys):
    assert crypto.public_key_of(keys["pem"]) == keys["public"]


# ── 存储 ─────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("query, headers, signature", [
    # AWS Signature V4 文档里 S3 的两个示例（GET Object 带 Range、GET Bucket 列表），密钥是文档里的示例密钥
    ({}, {"Range": "bytes=0-9"}, "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"),
    ({"max-keys": "2", "prefix": "J"}, {}, "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"),
])
def test_signing_matches_the_aws_examples(query, headers, signature):
    signed = signature_v4(method="GET", host="examplebucket.s3.amazonaws.com",
                          path="/test.txt" if not query else "/", query=query, headers=headers,
                          payload_hash=EMPTY_SHA256, access_key="AKIAIOSFODNN7EXAMPLE",
                          secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1",
                          now=datetime(2013, 5, 24, tzinfo=timezone.utc))
    assert signed["authorization"].endswith(f"Signature={signature}")


@pytest.mark.parametrize("endpoint, allow, ok", [
    ("https://oss-cn-hangzhou.aliyuncs.com", False, True), ("http://127.0.0.1:9000", False, True),
    ("http://minio.lan:9000", False, False), ("http://minio.lan:9000", True, True),
    ("https://host/path", False, False), ("ftp://host", False, False)])
def test_only_https_unless_loopback_or_allowed(endpoint, allow, ok):
    make = lambda: S3(endpoint=endpoint, bucket="b", region="r", access_key="a", secret_key="s",  # noqa: E731
                      allow_http=allow)
    if ok:
        make()
    else:
        with pytest.raises(S3Error):
            make()


def test_the_client_round_trips_and_lists(s3, tmp_path):
    client = s3.client()
    source = tmp_path / "a.bin"
    source.write_bytes(b"hello" * 1000)
    digest = client.put_file("x/y z.bin", source)
    assert client.head("x/y z.bin") == 5000 and client.head("nope") is None
    copy = tmp_path / "b.bin"
    assert client.get_to_file("x/y z.bin", copy) == digest and copy.read_bytes() == source.read_bytes()
    assert [item.key for item in client.list("x/")] == ["x/y z.bin"]
    client.delete("x/y z.bin")
    assert client.list("x/") == []


def test_an_error_names_the_code_not_the_secret(s3, tmp_path):
    s3.fail_put = True
    source = tmp_path / "a.bin"
    source.write_bytes(b"x")
    with pytest.raises(S3Error) as caught:
        s3.client().put_file("k", source)
    assert caught.value.status == 500 and caught.value.code == "InternalError"
    assert "SK" not in str(caught.value)


# ── 默认不开 ──────────────────────────────────────────────────────────────────────────────────────────

def test_off_unless_configured(tmp_path, monkeypatch):
    for name in ("VORTOONE_BACKUP_S3_ENDPOINT", "VORTOONE_BACKUP_PUBLIC_KEY", "VORTOONE_BACKUP_OFFSITE"):
        monkeypatch.delenv(name, raising=False)
    assert offsite.settings()["state"] == "off"
    from src.scheduling.offsite_duty import run_due
    assert run_due(str(tmp_path)) == []
    assert not state_dir(str(tmp_path)).exists()                   # 连记录都不写


def test_off_switch_pauses_with_the_settings_kept(home, s3, monkeypatch):
    monkeypatch.setenv("VORTOONE_BACKUP_OFFSITE", "off")
    assert offsite.settings()["state"] == "off" and offsite.settings()["paused"] is True
    from src.scheduling.offsite_duty import run_due
    assert run_due(home, datetime(2026, 12, 14, 12, tzinfo=timezone.utc)) == []
    assert s3.requests == []
    with pytest.raises(offsite.OffsiteError, match="没开"):
        offsite.backup(home)


def test_incomplete_settings_are_told_once(home, monkeypatch):
    from src.scheduling import notices
    from src.scheduling.offsite_duty import run_due
    told = []
    monkeypatch.setattr(notices, "record_notice", lambda root, text, **_kw: told.append(text))
    monkeypatch.setenv("VORTOONE_BACKUP_PUBLIC_KEY", "not-a-key")
    assert offsite.settings()["state"] == "incomplete"
    assert run_due(home) == ["incomplete"] and run_due(home) == ["incomplete"]
    assert len(told) == 1 and "公钥" in told[0]


# ── 备份、演练、恢复 ──────────────────────────────────────────────────────────────────────────────────

def test_a_backup_lands_sealed_and_comes_back_whole(home, s3, keys, tmp_path):
    made = offsite.backup(home)
    assert made["object"].startswith(offsite.home_folder(home)) and made["object"].endswith(".vobak")
    sealed = s3.objects[made["object"][len(""):]]
    assert SECRET.encode() not in sealed and b"credentials.json" not in sealed     # 存储里只有密文
    assert hashlib.sha256(sealed).hexdigest() == made["sha256"]
    got = offsite.fetch(home, keys["pem"], str(tmp_path / "back.tar.gz"))
    assert home_backup.verify(got["path"])["files"] >= 2
    restored = tmp_path / "restored"
    state_dir(str(restored)).mkdir(parents=True)
    home_backup.restore(str(restored), got["path"])
    assert json.loads((state_dir(str(restored)) / "credentials.json").read_text())["model"] == SECRET


def test_only_the_newest_copies_are_kept(home, s3, monkeypatch):
    monkeypatch.setenv("VORTOONE_BACKUP_KEEP", "2")
    start = datetime(2026, 12, 1, 4, tzinfo=timezone.utc)
    for day in range(4):
        offsite.backup(home, now=start + timedelta(days=day))
    names = sorted(key.rsplit("/", 1)[1] for key in s3.objects)
    assert names == ["vortoone-backup-20261203T040000Z.vobak", "vortoone-backup-20261204T040000Z.vobak"]


def test_pruning_never_touches_what_is_not_ours(home, s3, monkeypatch):
    monkeypatch.setenv("VORTOONE_BACKUP_KEEP", "1")
    folder = offsite.home_folder(home)
    s3.objects[folder + "readme.txt"] = b"keep me"
    s3.objects[offsite.prefix() + "other-home/vortoone-backup-20200101T000000Z.vobak"] = b"theirs"
    offsite.backup(home, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    offsite.backup(home, now=datetime(2026, 12, 2, tzinfo=timezone.utc))
    assert folder + "readme.txt" in s3.objects
    assert offsite.prefix() + "other-home/vortoone-backup-20200101T000000Z.vobak" in s3.objects


def test_no_plaintext_is_left_behind(home, s3, tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    offsite.backup(home)
    assert list(scratch.iterdir()) == []


def test_the_drill_catches_a_swapped_or_missing_copy(home, s3, keys):
    made = offsite.backup(home)
    assert offsite.drill(home)["ok"] is True
    s3.objects[made["object"]] = _seal(b"something else", keys["public"])        # 换成另一份同格式的
    with pytest.raises(offsite.OffsiteError, match="不一样"):
        offsite.drill(home)
    s3.objects[made["object"]] = b"garbage"
    with pytest.raises(offsite.OffsiteError, match="格式"):
        offsite.drill(home)
    s3.objects.clear()
    with pytest.raises(offsite.OffsiteError, match="没有"):
        offsite.drill(home)
    assert offsite.load(home)["drill"]["failures"] == 3


def test_the_full_drill_needs_the_right_private_key(home, s3, keys):
    offsite.backup(home)
    result = offsite.full_drill(home, keys["pem"])
    assert result["ok"] is True and result["files"] >= 2
    other, _public = crypto.generate_keypair()
    with pytest.raises(crypto.BackupCryptoError):
        offsite.full_drill(home, other)


def test_a_damaged_inner_archive_fails_the_full_drill(home, s3, keys):
    made = offsite.backup(home)
    s3.objects[made["object"]] = _seal(b"\x1f\x8b not really gzip", keys["public"])
    with pytest.raises(home_backup.BackupError):
        offsite.full_drill(home, keys["pem"])


def test_a_new_server_can_fetch_the_broken_ones_backup(home, s3, keys, tmp_path):
    made = offsite.backup(home)
    old_home = made["object"][len(offsite.prefix()):].split("/", 1)[0]
    fresh = tmp_path / "fresh"
    state_dir(str(fresh)).mkdir(parents=True)
    rows = offsite.listing(str(fresh), home="*")
    assert [row["object"] for row in rows] == [made["object"]]
    got = offsite.fetch(str(fresh), keys["pem"], str(tmp_path / "x.tar.gz"), home=old_home)
    assert home_backup.verify(got["path"])["files"] >= 2
    with pytest.raises(offsite.OffsiteError, match="已经存在"):
        offsite.fetch(str(fresh), keys["pem"], got["path"], home=old_home)


# ── 值班：什么时候跑、怎么告诉主人 ────────────────────────────────────────────────────────────────────

def _at(hour: int, day: int = 14) -> datetime:
    """本机时间 12 月 ``day`` 日 ``hour`` 点（备份按本机时间几点以后跑）。"""
    return datetime(2026, 12, day, hour).astimezone()


def test_once_a_day_after_the_hour_and_retry_after_three_hours():
    assert not offsite.backup_due({}, _at(2), 3)
    assert offsite.backup_due({}, _at(3), 3)
    done = {"backup": {"ok": True, "at": _at(3).isoformat(), "lastOk": _at(3).isoformat()}}
    assert not offsite.backup_due(done, _at(23), 3)
    assert offsite.backup_due(done, _at(3, day=15), 3)
    failed = {"backup": {"ok": False, "at": _at(4).isoformat()}}
    assert not offsite.backup_due(failed, _at(6), 3) and offsite.backup_due(failed, _at(7), 3)


def test_a_drill_each_week_once_something_was_uploaded():
    now = _at(12)
    assert not offsite.drill_due({}, now)
    ok = {"backup": {"lastOk": now.isoformat()}}
    assert offsite.drill_due(ok, now)
    assert not offsite.drill_due({**ok, "drill": {"at": (now - timedelta(days=6)).isoformat()}}, now)
    assert offsite.drill_due({**ok, "drill": {"at": (now - timedelta(days=7)).isoformat()}}, now)


def test_the_duty_backs_up_drills_reminds_and_reports(home, s3, monkeypatch):
    from src.scheduling import notices, ops_heartbeats
    from src.scheduling.offsite_duty import run_due
    told = []
    monkeypatch.setattr(notices, "record_notice", lambda root, text, **_kw: told.append(text))
    assert run_due(home, _at(4)) == ["backup", "drill", "reminded"]
    assert run_due(home, _at(5)) == []                                   # 当天成功过、演练和提醒都不到点
    beats = {name: ops_heartbeats._load(home)[name]["status"] for name in ("offsite-backup", "offsite-drill")}
    assert beats == {"offsite-backup": "ok", "offsite-drill": "ok"}
    assert len(told) == 1 and "offsite-drill --private" in told[0]
    assert run_due(home, _at(4, day=15)) == ["backup"]


def test_a_failure_is_recorded_and_told(home, s3, monkeypatch):
    from src.scheduling import notices, ops_heartbeats
    from src.scheduling.offsite_duty import run_due
    told = []
    monkeypatch.setattr(notices, "record_notice", lambda root, text, **_kw: told.append(text))
    s3.fail_put = True
    assert run_due(home, _at(4)) == ["backup-failed"]
    assert ops_heartbeats._load(home)["offsite-backup"]["status"] == "failed"
    assert told and "offsite-backup" in told[0] and "InternalError" in told[0]
    assert offsite.load(home)["backup"]["failures"] == 1
    s3.fail_put = False
    assert run_due(home, _at(8)) == ["backup", "drill", "reminded"]
    assert any("已恢复" in text for text in told)


def test_the_storage_keys_do_not_reach_child_processes(monkeypatch):
    from src.sandbox.policy import child_env
    monkeypatch.setenv("VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY", "s3-secret")
    monkeypatch.setenv("VORTOONE_BACKUP_S3_ACCESS_KEY_ID", "s3-id")
    env = child_env()
    assert "VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY" not in env and "VORTOONE_BACKUP_S3_ACCESS_KEY_ID" not in env


def test_status_never_carries_the_access_keys(home, s3):
    offsite.backup(home)
    text = json.dumps(offsite.status(home))
    assert "SK" not in text.replace("SKIP", "") and '"AK"' not in text
    assert Path(state_dir(home) / offsite.STATE_FILE).is_file()


def test_the_plaintext_is_gone_before_the_upload_starts(home, s3, monkeypatch):
    """备份里有凭据：加密完当场删掉明文，上传（可能很久）期间磁盘上只有密文。"""
    client = s3.client()
    seen = []
    real = client.put_file

    def watching(key, path, **kw):
        seen.append(sorted(item.name for item in path.parent.iterdir()))
        return real(key, path, **kw)
    monkeypatch.setattr(client, "put_file", watching)
    offsite.backup(home, store=client)
    assert len(seen) == 1 and all(name.endswith(".vobak") for name in seen[0])


def test_a_short_upload_is_a_failure(home, s3):
    s3.short_head = True
    with pytest.raises(offsite.OffsiteError, match="大小"):
        offsite.backup(home)
    assert offsite.load(home)["backup"]["ok"] is False


def test_a_copy_this_server_did_not_upload_cannot_be_vouched_for(home, s3):
    offsite.backup(home)
    from src.workflow.offsite_backup import _save, load
    data = load(home)
    data["uploads"] = []
    _save(home, data)
    with pytest.raises(offsite.OffsiteError, match="不是这台服务器传的"):
        offsite.drill(home)


def test_the_full_check_reads_every_file_to_the_end(home, tmp_path):
    """gzip 的校验码只有读完才核对：中间坏了的包，只看目录是看不出来的。"""
    import random
    big = state_dir(home) / "big.bin"
    big.write_bytes(random.Random(1).randbytes(300_000))
    made = home_backup.backup(home, str(tmp_path / "local"), keep=1)
    data = bytearray(Path(made["path"]).read_bytes())
    data[len(data) // 2] ^= 0xFF
    Path(made["path"]).write_bytes(bytes(data))
    with pytest.raises(home_backup.BackupError):
        home_backup.verify(made["path"])
