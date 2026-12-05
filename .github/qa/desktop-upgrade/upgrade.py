"""Approve a private candidate in the installed app and verify the same profile."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import Request, urlopen

WIN = sys.platform == "win32"
SCRIPT = Path(__file__).parent
TEMP = Path(os.environ["RUNNER_TEMP"])
EVIDENCE = TEMP / "upgrade-evidence"
EVIDENCE.mkdir(exist_ok=True)
SUFFIX = "com.vorto.vortoone/desktop-home"
DATA = Path(os.environ["APPDATA"] if WIN else os.environ["XDG_DATA_HOME"]) / SUFFIX
CONFIG = Path(os.environ["APPDATA"] if WIN else os.environ["XDG_CONFIG_HOME"]) / SUFFIX
WORKSPACE = "OTA test workspace"
CHANNEL = "ota-previous-data"
TOPIC = "Created in the 0.3.22 local workspace"
MODEL_FILE = DATA / "model.env"
PUBLIC_FEEDS = (
    "https://vorto.oss-cn-hangzhou.aliyuncs.com/vortoone/desktop/latest.json",
    "https://github.com/DingHappy/VortoOne/releases/latest/download/latest.json",
)
OLD, NEW = "0.3.22", "0.3.23"
PLATFORM = "windows-x86_64-nsis" if WIN else "linux-x86_64-deb"
ROLLOUT = Path(os.environ["LOCALAPPDATA" if WIN else "XDG_DATA_HOME"]) / SUFFIX / "desktop-rollout"


def wait_for(action, message, seconds=100):
    end = time.monotonic() + seconds
    last = None
    while time.monotonic() < end:
        try:
            result = action()
            if result:
                return result
        except (OSError, ValueError, KeyError) as error:
            last = type(error).__name__
        time.sleep(1)
    raise RuntimeError(f"{message} (last transient error: {last})")


def fixture():
    assert not (DATA / "home").exists(), "Expected a fresh runner profile"
    (DATA / "home").mkdir(parents=True)
    CONFIG.mkdir(parents=True, exist_ok=True)
    (CONFIG / "local-server.json").write_text(json.dumps({"installed": True, "run": True}))
    profiles = {
        "version": 1, "default_id": "qa-primary", "additional": [
            {"id": "qa-secondary", "base_url": "http://127.0.0.1:9/v1",
             "model": "ota-secondary", "api_key": "synthetic-secondary"},
        ],
    }
    MODEL_FILE.write_text(
        "# VortoOne model profiles: " + json.dumps(profiles) + "\n"
        'OPENAI_API_BASE="http://127.0.0.1:9/v1"\n'
        'OPENAI_API_KEY="synthetic-primary"\n'
        'DEFAULT_MODEL="ota-primary"\n',
        encoding="utf-8",
    )
    return MODEL_FILE.read_bytes()


def origin_at(version):
    local = json.loads((CONFIG / "local-server.json").read_text())
    origin = local.get("url") or ""
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+", origin):
        return None
    with urlopen(origin + "/api/instance", timeout=4) as response:
        return origin if json.load(response)["version"] == version else None


def snapshot(origin, channel_id=None):
    key_bytes = (DATA / "owner-key").read_bytes()
    key = key_bytes.decode().strip()
    assert re.fullmatch(r"[0-9a-f]{64}", key)

    def call(path, method="GET", body=None):
        headers = {"Cookie": f"vortocode_session={key}", "Origin": origin}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode()
        req = Request(origin + path, headers=headers, data=payload, method=method)
        try:
            with urlopen(req, timeout=8) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except OSError as error:
            raise RuntimeError(f"{method} {path}: HTTP {getattr(error, 'code', None)}") from None

    org = call("/api/app/me")["organizations"][0]["id"]
    prefix = f"/api/app/organizations/{org}"
    if channel_id is None:
        call(prefix + "/settings", "PATCH", {"name": WORKSPACE})
        channel_id = call(prefix + "/channels", "POST", {"name": CHANNEL, "topic": TOPIC})["id"]
    channel = next(row for row in call(prefix + "/channels")["channels"] if row["id"] == channel_id)
    settings = call(prefix + "/settings")
    assert settings["name"] == WORKSPACE and channel["name"] == CHANNEL and channel["topic"] == TOPIC
    return {
        "workspaceId": org, "workspace": settings["name"], "channelId": channel_id,
        "channel": channel["name"], "topic": channel["topic"],
        "ownerKeyDigest": hashlib.sha256(key_bytes).hexdigest(),
    }


def ui(phase, old_pid):
    command = (["pwsh", "-NoProfile", "-File", str(SCRIPT / "windows-ui.ps1")] if WIN
               else ["/usr/bin/python3", str(SCRIPT / "ubuntu-ui.py")])
    result = subprocess.check_output([*command, phase, str(old_pid), str(EVIDENCE)], timeout=155)
    return json.loads(result.decode("utf-8-sig").splitlines()[-1])


def verify_public_feed(version):
    for url in PUBLIC_FEEDS:
        with urlopen(url, timeout=20) as response:
            feed = json.load(response)
        assert feed["version"] == version and feed["platforms"][PLATFORM]["signature"], (
            f"Expected both public feeds to offer signed version {version}"
        )


def launch(app, log):
    child = subprocess.Popen([str(app)], stdout=log, stderr=log)
    print(f"Launched installed {OLD} (pid {child.pid})", flush=True)
    return child


def await_device_grant(app, child, log, seconds=720):
    # The official application performs its normal startup check and signs its own claim.
    # Only the existence of a newly saved bearer is observed; its value stays in the app.
    token = ROLLOUT / "machine-token"
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for _ in range(24):
            if token.is_file():
                return child
            if child.poll() is not None:
                raise RuntimeError("Old app exited before its native update prompt")
            time.sleep(1)
        # Retrying from a clean start also works when the runner has no usable desktop menu.
        # A managed update may have arrived at the end of the last wait; never interrupt it.
        if token.is_file():
            return child
        child.terminate()
        child.wait(timeout=15)
        time.sleep(4)
        child = launch(app, log)
    raise RuntimeError("No rollout authorization arrived for this disposable device")


def smoke_public_offer(app):
    assert not (ROLLOUT / "machine-seed").exists() and not (ROLLOUT / "machine-token").exists()
    verify_public_feed(NEW)
    model_bytes = fixture()
    with (TEMP / "ota-app.log").open("wb") as log:
        old = launch(app, log)
        try:
            origin = wait_for(lambda: origin_at(OLD), "Old app did not open its local workspace")
            snapshot(origin)
            assert ui("offer", old.pid) == {"offeredVersion": NEW, "confirmed": False}
            assert origin_at(OLD) and old.poll() is None
            assert MODEL_FILE.read_bytes() == model_bytes
            assert not (ROLLOUT / "machine-token").exists()
        finally:
            if old.poll() is None:
                old.terminate()
                old.wait(timeout=15)
    receipt = {"platform": PLATFORM, "installedVersion": OLD, "visibleOfferedVersion": NEW,
               "bothPublicFeedsSigned": True, "managedDevice": False, "installedUpdate": False}
    (EVIDENCE / "public-prompt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)


def main():
    assert os.environ.get("CI") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    app = Path(sys.argv[1])
    assert app.is_file()
    if os.environ.get("VORTOONE_QA_PUBLIC") == "true":
        assert os.environ.get("VORTOONE_QA_PREFLIGHT") != "true"
        smoke_public_offer(app)
        return
    assert (ROLLOUT / "machine-seed").is_file()
    assert not (ROLLOUT / "machine-token").exists()
    verify_public_feed(OLD)
    model_bytes = fixture()
    with (TEMP / "ota-app.log").open("wb") as log:
        old = launch(app, log)
        origin = wait_for(lambda: origin_at(OLD), "Old app did not open its local workspace")
        before = snapshot(origin)
        assert MODEL_FILE.read_bytes() == model_bytes
        if os.environ.get("VORTOONE_QA_PREFLIGHT") == "true":
            old.terminate()
            old.wait(timeout=15)
            receipt = {"platform": PLATFORM, "old": OLD, "verifiedSignedInstallAndBootstrap": True,
                       "syntheticWorkspaceAndModelsReady": True, "updateAttempted": False}
            (EVIDENCE / "preflight.json").write_text(json.dumps(receipt, indent=2) + "\n")
            print(json.dumps(receipt), flush=True)
            return
        print("Old workspace and channel verified. Waiting for device-only gray authorization.", flush=True)
        old = await_device_grant(app, old, log)
    verify_public_feed(OLD)
    clicked = ui("approve", old.pid)
    assert clicked == {"offeredVersion": NEW, "confirmed": True}
    print("Confirmed the native in-app update dialog.", flush=True)
    new_origin = wait_for(lambda: origin_at(NEW), "App did not automatically restart on 0.3.23", 300)
    assert old.poll() is not None, "Old desktop process still running"
    after = snapshot(new_origin, before["channelId"])
    assert after == before, "Workspace, channel, default model or owner identity changed"
    assert MODEL_FILE.read_bytes() == model_bytes
    key = (DATA / "owner-key").read_text().strip()
    req = Request(new_origin + "/api/app/models", headers={"Origin": new_origin, "Cookie": f"vortocode_session={key}"})
    with urlopen(req, timeout=8) as response:
        catalog = json.load(response)
    models = {row["label"]: row["id"] for row in catalog["models"] if row.get("source") == "desktop"}
    assert set(models) == {"ota-primary", "ota-secondary"}, models
    assert catalog["defaultModel"] == models["ota-primary"]
    before.update(models=sorted(models), defaultModel=catalog["defaultModel"])
    window = ui("reopened", old.pid)
    assert window["visibleWindow"]
    before.pop("ownerKeyDigest")
    receipt = {
        "platform": PLATFORM, "old": OLD, "new": NEW, "privateManagedFeed": True,
        "publicFeedsStillOnOldVersion": True,
        "acceptedNativePrompt": True, "automaticallyRelaunched": True,
        "visibleWorkspaceWindow": True, "newGuiPid": window["pid"], "oldGuiPid": old.pid,
        "sameWorkspaceAndChannel": True, "sameOwnerIdentity": True,
        "sameModelConfigurationBytes": True, "bothModelsLoadedWithSameDefault": True,
        "verified": before,
    }
    (EVIDENCE / "upgrade.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
