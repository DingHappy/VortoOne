"""Saved models of the bundled desktop, read by the local runtime only."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

_SETTINGS_PATH = "VORTOONE_DESKTOP_MODEL_SETTINGS_FILE"
_HEADER = "# VortoOne model profiles: "
_MAX_SETTINGS_BYTES = 1024 * 1024
_PROFILE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DESKTOP_CHOICE = re.compile(r"\s*custom:\s*cred-[0-9a-f]{12}\s*:desktop:", re.IGNORECASE)
_QUOTED_FIELD = re.compile(
    r'^(OPENAI_API_BASE|OPENAI_API_KEY|DEFAULT_MODEL|OPENAI_CUSTOM_HEADERS)="((?:[^"\\]|\\["\\$])*)"\r?$',
    re.MULTILINE,
)


@dataclass(frozen=True)
class DesktopModel:
    profile_id: str
    base_url: str
    model: str
    api_key: str = field(repr=False)
    custom_headers: str | None = field(default=None, repr=False)

    @property
    def choice(self) -> str:
        # Match the existing endpoint-model shape so older runtimes also stop on an unregistered choice.
        identity = json.dumps([self.profile_id, self.base_url, self.model], ensure_ascii=False)
        fingerprint = hashlib.sha256(identity.encode()).hexdigest()[:12]
        return f"custom:cred-{fingerprint}:desktop:{self.profile_id}"

    @property
    def service(self) -> str:
        return urlsplit(self.base_url).netloc


def is_desktop_choice(model: object) -> bool:
    return isinstance(model, str) and _DESKTOP_CHOICE.match(model) is not None


def _profile(item: object) -> DesktopModel | None:
    from src.llm.providers import direct_keyless_endpoint, model_transport_allowed

    if not isinstance(item, dict):
        return None
    identity, base, model, key = (item.get(name) for name in ("id", "base_url", "model", "api_key"))
    if not (
        isinstance(identity, str) and isinstance(base, str)
        and isinstance(model, str) and isinstance(key, str)
    ):
        return None
    if not _PROFILE_ID.fullmatch(identity) or not model.strip() or len(model.encode()) > 256:
        return None
    if not base or len(base) > 2048 or any(char.isspace() for char in base) or len(key.encode()) > 16384:
        return None
    if any(char in value for value in (base, model, key) for char in "\r\n\0"):
        return None
    try:
        parsed = urlsplit(base)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment):
            return None
        _ = parsed.port
    except ValueError:
        return None
    if not key.strip() and (item.get("custom_headers") or not direct_keyless_endpoint(base)):
        return None
    headers = item.get("custom_headers")
    if not model_transport_allowed(base, key, headers):
        return None
    if isinstance(headers, str) and "\0" in headers:
        return None
    return DesktopModel(identity, base, model, key.strip(), headers if isinstance(headers, str) else None)


@lru_cache(maxsize=1)
def _load(path: str) -> tuple[DesktopModel | None, tuple[DesktopModel, ...]]:
    return _read(path, allow_legacy=True)


def _read(path: str, *, allow_legacy: bool) -> tuple[DesktopModel | None, tuple[DesktopModel, ...]]:
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(_MAX_SETTINGS_BYTES + 1)
        if len(raw) > _MAX_SETTINGS_BYTES:
            return None, ()
        text = raw.decode("utf-8")
        lines = [line.removesuffix("\r") for line in text.split("\n")]
        headers = [line.removeprefix(_HEADER) for line in lines if line.startswith(_HEADER)]
        if not headers:
            return _legacy() if allow_legacy else (None, ())
        if len(headers) != 1:
            return None, ()
        metadata = json.loads(headers[0])
        if not isinstance(metadata, dict) or metadata.get("version") != 1:
            return None, ()
        additional = metadata.get("additional")
        if not isinstance(additional, list) or len(additional) > 19:
            return None, ()
        # V1 stores the default in quoted dotenv fields and encodes literal backslash, quote and dollar.
        values = {match[1]: re.sub(r'\\(["\\$])', r'\1', match[2]) for match in _QUOTED_FIELD.finditer(text)}
        default = _profile({
            "id": metadata.get("default_id"), "base_url": values.get("OPENAI_API_BASE"),
            "model": values.get("DEFAULT_MODEL"), "api_key": values.get("OPENAI_API_KEY"),
            "custom_headers": values.get("OPENAI_CUSTOM_HEADERS"),
        })
        models = [default] if default else []
        seen = {metadata.get("default_id")} if isinstance(metadata.get("default_id"), str) else set()
        for item in additional:
            profile = _profile(item)
            if profile and profile.profile_id not in seen:
                models.append(profile)
                seen.add(profile.profile_id)
        return default, tuple(models)
    except FileNotFoundError:
        return _legacy() if allow_legacy else (None, ())
    except (OSError, UnicodeError, ValueError):
        return None, ()


def _legacy() -> tuple[DesktopModel | None, tuple[DesktopModel, ...]]:
    # A legacy file has no additional entries. The native host already loaded its allowed dotenv values.
    from src.llm.client import DEFAULT_LLM_BASE_URL

    key = os.getenv("OPENAI_API_KEY", "")
    model = _profile({
        "id": "existing",
        "base_url": os.getenv("OPENAI_API_BASE") or (DEFAULT_LLM_BASE_URL if key else ""),
        "model": os.getenv("DEFAULT_MODEL") or os.getenv("OPENAI_MODEL") or os.getenv("VORTOONE_MODEL"),
        "api_key": key,
        "custom_headers": os.getenv("OPENAI_CUSTOM_HEADERS"),
    })
    return model, (model,) if model else ()


_refreshed: tuple[str, DesktopModel, tuple[DesktopModel, ...]] | None = None


def managed_settings_path() -> str | None:
    path = os.getenv(_SETTINGS_PATH)
    return path if path and Path(path).is_absolute() else None


def refresh() -> tuple[DesktopModel | None, tuple[DesktopModel, ...]]:
    """Publish a complete native snapshot under the same lock as the default endpoint."""
    from src.llm import endpoints

    global _refreshed
    path = managed_settings_path()
    if not path:
        return None, ()
    with endpoints.LOCK:
        default, models = _read(path, allow_legacy=False)
        if default is not None:
            _refreshed = (path, default, models)
        return default, models


def saved() -> tuple[DesktopModel | None, tuple[DesktopModel, ...]]:
    from src.llm import endpoints

    path = managed_settings_path()
    if os.getenv("VORTOONE_BUNDLED_DESKTOP") != "1" or not path:
        return None, ()
    with endpoints.LOCK:
        if _refreshed is not None and _refreshed[0] == path:
            return _refreshed[1], _refreshed[2]
        return _load(path)


def default_id() -> str:
    default, _ = saved()
    return default.choice if default else ""


def assigned(model: str | None) -> str:
    return model if model and model not in {"auto", "default"} else default_id()


def resolve(model: str) -> DesktopModel | None:
    _, models = saved()
    return next((profile for profile in models if profile.choice == model.strip()), None)
