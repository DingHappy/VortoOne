"""新版界面的语音消息：语音转文字的服务商、录音的存放与回放、上传表单的解析。

- 服务商：所有者在设置里选一家并填 Key（存 provider_keys.json，0600，只回末 4 位）。
  OpenAI 格式的四家（openai / groq / deepinfra / local）和 ElevenLabs 真去转写；
  AssemblyAI 与 Soniox 是先上传再轮询的接口，还没接，选它们会被拒绝。
- 录音：存 ``.vortoone/voice/``（0600），30 天后过期；回放前核对看的人能不能读那个对话。
- 转写出来的文字是消息正文，给 agent 看；人看到的是语音条（meta.voice）。录音本身不进模型上下文。
- 上传表单用标准库解析（不引入 python-multipart），先限大小再解析。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

from src.utils.state_dir import state_dir
from src.web import provider_keys

PROVIDERS = ("assemblyai", "elevenlabs", "soniox", "groq", "openai", "local", "deepinfra", "mimo")
_OPENAI_FORMAT = {"openai": ("https://api.openai.com/v1", "whisper-1"),
                  "groq": ("https://api.groq.com/openai/v1", "whisper-large-v3-turbo"),
                  "deepinfra": ("https://api.deepinfra.com/v1/openai", "openai/whisper-large-v3-turbo"),
                  "local": ("", "whisper-1")}
_ELEVENLABS = "https://api.elevenlabs.io/v1"
_NOT_YET = ("assemblyai", "soniox")

_MIMO_REGIONS = {
    "cn": "https://token-plan-cn.xiaomimimo.com/v1",
    "sgp": "https://token-plan-sgp.xiaomimimo.com/v1",
}
_MODELS = {
    "mimo": ("mimo-v2.5-asr",),
    "openai": ("gpt-transcribe", "whisper-1"),
    "groq": ("whisper-large-v3-turbo", "whisper-large-v3"),
    "deepinfra": ("openai/whisper-large-v3-turbo",),
    "elevenlabs": ("scribe_v1",),
    "local": ("whisper-1",),
}
_SPEECH_ENDPOINTS = {
    **{base: (provider, "") for provider, (base, _) in _OPENAI_FORMAT.items() if base},
    **{base: ("mimo", region) for region, base in _MIMO_REGIONS.items()},
}
_TEST_KEY = secrets.token_bytes(32)
_TEST_TTL = 300

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_MS, MIN_MS, PEAKS = 5 * 60_000, 700, 48
KEEP_DAYS = 30
_CLIP = re.compile(r"[A-Za-z0-9_-]{16,64}")
_LOCK = threading.Lock()
_SEND_LOCK = threading.Lock()
_SENDING: set[tuple[str, str, str, str]] = set()
_TranscriptKey = tuple[str, str, str, str, str, str]
_TRANSCRIPTS: OrderedDict[_TranscriptKey, tuple[float, str]] = OrderedDict()
_TRANSCRIPT_TTL = 600
_TRANSCRIPT_CAPACITY = 128


def transcript_key(root: str, channel: str, author: str, client: str, audio: bytes, language: str) -> _TranscriptKey:
    return root, channel, author, client, hashlib.sha256(audio).hexdigest(), language


def recent_transcript(key: _TranscriptKey) -> Optional[str]:
    with _SEND_LOCK:
        record = _TRANSCRIPTS.get(key)
        if record is not None and record[0] > time.monotonic():
            return record[1]
        _TRANSCRIPTS.pop(key, None)
        return None


def remember_transcript(key: _TranscriptKey, text: str) -> None:
    with _SEND_LOCK:
        _TRANSCRIPTS[key] = (time.monotonic() + _TRANSCRIPT_TTL, text)
        _TRANSCRIPTS.move_to_end(key)
        while len(_TRANSCRIPTS) > _TRANSCRIPT_CAPACITY:
            _TRANSCRIPTS.popitem(last=False)


def forget_transcript(key: _TranscriptKey) -> None:
    with _SEND_LOCK:
        _TRANSCRIPTS.pop(key, None)

# 收的录音格式：按文件头认，不信声明的类型
_AUDIO_TYPES = {"webm": "audio/webm", "mp4": "audio/mp4", "ogg": "audio/ogg", "wav": "audio/wav",
                "mpeg": "audio/mpeg"}


class VoiceError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


# ── 服务商与密钥 ──────────────────────────────────────────────────────────────

def _saved(root: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    data, readable = provider_keys.read(root)
    if not readable:
        return None, False
    speech = data.get("speech")
    if speech is None:
        return None, True
    if (not isinstance(speech, dict) or speech.get("provider") not in PROVIDERS
            or not all(isinstance(speech.get(key, ""), str) for key in ("apiKey", "baseUrl", "model", "region", "connectionId"))):
        return None, False
    return speech, True


@dataclass(frozen=True)
class SpeechConnection:
    id: str
    label: str
    base: str
    source: str
    api_key: str = field(repr=False)

    def safe_view(self, provider: str, region: str) -> Dict[str, str]:
        return {"id": self.id, "label": self.label, "host": _host(self.base),
                "source": self.source, "provider": provider, "region": region}


def _speech_sources(root: str) -> Iterator[Tuple[SpeechConnection, str, str]]:
    from src.llm.desktop_models import saved
    from src.web import app_credentials

    for profile in saved()[1]:
        target = _SPEECH_ENDPOINTS.get(profile.base_url.rstrip("/"))
        if target and profile.api_key:
            yield SpeechConnection(profile.profile_id, profile.model, profile.base_url, "desktop", profile.api_key), *target
    if not root:
        return
    try:
        credentials = app_credentials.endpoint_credentials(root)
    except app_credentials.CredentialError:
        return
    for identity, label, base, key in credentials:
        target = _SPEECH_ENDPOINTS.get(base.rstrip("/"))
        if target and key:
            yield SpeechConnection(f"workspace:{identity}", label, base, "workspace", key), *target


def _resolve_record(root: str, record: Dict[str, str]) -> Dict[str, str]:
    identity = record.get("connectionId")
    if not identity:
        return record
    for connection, provider, region in _speech_sources(root):
        if connection.id == identity and provider == record["provider"] and region == record.get("region", ""):
            return {**record, "apiKey": connection.api_key}
    raise VoiceError(409, "voice.connection_missing", "语音使用的 AI 连接已变更，请重新选择")


def _default_model(provider: str) -> str:
    if provider in _OPENAI_FORMAT:
        return _OPENAI_FORMAT[provider][1]
    return _MODELS[provider][0]


def key_view(root: str) -> Dict[str, Any]:
    speech, readable = _saved(root)
    if speech is None:
        return {"provider": None, "hint": None, "state": "off" if readable else "invalid", "envProviders": []}
    try:
        resolved = _resolve_record(root, speech)
    except VoiceError:
        resolved = None
    provider = speech["provider"]
    hint = (resolved.get("apiKey", "")[-4:] or _host(resolved.get("baseUrl", ""))) if resolved else None
    view = {"provider": provider, "hint": hint or None,
            "state": "ok" if resolved and provider in _MODELS else "invalid", "envProviders": []}
    if provider in _MODELS:
        view["model"] = speech.get("model") or _default_model(provider)
    for field in ("connectionId", "region"):
        if speech.get(field):
            view[field] = speech[field]
    return view


def settings_view(root: str) -> Dict[str, Any]:
    data, _ = provider_keys.read(root)
    saved_sources = data.get("speechSources")
    manual = {provider for provider, record in saved_sources.items() if isinstance(record, dict)} if isinstance(saved_sources, dict) else set()
    active, _ = _saved(root)
    if active and not active.get("connectionId"):
        manual.add(active["provider"])
    return {
        **key_view(root), "models": _MODELS, "savedProviders": sorted(manual.intersection(_MODELS)),
        "backupProviders": sorted(set(saved_sources or {}).intersection(_MODELS)) if isinstance(saved_sources, dict) else [],
        "connections": [connection.safe_view(provider, region)
                        for connection, provider, region in _speech_sources(root)],
    }


def available(root: str) -> bool:
    return key_view(root)["state"] == "ok"


def _host(url: str) -> str:
    return urlsplit(url).netloc if url else ""


def check_input(body: Any, root: str = "") -> Dict[str, str]:
    """Resolve an explicit source, or keep a key already saved for this provider."""
    fields = ("apiKey", "baseUrl", "model", "region", "connectionId")
    if not isinstance(body, dict) or set(body) - {"provider", *fields}:
        raise VoiceError(400, "invalid", "语音配置包含无效字段")
    provider = body.get("provider")
    if provider not in PROVIDERS:
        raise VoiceError(400, "invalid", "不认识的语音服务")
    if provider in _NOT_YET:
        raise VoiceError(400, "voice.provider_unsupported", "这台服务还不支持这家语音服务")
    clean = {"provider": provider}
    for key in fields:
        value = body.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > 500
                                  or any(char in value for char in "\r\n\0")):
            raise VoiceError(400, "invalid", f"{key} 无效")
        if value and value.strip():
            clean[key] = value.strip()
    if provider == "mimo" and clean.get("model", _MODELS["mimo"][0]) not in _MODELS["mimo"]:
        raise VoiceError(400, "voice.model_invalid", "这个 MiMo 模型无法用于语音转录")
    if "connectionId" in clean:
        if "apiKey" in clean or "baseUrl" in clean or "region" in clean:
            raise VoiceError(400, "invalid", "只能选择一种语音连接")
        for connection, source, region in _speech_sources(root):
            if connection.id == clean["connectionId"] and source == provider:
                if region:
                    clean["region"] = region
                return clean
        raise VoiceError(409, "voice.connection_missing", "这台运行时没有这个语音连接")
    previous, _ = _saved(root) if root else (None, True)
    if root and (not previous or previous.get("provider") != provider or previous.get("connectionId")):
        data, _ = provider_keys.read(root)
        sources = data.get("speechSources")
        previous = sources.get(provider) if isinstance(sources, dict) else None
    previous = previous if isinstance(previous, dict) and previous.get("provider") == provider else {}
    if provider == "local":
        url = clean.get("baseUrl") or previous.get("baseUrl") or ""
        try:
            parts = urlsplit(url)
            valid = parts.scheme in ("http", "https") and parts.hostname and not (
                parts.username or parts.password or parts.query or parts.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise VoiceError(400, "invalid", "本地服务要给 http(s) 地址")
        clean["baseUrl"] = url.rstrip("/")
        if "apiKey" not in clean and previous.get("baseUrl") == clean["baseUrl"] and previous.get("apiKey"):
            clean["apiKey"] = previous["apiKey"]
    elif "baseUrl" in clean:
        raise VoiceError(400, "invalid", "只有本地服务能指定地址")
    if provider == "mimo":
        clean["region"] = clean.get("region") or previous.get("region") or "cn"
        if clean["region"] not in _MIMO_REGIONS:
            raise VoiceError(400, "invalid", "请选择 MiMo 套餐所在地区")
    elif "region" in clean:
        raise VoiceError(400, "invalid", "只有 MiMo 套餐需要选择地区")
    if provider != "local" and not clean.get("apiKey"):
        if previous.get("region") == clean.get("region") and previous.get("apiKey"):
            clean["apiKey"] = previous["apiKey"]
        else:
            raise VoiceError(400, "invalid", "要填这家服务的 API Key")
    return clean


def save(root: str, record: Dict[str, str]) -> None:
    def update(data: Dict[str, Any]) -> None:
        previous = data.get("speech")
        sources = data.get("speechSources")
        if not isinstance(sources, dict):
            sources = {}
        if isinstance(previous, dict) and previous.get("provider") in _MODELS and not previous.get("connectionId"):
            sources[previous["provider"]] = previous
        if not record.get("connectionId"):
            sources.pop(record["provider"], None)
        if sources:
            data["speechSources"] = sources
        else:
            data.pop("speechSources", None)
        data["speech"] = record

    provider_keys.update(root, update)


def remove(root: str, backup_provider: str | None = None) -> None:
    if backup_provider is not None and backup_provider not in _MODELS:
        raise VoiceError(400, "voice.provider_unsupported", "这台服务不支持这家语音服务")

    def update(data: Dict[str, Any]) -> None:
        sources = data.get("speechSources")
        if backup_provider is not None:
            if isinstance(sources, dict):
                sources.pop(backup_provider, None)
        else:
            previous = data.pop("speech", None)
            if isinstance(previous, dict) and not previous.get("connectionId") and isinstance(sources, dict):
                sources.pop(previous.get("provider"), None)
        if sources == {}:
            data.pop("speechSources", None)

    provider_keys.update(root, update)


def _test_signature(root: str, record: Dict[str, str], expires: int) -> str:
    payload = json.dumps([root, record, expires], sort_keys=True).encode()
    return hmac.digest(_TEST_KEY, payload, "sha256").hex()


def check_test(root: str, record: Dict[str, str], token: Any) -> None:
    if isinstance(token, str) and re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", token):
        until, signature = token.split(".", 1)
        expires = int(until)
        if expires >= time.time() and hmac.compare_digest(_test_signature(root, _resolve_record(root, record), expires), signature):
            return
    raise VoiceError(409, "voice.test_required", "请先用当前配置测试转录，再保存")


async def test_settings(root: str, record: Dict[str, str]) -> Dict[str, str]:
    resolved = _resolve_record(root, record)
    expires = int(time.time()) + _TEST_TTL
    signature = _test_signature(root, resolved, expires)
    filename, mime = ("speech_sample.webm", "audio/webm") if resolved["provider"] == "mimo" else (
        "speech_sample.mp3", "audio/mpeg")
    sample = Path(__file__).with_name(filename).read_bytes()
    text = await _transcribe_record(resolved, sample, mime, "en")
    if not text:
        raise VoiceError(422, "voice.test_empty", "语音服务没有返回示例录音的文字")
    return {"text": text, "testToken": f"{expires}.{signature}"}


def _endpoint(record: Dict[str, str]) -> Tuple[str, str, Dict[str, str]]:
    """转写地址、模型、请求头。"""
    provider = record["provider"]
    key = record.get("apiKey", "")
    if provider == "mimo":
        return _MIMO_REGIONS[record.get("region", "cn")] + "/chat/completions", record.get("model") or _MODELS["mimo"][0], {
            "Authorization": f"Bearer {key}",
        }
    if provider == "elevenlabs":
        return _ELEVENLABS + "/speech-to-text", record.get("model") or "scribe_v1", {"xi-api-key": key}
    base, model = _OPENAI_FORMAT[provider]
    base = record.get("baseUrl") or base
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return base + "/audio/transcriptions", record.get("model") or model, headers


async def _http(method: str, url: str, *, headers: Dict[str, str], form: Any = None,
                timeout: float = 60, json_body: Any = None) -> Tuple[int, Any]:
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.request(method, url, headers=headers, data=form, json=json_body, allow_redirects=False) as response:
                try:
                    payload = await response.json(content_type=None)
                except Exception:  # noqa: BLE001 —— 不是 JSON 也只看状态码
                    payload = None
                return response.status, payload
    except Exception as error:  # noqa: BLE001
        raise VoiceError(502, "voice.unavailable", "连不上语音服务") from error


async def verify(record: Dict[str, str]) -> None:
    """不花钱地试一下 Key：OpenAI 格式查模型列表，ElevenLabs 查账号。"""
    url, _model, headers = _endpoint(record)
    probe = (_ELEVENLABS + "/user") if record["provider"] == "elevenlabs" else url.rsplit("/audio/", 1)[0] + "/models"
    status, _payload = await _http("GET", probe, headers=headers, timeout=15)
    if status in (401, 403):
        raise VoiceError(400, "voice.key_invalid", "语音服务不认这个 Key")
    if record["provider"] != "local" and status >= 400:
        raise VoiceError(502, "voice.unavailable", f"语音服务返回了 {status}")


async def transcribe(root: str, audio: bytes, content_type: str, language: str = "") -> str:
    record, _readable = _saved(root)
    if record is None:
        raise VoiceError(422, "voice.off", "这台服务还没有设置语音转文字")
    return await _transcribe_record(_resolve_record(root, record), audio, content_type, language)


async def _transcribe_record(record: Dict[str, str], audio: bytes, content_type: str, language: str) -> str:
    import aiohttp

    url, model, headers = _endpoint(record)
    if record["provider"] == "mimo":
        from src.web.speech_audio import mimo_audio

        audio, content_type = await mimo_audio(audio, content_type)
        data = base64.b64encode(audio).decode("ascii")
        status, payload = await _http("POST", url, headers=headers, timeout=120, json_body={
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": f"data:{content_type};base64,{data}"}},
            ]}],
            "asr_options": {"language": language if language in ("zh", "en") else "auto"},
        })
        try:
            text = payload["choices"][0]["message"]["content"]
        except (TypeError, IndexError, KeyError):
            text = None
    else:
        form = aiohttp.FormData()
        form.add_field("file", audio, filename="voice." + _extension(content_type), content_type=content_type)
        form.add_field("model_id" if record["provider"] == "elevenlabs" else "model", model)
        if re.fullmatch(r"[a-z]{2}", language or "") and model != "gpt-transcribe":
            form.add_field("language_code" if record["provider"] == "elevenlabs" else "language", language)
        status, payload = await _http("POST", url, headers=headers, form=form, timeout=120)
        text = payload.get("text") if isinstance(payload, dict) else None
    if status in (401, 403):
        raise VoiceError(502, "voice.key_invalid", "语音服务不认这个 Key，请所有者检查语音设置")
    if status in (402, 429):
        raise VoiceError(503, "voice.quota", "语音服务额度不足或请求过多")
    if status >= 400 or not isinstance(text, str):
        raise VoiceError(502, "voice.unavailable", f"语音服务没能转写（{status}）")
    return " ".join(text.split())[:20000]


# ── 上传表单 ─────────────────────────────────────────────────────────────────

def parse_form(content_type: str, body: bytes) -> Tuple[Dict[str, str], Optional[Tuple[bytes, str]]]:
    """multipart/form-data → (文字字段, (文件字节, 文件声明的类型))。"""
    if not content_type.lower().startswith("multipart/form-data") or "boundary=" not in content_type:
        raise VoiceError(400, "invalid", "要用 multipart/form-data 上传")
    message = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n"
                                                  + body)
    if not message.is_multipart():
        raise VoiceError(400, "invalid", "上传的表单无效")
    fields: Dict[str, str] = {}
    upload = None
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str):
            continue
        payload = part.get_payload(decode=True) or b""
        if name == "file":
            upload = (payload, part.get_content_type())
        elif len(payload) <= 8192:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, upload


def sniff(audio: bytes) -> Optional[str]:
    if audio.startswith(b"\x1a\x45\xdf\xa3"):
        return _AUDIO_TYPES["webm"]
    if audio[4:8] == b"ftyp":
        return _AUDIO_TYPES["mp4"]
    if audio.startswith(b"OggS"):
        return _AUDIO_TYPES["ogg"]
    if audio.startswith(b"RIFF") and audio[8:12] == b"WAVE":
        return _AUDIO_TYPES["wav"]
    if audio.startswith(b"ID3") or audio[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return _AUDIO_TYPES["mpeg"]
    return None


def _extension(content_type: str) -> str:
    return {"audio/webm": "webm", "audio/mp4": "m4a", "audio/ogg": "ogg", "audio/wav": "wav",
            "audio/mpeg": "mp3"}.get(content_type, "bin")


def check_fields(fields: Dict[str, str]) -> Dict[str, Any]:
    try:
        duration = int(float(fields.get("durationMs", "")))
        peaks = json.loads(fields.get("peaks") or "[]")
    except (ValueError, TypeError) as error:
        raise VoiceError(400, "invalid", "录音的时长或波形无效") from error
    if not MIN_MS <= duration <= MAX_MS:
        raise VoiceError(400, "voice.length", "录音要在 0.7 秒到 5 分钟之间")
    if not isinstance(peaks, list) or len(peaks) > PEAKS or any(
            type(p) not in (int, float) or not 0 <= p <= 1 for p in peaks):
        raise VoiceError(400, "invalid", "波形无效")
    client = fields.get("clientId", "").strip()
    if not client or len(client) > 120:
        raise VoiceError(400, "invalid", "缺 clientId")
    return {"durationMs": duration, "peaks": [round(float(p), 3) for p in peaks], "clientId": client,
            "threadId": fields.get("threadId") or None, "replyTo": fields.get("replyTo") or None,
            "language": (fields.get("language") or "")[:2].lower()}


# ── 录音的存放 ────────────────────────────────────────────────────────────────

def _dir(root: str) -> Path:
    return state_dir(root) / "voice"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise


@contextmanager
def sending(root: str, channel: str, author: str, client: str):
    """Keep one in-flight upload per conversation, author and retry key."""
    key = (os.path.realpath(root), channel, author, client)
    with _SEND_LOCK:
        if key in _SENDING:
            raise VoiceError(409, "voice.sending", "这条语音还在发送，请稍后重试")
        _SENDING.add(key)
    try:
        yield
    finally:
        with _SEND_LOCK:
            _SENDING.discard(key)


def store_clip(root: str, audio: bytes, content_type: str, *, channel: str, scope: str, author: str,
               client: str) -> Dict[str, Any]:
    folder = _dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    _forget_expired(root)
    clip_id = secrets.token_urlsafe(18)
    expires = _now() + timedelta(days=KEEP_DAYS)
    record = {"id": clip_id, "channel": channel, "scope": scope, "author": author, "client": client,
              "contentType": content_type, "createdAt": _stamp(_now()), "expiresAt": _stamp(expires)}
    recording = folder / f"{clip_id}.audio"
    _write(recording, audio)
    try:
        _write(folder / f"{clip_id}.json", json.dumps(record).encode("utf-8"))
    except OSError:
        recording.unlink(missing_ok=True)
        raise
    return record


def clip(root: str, clip_id: str) -> Optional[Dict[str, Any]]:
    if not _CLIP.fullmatch(clip_id or ""):
        return None
    try:
        record = json.loads((_dir(root) / f"{clip_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("id") == clip_id else None


def expired(record: Dict[str, Any]) -> bool:
    try:
        return datetime.fromisoformat(str(record["expiresAt"]).replace("Z", "+00:00")) <= _now()
    except (KeyError, ValueError):
        return True


def audio(root: str, record: Dict[str, Any]) -> Optional[bytes]:
    try:
        return (_dir(root) / f"{record['id']}.audio").read_bytes()
    except OSError:
        return None


def find_sent_main_clip(root: str, *, channel: str, author: str, client: str,
                        message_exists) -> Optional[Dict[str, Any]]:
    """回执只认已发送的录音；旧录音和未落回执的录音以实际消息为准。"""
    indexed = {meta.get("clipId"): message for message, meta in main_voices(root).items()
               if isinstance(meta, dict) and isinstance(meta.get("clipId"), str)}
    for path in _dir(root).glob("*.json"):
        if path.name == "main_index.json":
            continue
        record = clip(root, path.stem)
        if not record or (record.get("channel"), record.get("author"), record.get("client")) != (channel, author, client):
            continue
        message = indexed.get(record["id"])
        if record.get("sent") is True or (message and message_exists(message)):
            return record
    return None


def mark_clip_sent(root: str, record: Dict[str, Any]) -> None:
    path = _dir(root) / f"{record['id']}.json"
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        _write(temporary, json.dumps({**record, "sent": True}).encode("utf-8"))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def drop_clip(root: str, clip_id: str) -> None:
    for suffix in (".audio", ".json"):
        try:
            (_dir(root) / f"{clip_id}{suffix}").unlink()
        except OSError:
            pass


def _forget_expired(root: str) -> None:
    """过期的录音删掉音频，留下记录（回放回 410 而不是 404）。"""
    folder = _dir(root)
    for path in folder.glob("*.json"):
        record = clip(root, path.stem) if path.name != "main_index.json" else None
        if record and expired(record):
            try:
                (folder / f"{record['id']}.audio").unlink()
            except OSError:
                pass


def voice_meta(record: Dict[str, Any], fields: Dict[str, Any], *, no_words: bool = False) -> Dict[str, Any]:
    meta = {"clipId": record["id"], "durationMs": fields["durationMs"], "peaks": fields["peaks"],
            "expiresAt": record["expiresAt"]}
    if no_words:
        meta["noWords"] = True
    return meta


# ── 主助理私聊里的语音条：消息 id → meta.voice ──────────────────────────────────
# 主要聊天的记录是会话本身（只有文字），语音条另记一份，读的时候按消息 id 附上。

def _index_path(root: str) -> Path:
    return _dir(root) / "main_index.json"


def main_voices(root: str) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(_index_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_main_voice(root: str, message_id: str, meta: Optional[Dict[str, Any]]) -> None:
    with _LOCK:
        data = main_voices(root)
        if meta is None:
            if data.pop(message_id, None) is None:
                return
        else:
            data[message_id] = meta
        path = _index_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, path)


def attach_main_voices(root: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    voices = main_voices(root)
    if not voices:
        return rows
    for row in rows:
        found = voices.get(row.get("id"))
        if found:
            row["meta"] = {**(row.get("meta") or {}), "voice": found}
    return rows

