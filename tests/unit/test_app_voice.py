"""语音消息：语音服务的 Key、上传与转写、团队频道和主助理私聊里的语音条、回放权限。服务商一律打桩。"""

import asyncio
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from src.web import app_voice
from tests.unit.test_app_main_agent_model import local_models  # noqa: F401 - pytest fixture
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_team_channels import _create

WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64


@pytest.fixture
def speech(monkeypatch):
    """假的语音服务：记下请求，按路径回答。"""
    state = {"text": "明天上午十点开会", "status": 200, "probe": 200}
    calls = []

    async def fake_http(method, url, *, headers, form=None, timeout=60, json_body=None):
        calls.append((method, url, dict(headers)))
        if method == "GET":
            return state["probe"], {}
        return state["status"], {"text": state["text"]} if state["status"] < 400 else {"error": "x"}

    monkeypatch.setattr(app_voice, "_http", fake_http)
    return {"state": state, "calls": calls}


@pytest.fixture
def bridge(monkeypatch):
    """主要聊天：只记下交给它的文字和回合号。"""
    posted = []

    class Fake:
        async def post(self, text, client_id, *, rid=None, **_flags):
            posted.append((text, client_id, rid))
            return {}

    async def fake_bridge(root):
        return Fake()

    monkeypatch.setattr("src.web.routers.app_api.main_chat_bridge", fake_bridge)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")            # model_connected
    return posted


def _key(home, **body):
    answer = home["owner"].put("/api/app/speech-key", json={"provider": "openai", "apiKey": "sk-abcd1234", **body})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _send(client, url, *, client_id="c1", audio=WEBM, duration="1500", peaks="[0.1, 0.8]", **extra):
    data = {"durationMs": duration, "peaks": peaks, "clientId": client_id, **extra}
    return client.post(f"{url}/voice", files={"file": ("voice.webm", audio, "audio/webm")}, data=data)


# ── Key ───────────────────────────────────────────────────────────────────────

def test_the_owner_sets_a_speech_provider(home, speech):
    owner, base = home["owner"], home["base"]
    empty = owner.get("/api/app/speech-key").json()
    assert (empty["provider"], empty["hint"], empty["state"]) == (None, None, "off")
    assert empty["models"]["mimo"] == ["mimo-v2.5-asr"]
    assert "assemblyai" not in empty["models"] and "soniox" not in empty["models"]
    assert owner.get(f"{base}/settings").json()["voiceAvailable"] is False
    saved = _key(home)
    assert (saved["provider"], saved["hint"], saved["state"], saved["model"]) == (
        "openai", "1234", "ok", "whisper-1")
    method, url, headers = speech["calls"][0]
    assert (method, url) == ("GET", "https://api.openai.com/v1/models") and headers["Authorization"] == "Bearer sk-abcd1234"
    settings = owner.get(f"{base}/settings").json()
    assert settings["voiceAvailable"] is True and settings["voiceMessages"] is True
    assert owner.get(f"{base}/voice/allowed").json() == {"allowed": True}
    assert "sk-abcd1234" not in owner.get("/api/app/speech-key").text
    assert stat.S_IMODE(os.stat(app_voice.provider_keys.path(home["root"])).st_mode) == 0o600
    assert owner.patch(f"{base}/settings", json={"voiceMessages": False}).json()["voiceMessages"] is False
    assert owner.get(f"{base}/voice/allowed").json() == {"allowed": False}
    assert owner.delete("/api/app/speech-key").json()["state"] == "off"


def test_a_local_server_and_elevenlabs(home, speech):
    assert _key(home, provider="local", apiKey=None, baseUrl="http://127.0.0.1:9000/v1/")["hint"] == "127.0.0.1:9000"
    assert speech["calls"][-1][1] == "http://127.0.0.1:9000/v1/models"
    assert _key(home, provider="elevenlabs", apiKey="el-key-9999")["provider"] == "elevenlabs"
    assert speech["calls"][-1][1] == "https://api.elevenlabs.io/v1/user"
    assert speech["calls"][-1][2] == {"xi-api-key": "el-key-9999"}


@pytest.mark.parametrize("body, code", [
    ({"provider": "assemblyai", "apiKey": "x"}, "voice.provider_unsupported"),
    ({"provider": "soniox", "apiKey": "x"}, "voice.provider_unsupported"),
    ({"provider": "openai"}, "invalid"),
    ({"provider": "local", "baseUrl": "file:///etc/passwd"}, "invalid"),
    ({"provider": "openai", "apiKey": "x", "baseUrl": "http://elsewhere"}, "invalid"),
    ({"provider": "whatever", "apiKey": "x"}, "invalid"),
])
def test_bad_speech_settings_are_refused(home, speech, body, code):
    answer = home["owner"].put("/api/app/speech-key", json=body)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == code
    assert home["owner"].get("/api/app/speech-key").json()["state"] == "off"


def test_a_key_the_provider_refuses_is_not_kept(home, speech):
    speech["state"]["probe"] = 401
    answer = home["owner"].put("/api/app/speech-key", json={"provider": "groq", "apiKey": "gsk-bad"})
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "voice.key_invalid"
    assert home["owner"].get("/api/app/speech-key").json()["state"] == "off"


def test_members_cannot_touch_the_speech_key(home, speech):
    member = _join(home)
    for call in (member.get("/api/app/speech-key"), member.delete("/api/app/speech-key"),
                 member.put("/api/app/speech-key", json={"provider": "openai", "apiKey": "x"}),
                 member.post("/api/app/speech-key/test", json={"provider": "openai", "apiKey": "x"})):
        assert call.status_code == 403


def test_existing_key_can_test_and_switch_models_without_saving_a_bad_draft(home, speech):
    _key(home)
    owner = home["owner"]
    path = "/api/app/speech-key"
    candidate = {"provider": "openai", "model": "gpt-transcribe"}
    assert owner.put(path, json=candidate).json()["error"]["code"] == "voice.test_required"
    speech["state"]["status"] = 404
    assert owner.post(path + "/test", json=candidate).status_code == 502
    assert owner.get(path).json()["model"] == "whisper-1"

    speech["state"]["status"] = 200
    test = owner.post(path + "/test", json=candidate)
    assert test.status_code == 200
    assert test.json()["text"] == speech["state"]["text"]
    assert owner.get(path).json()["model"] == "whisper-1"
    token = test.json()["testToken"]
    assert owner.put(path, json={**candidate, "model": "whisper-1", "testToken": token}).status_code == 409
    calls = len(speech["calls"])
    assert owner.put(path, json={**candidate, "testToken": token}).json()["model"] == "gpt-transcribe"
    assert len(speech["calls"]) == calls


def test_owner_switches_between_mimo_and_existing_key(home, speech, monkeypatch):
    from src.llm.desktop_models import DesktopModel
    from src.web import speech_audio

    _key(home)
    profiles = [
        DesktopModel("mimo", "https://token-plan-cn.xiaomimimo.com/v1", "mimo-v2.6-flash", "mimo-test-secret"),
        DesktopModel("wrong", "https://example.com/v1", "mimo-v2.6-flash", "unknown-secret"),
    ]
    monkeypatch.setattr("src.llm.desktop_models.saved", lambda: (profiles[0], tuple(profiles)))
    requests = []

    async def fake_http(method, url, *, headers, form=None, timeout=60, json_body=None):
        requests.append((url, headers, json_body))
        if json_body:
            return 200, {"choices": [{"message": {"content": "This is a voice test."}}]}
        return 200, {"text": "This is a voice test."}

    async def convert(audio, content_type):
        assert (audio, content_type) == (WEBM, "audio/webm")
        return b"test mp3", "audio/mpeg"

    monkeypatch.setattr(app_voice, "_http", fake_http)
    owner = home["owner"]
    path = "/api/app/speech-key"
    view = owner.get(path)
    assert [source["id"] for source in view.json()["connections"]] == ["mimo"]
    assert "mimo-test-secret" not in view.text and "unknown-secret" not in view.text
    candidate = {"provider": "mimo", "connectionId": "mimo", "model": "mimo-v2.5-asr"}
    assert owner.put(path, json=candidate).status_code == 409
    test = owner.post(path + "/test", json=candidate)
    assert test.status_code == 200, test.text
    assert requests[-1][2]["messages"][0]["content"][0]["input_audio"]["data"].startswith("data:audio/mpeg;base64,")
    assert owner.get(path).json()["provider"] == "openai"
    token = test.json()["testToken"]
    # A key rotated after this test needs a new test. The active model survives.
    profiles[0] = DesktopModel("mimo", profiles[0].base_url, profiles[0].model, "mimo-rotated")
    assert owner.put(path, json={**candidate, "testToken": token}).status_code == 409
    retry = owner.post(path + "/test", json=candidate).json()["testToken"]
    saved = owner.put(path, json={**candidate, "testToken": retry}).json()
    assert (saved["provider"], saved["model"], saved["connectionId"]) == ("mimo", "mimo-v2.5-asr", "mimo")
    stored = app_voice.provider_keys.read(home["root"])[0]
    assert "apiKey" not in stored["speech"]

    monkeypatch.setattr(speech_audio, "mimo_audio", convert)
    url = _create(home, "mimo-voice")
    clip = _send(owner, url).json()["clipId"]
    assert owner.get(f"{home['base']}/voice/{clip}/audio").content == WEBM
    request_url, headers, payload = requests[-1]
    assert request_url == "https://token-plan-cn.xiaomimimo.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer mimo-rotated"
    assert payload["model"] == "mimo-v2.5-asr"
    assert payload["messages"][0]["content"][0]["input_audio"]["data"].startswith("data:audio/mpeg;base64,")
    assert owner.get(f"{url}/messages").json()["messages"][0]["body"] == "This is a voice test."

    openai = {"provider": "openai", "model": "whisper-1"}
    original_test = owner.post(path + "/test", json=openai)
    assert original_test.status_code == 200
    assert requests[-1][1]["Authorization"] == "Bearer sk-abcd1234"
    assert owner.put(path, json={**openai, "testToken": original_test.json()["testToken"]}).json()["provider"] == "openai"


def test_workspace_mimo_credential_is_referenced_rotated_and_revoked(home, speech, monkeypatch):
    from src.web import app_credentials

    async def check_model(base_url, key, model):
        return {"model": model, "check": "ok"}

    calls = []

    async def fake_http(method, url, *, headers, form=None, timeout=60, json_body=None):
        calls.append((url, headers))
        return 200, {"choices": [{"message": {"content": "Words from the fixture."}}]}

    monkeypatch.setattr(app_credentials, "check_model", check_model)
    monkeypatch.setattr(app_voice, "_http", fake_http)
    monkeypatch.setattr("src.llm.desktop_models.saved", lambda: (None, ()))
    owner = home["owner"]
    credentials = f"{home['base']}/credentials"

    def add(label, url, secret):
        result = owner.post(credentials, json={
            "label": label, "provider": "custom", "apiKey": secret,
            "endpoint": {"style": "openai", "baseURL": url, "models": [{"id": "mimo-v2.6-flash"}]},
        })
        assert result.status_code == 200, result.text
        return result.json()["id"]

    mimo = add("MiMo workspace", "https://token-plan-sgp.xiaomimimo.com/v1/", "mimo-original-secret")
    add("An unrelated endpoint", "https://token-plan-sgp.xiaomimimo.com.example.org/v1/", "relay-secret")

    path = "/api/app/speech-key"
    identity = f"workspace:{mimo}"
    view = owner.get(path)
    assert view.json()["connections"] == [{
        "id": identity, "label": "MiMo workspace", "provider": "mimo", "region": "sgp",
        "host": "token-plan-sgp.xiaomimimo.com", "source": "workspace",
    }]
    assert "mimo-original-secret" not in view.text and "relay-secret" not in view.text
    candidate = {"provider": "mimo", "model": "mimo-v2.5-asr", "connectionId": identity}
    test = owner.post(path + "/test", json=candidate)
    assert test.status_code == 200, test.text
    saved = owner.put(path, json={**candidate, "testToken": test.json()["testToken"]})
    assert saved.status_code == 200, saved.text
    assert "apiKey" not in app_voice.provider_keys.read(home["root"])[0]["speech"]

    rotated = owner.post(f"{credentials}/{mimo}/rotate", json={"apiKey": "mimo-rotated-secret"})
    assert rotated.status_code == 200, rotated.text
    assert owner.put(path, json={**candidate, "testToken": test.json()["testToken"]}).status_code == 409
    clip = Path(app_voice.__file__).with_name("speech_sample.webm").read_bytes()
    sent = _send(owner, _create(home, "workspace-voice"), audio=clip)
    assert sent.status_code == 200, sent.text
    assert calls[-1] == ("https://token-plan-sgp.xiaomimimo.com/v1/chat/completions",
                         {"Authorization": "Bearer mimo-rotated-secret"})

    assert owner.delete(f"{credentials}/{mimo}").status_code == 204
    assert owner.get(path).json()["state"] == "invalid"
    assert owner.get(path).json()["connections"] == []
    assert owner.post(path + "/test", json=candidate).json()["error"]["code"] == "voice.connection_missing"


def test_mimo_test_fails_before_upstream_when_converter_cannot_start(home, speech, monkeypatch, tmp_path):
    monkeypatch.setattr("src.web.speech_audio.ffmpeg_path", lambda: str(tmp_path / "missing-ffmpeg"))
    path = "/api/app/speech-key"
    response = home["owner"].post(path + "/test", json={"provider": "mimo", "apiKey": "mimo-test-secret"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "voice.converter_unavailable"
    assert speech["calls"] == []
    assert home["owner"].get(path).json()["state"] == "off"


def test_owner_can_remove_a_backup_without_disabling_active_voice(home, speech):
    owner, path = home["owner"], "/api/app/speech-key"
    _key(home)
    active = _key(home, provider="groq", apiKey="groq-new-secret")
    assert active["backupProviders"] == ["openai"]
    response = owner.delete(path, params={"backupProvider": "openai"})
    assert response.status_code == 200
    assert (response.json()["provider"], response.json()["state"]) == ("groq", "ok")
    assert response.json()["backupProviders"] == []
    assert owner.post(path + "/test", json={"provider": "openai", "model": "whisper-1"}).status_code == 400
    stored = app_voice.provider_keys.read(home["root"])[0]
    assert "speechSources" not in stored and stored["speech"]["apiKey"] == "groq-new-secret"


async def test_mimo_audio_normalizes_mp4_with_end_metadata(tmp_path):
    import subprocess

    from src.web.speech_audio import ffmpeg_path, mimo_audio

    sample = Path(app_voice.__file__).with_name("speech_sample.mp3")
    mp4 = tmp_path / "recording.mp4"
    subprocess.run([ffmpeg_path(), "-loglevel", "error", "-i", str(sample), "-c:a", "aac", str(mp4)], check=True)
    audio, mime = await mimo_audio(mp4.read_bytes(), "audio/mp4")
    assert len(audio) > 1024
    assert mime == "audio/mpeg" and app_voice.sniff(audio) == mime


# ── 团队频道 ─────────────────────────────────────────────────────────────────

def test_a_voice_message_in_a_team_channel(home, speech):
    _key(home)
    owner, member = home["owner"], _join(home)
    url = _create(home, "standup")
    assert member.post(f"{url}/join").status_code == 204
    sent = _send(member, url, language="zh")
    assert sent.status_code == 200, sent.text
    clip = sent.json()["clipId"]
    post = speech["calls"][-1]
    assert post[0] == "POST" and post[1] == "https://api.openai.com/v1/audio/transcriptions"
    [message] = owner.get(f"{url}/messages").json()["messages"]
    assert message["body"] == "明天上午十点开会"                         # 文字给 agent 看
    voice = message["meta"]["voice"]
    assert voice["clipId"] == clip and voice["durationMs"] == 1500 and voice["peaks"] == [0.1, 0.8]
    assert voice["expiresAt"] > message["createdAt"]
    # 看得到这个频道的人能听
    for client in (owner, member):
        audio = client.get(f"{home['base']}/voice/{clip}/audio")
        assert audio.status_code == 200 and audio.content == WEBM and audio.headers["content-type"] == "audio/webm"
    # 重试同一条：不再转写、不重复发
    calls = len(speech["calls"])
    assert _send(member, url).json() == {"clipId": clip}
    assert len(speech["calls"]) == calls and len(owner.get(f"{url}/messages").json()["messages"]) == 1


def test_voice_transcript_persists_a_plain_person_mention_on_retry(home, speech):
    from tests.unit.test_inbox_mentions import _mentions, _named

    _key(home)
    owner, member = home["owner"], _join(home)
    _named(home, member, "alex")
    channel = _create(home, "语音转写")
    assert member.post(f"{channel}/join").status_code == 204
    speech["state"]["text"] = "@alex 请看进度"
    sent = _send(owner, channel)
    assert sent.status_code == 200, sent.text
    assert _send(owner, channel).json() == sent.json()
    item, = _mentions(member, home)["items"]
    assert item["request"]["state"] == "info" and item["latest"]["text"] == speech["state"]["text"]
    assert home["pool"].jobs == {}


def test_someone_outside_the_channel_cannot_listen(home, speech):
    _key(home)
    owner = home["owner"]
    url = _create(home, "secret", visibility="private")
    clip = _send(owner, url).json()["clipId"]
    outsider = _join(home, email="bo@example.com", name="小博")
    assert outsider.get(f"{home['base']}/voice/{clip}/audio").status_code == 404
    assert _send(outsider, url, client_id="x").status_code in (403, 404)


def test_when_the_engine_fails_people_can_still_listen(home, speech):
    _key(home)
    owner = home["owner"]
    url = _create(home, "standup")
    speech["state"]["status"] = 500
    assert _send(owner, url).status_code == 200
    [message] = owner.get(f"{url}/messages").json()["messages"]
    assert message["body"] == "" and message["meta"]["voice"]["noWords"] is True


def test_silence_is_not_a_message(home, speech):
    _key(home)
    url = _create(home, "standup")
    speech["state"]["text"] = "   "
    answer = _send(home["owner"], url)
    assert answer.status_code == 422 and answer.json()["error"]["code"] == "voice.silent"
    assert home["owner"].get(f"{url}/messages").json()["messages"] == []
    folder = app_voice._dir(home["root"])
    assert not list(folder.glob("*.audio"))                             # 录音也没留下


@pytest.mark.parametrize("kwargs, code", [
    ({"audio": b"not audio at all"}, "voice.format"),
    ({"duration": "100"}, "voice.length"),
    ({"duration": str(6 * 60_000)}, "voice.length"),
    ({"peaks": "[2]"}, "invalid"),
    ({"peaks": json.dumps([0.1] * 49)}, "invalid"),
    ({"client_id": ""}, "invalid"),
])
def test_bad_recordings_are_refused(home, speech, kwargs, code):
    _key(home)
    url = _create(home, "standup")
    answer = _send(home["owner"], url, **kwargs)
    assert answer.status_code == 400 and answer.json()["error"]["code"] == code
    assert not [c for c in speech["calls"] if c[0] == "POST"]          # 没去转写


def test_too_big_a_recording_is_refused_before_reading_it_all(home, speech, monkeypatch):
    _key(home)
    monkeypatch.setattr("src.web.routers.app_api._MAX_VOICE_BODY", 1024)
    url = _create(home, "standup")
    answer = _send(home["owner"], url, audio=WEBM + b"\x00" * 4096)
    assert answer.status_code == 413


def test_voice_is_off_until_a_provider_is_set(home, speech):
    url = _create(home, "standup")
    answer = _send(home["owner"], url)
    assert answer.status_code == 422 and answer.json()["error"]["code"] == "voice.off"


def test_expired_recordings_answer_410(home, speech):
    _key(home)
    owner = home["owner"]
    url = _create(home, "standup")
    clip = _send(owner, url).json()["clipId"]
    path = app_voice._dir(home["root"]) / f"{clip}.json"
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "expiresAt": "2000-01-01T00:00:00Z"}))
    answer = owner.get(f"{home['base']}/voice/{clip}/audio")
    assert answer.status_code == 410 and answer.json()["error"]["code"] == "voice.expired"


# ── 主助理私聊 ───────────────────────────────────────────────────────────────

def test_a_voice_message_to_the_main_assistant(home, speech, bridge):
    from src.web import app_views
    _key(home)
    owner, base = home["owner"], home["base"]
    main = owner.post(f"{base}/dms", json={"agentId": home["main"]["id"]}).json()["channelId"]
    sent = _send(owner, f"{base}/channels/{main}", client_id="v1")
    assert sent.status_code == 200, sent.text
    [(text, client_id, rid)] = bridge
    assert (text, client_id) == ("明天上午十点开会", "v1") and rid
    # 这条消息读出来带着语音条
    row = app_views.owner_message(home["root"], rid, text, client_id=client_id)
    assert row["meta"]["voice"]["clipId"] == sent.json()["clipId"]
    assert owner.get(f"{base}/voice/{sent.json()['clipId']}/audio").status_code == 200


def test_the_main_assistant_cannot_get_a_voice_it_cannot_hear(home, speech, bridge):
    _key(home)
    owner, base = home["owner"], home["base"]
    main = owner.post(f"{base}/dms", json={"agentId": home["main"]["id"]}).json()["channelId"]
    speech["state"]["status"] = 500
    answer = _send(owner, f"{base}/channels/{main}")
    assert answer.status_code == 502 and bridge == []


def test_voice_only_goes_to_the_main_assistant_and_team_channels(home, speech, bridge):
    _key(home)
    owner = home["owner"]
    answer = _send(owner, f"{home['base']}/channels/{home['channel']}")         # 专员私聊
    assert answer.status_code == 422 and answer.json()["error"]["code"] == "voice.off_here"


def test_retry_after_the_main_model_rejects_a_voice_message(home, speech, bridge, monkeypatch):
    from src.web.app_bridge import NoModel

    _key(home)
    owner, base = home["owner"], home["base"]
    channel = owner.post(f"{base}/dms", json={"agentId": home["main"]["id"]}).json()["channelId"]
    url = f"{base}/channels/{channel}"

    class Bridge:
        async def post(self, text, client_id, *, require_receipt, **kwargs):
            assert require_receipt
            bridge.append(client_id)
            if len(bridge) == 1:
                raise NoModel()

    async def main_bridge(_root):
        return Bridge()

    monkeypatch.setattr("src.web.routers.app_api.main_chat_bridge", main_bridge)
    failed = _send(owner, url, client_id="retry-voice")
    assert failed.status_code == 409 and failed.json()["error"]["code"] == "no_ai"
    assert app_voice.main_voices(home["root"]) == {}
    assert not list(app_voice._dir(home["root"]).glob("*.audio"))
    retry = _send(owner, url, client_id="retry-voice")
    assert retry.status_code == 200, retry.text
    assert _send(owner, url, client_id="retry-voice").json() == retry.json()
    assert bridge == ["retry-voice", "retry-voice"]


def test_concurrent_voice_upload_cannot_acknowledge_an_unsent_recording(home, speech, monkeypatch):
    _key(home)
    owner = home["owner"]
    url = _create(home, "standup")
    processing, release = Event(), Event()

    async def transcribe_silence(*args, **kwargs):
        processing.set()
        assert await asyncio.to_thread(release.wait, 5)
        return ""

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as runner:
        patch.setattr(app_voice, "transcribe", transcribe_silence)
        original = runner.submit(_send, owner, url, client_id="same-voice")
        try:
            assert processing.wait(3)
            duplicate = _send(owner, url, client_id="same-voice")
            assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "voice.sending"
        finally:
            release.set()
        assert original.result(timeout=6).status_code == 422
    assert owner.get(f"{url}/messages").json()["messages"] == []
    delivered = _send(owner, url, client_id="same-voice")
    assert delivered.status_code == 200, delivered.text
    assert _send(owner, url, client_id="same-voice").json() == delivered.json()
    assert len(owner.get(f"{url}/messages").json()["messages"]) == 1


def test_voice_uses_the_main_assistants_pinned_model_without_a_workspace_default(
        home, speech, bridge, local_models, monkeypatch):
    from src.gateway.main_conversation import main_model_available
    from src.web import app_views

    _key(home)
    _, secondary, *_ = local_models
    owner, base = home["owner"], home["base"]
    assert owner.patch(f"{base}/agents/{home['main']['id']}", json={"model": secondary}).status_code == 200
    monkeypatch.setenv("OPENAI_API_BASE", "https://default.example/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert not app_views.model_connected() and main_model_available(home["root"])
    channel = owner.post(f"{base}/dms", json={"agentId": home["main"]["id"]}).json()["channelId"]
    sent = _send(owner, f"{base}/channels/{channel}")
    assert sent.status_code == 200, sent.text
    assert len(bridge) == 1 and any(call[0] == "POST" for call in speech["calls"])


@pytest.mark.parametrize("receipt_slot", ["queued", "active", "fenced"])
def test_main_voice_requires_a_real_receipt_and_recovers_a_legacy_record(home, speech, monkeypatch, receipt_slot):
    from src.gateway.main_conversation import claim_main_chat
    from src.gateway.session_actor import new_prompt_item
    from src.gateway.session_store import save_session
    from src.web.app_bridge import MainChatBridge
    from src.web.routers import realtime

    _key(home)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    owner, root, base = home["owner"], home["root"], home["base"]
    bridge = MainChatBridge(root, claim_main_chat(root, "sid-owner"))
    attempts = []

    async def main_bridge(_root):
        return bridge

    async def dispatch(_bridge, message, *, main_input, **_kwargs):
        attempts.append(message["rid"])
        if len(attempts) == 1:
            return False
        item = new_prompt_item(text=message["text"], mode="plan", images=[], audio=[],
                               rid=message["rid"], want_reasoning=False, context_items=[])
        item["main_input"] = {**main_input, "blocked": receipt_slot == "fenced"}
        if receipt_slot == "queued":
            return save_session(root, bridge.key, [], [], None, prompt_queue=[item], durable=True)
        return save_session(root, bridge.key, [], [], None, active_main_prompt=item, durable=True)

    monkeypatch.setattr("src.web.routers.app_api.main_chat_bridge", main_bridge)
    monkeypatch.setattr(realtime, "client_message", dispatch)
    url = f"{base}/channels/{bridge.channel}"
    refused = _send(owner, url, client_id="queued-voice")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "voice.not_sent"
    delivered = _send(owner, url, client_id="queued-voice")
    assert delivered.status_code == 200, delivered.text
    clip = delivered.json()["clipId"]
    metadata = app_voice._dir(root) / f"{clip}.json"
    legacy = json.loads(metadata.read_text())
    del legacy["sent"]
    metadata.write_text(json.dumps(legacy))
    assert _send(owner, url, client_id="queued-voice").json() == {"clipId": clip}
    assert len(attempts) == 2


def test_a_member_cannot_speak_to_the_main_assistant(home, speech, bridge):
    _key(home)
    member = _join(home)
    owner, base = home["owner"], home["base"]
    main = owner.post(f"{base}/dms", json={"agentId": home["main"]["id"]}).json()["channelId"]
    assert _send(member, f"{base}/channels/{main}").status_code == 403
    assert bridge == []


def test_multipart_parsing_takes_fields_and_the_file():
    body = (b"--b\r\nContent-Disposition: form-data; name=\"clientId\"\r\n\r\nc1\r\n"
            b"--b\r\nContent-Disposition: form-data; name=\"file\"; filename=\"v.webm\"\r\n"
            b"Content-Type: audio/webm\r\n\r\n" + WEBM + b"\r\n--b--\r\n")
    fields, upload = app_voice.parse_form("multipart/form-data; boundary=b", body)
    assert fields == {"clientId": "c1"} and upload == (WEBM, "audio/webm")
    with pytest.raises(app_voice.VoiceError):
        app_voice.parse_form("application/json", b"{}")


def test_origin_is_checked_for_member_voice(home, speech):
    _key(home)
    member = _join(home)
    url = _create(home, "standup")
    member.post(f"{url}/join")
    answer = member.post(f"{url}/voice", files={"file": ("v.webm", WEBM, "audio/webm")},
                         data={"durationMs": "1500", "peaks": "[]", "clientId": "o1"},
                         headers={"Origin": "http://evil.example"})
    assert answer.status_code == 403 and ORIGIN["Origin"] != "http://evil.example"
