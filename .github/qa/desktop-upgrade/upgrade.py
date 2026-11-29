"""Exercise the installed updater and read back state on an isolated runner."""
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
TOPIC = "Created in the 0.3.10 local workspace"
MODEL_FILE = DATA / "model.env"
FEED = "https://vorto.oss-cn-hangzhou.aliyuncs.com/vortoone/desktop/latest.json"
OLD, NEW = "0.3.10", "0.3.20"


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


def main():
    assert os.environ.get("CI") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    app = Path(sys.argv[1])
    assert app.is_file()
    with urlopen(FEED, timeout=20) as response:
        feed = json.load(response)
    target = "windows-x86_64-nsis" if WIN else "linux-x86_64-deb"
    assert feed["version"] == NEW and feed["platforms"][target]["signature"]
    print(f"Public feed offers {NEW} for {target}", flush=True)
    model_bytes = fixture()
    with (TEMP / "ota-app.log").open("wb") as log:
        old = subprocess.Popen([str(app)], stdout=log, stderr=log)
    print(f"Launched installed {OLD} (pid {old.pid})", flush=True)
    origin = wait_for(lambda: origin_at(OLD), "Old app did not open its local workspace")
    before = snapshot(origin)
    assert MODEL_FILE.read_bytes() == model_bytes
    print("Old app reported 0.3.10. Workspace and channel read back. Both saved profiles are on disk.", flush=True)
    clicked = ui("approve", old.pid)
    assert clicked == {"offeredVersion": NEW, "confirmed": True}
    print("Confirmed the native in-app update dialog.", flush=True)
    new_origin = wait_for(lambda: origin_at(NEW), "App did not automatically restart on 0.3.20", 300)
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
        "platform": target, "old": OLD, "new": NEW, "productionFeed": FEED,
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
