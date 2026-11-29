"""Pin files uploaded to one local personal Codex session to their original version."""
from __future__ import annotations

import json
import re

from src.agents.personal_codex_document import MAX_CODEX_DOCUMENT_BYTES
from src.agents.tools.artifacts import ArtifactStore
from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions

MAX_ATTACHMENTS = 3
_UPLOAD_ID = re.compile(r"upload-[0-9a-f]{32}")
_MISSING = "请重新在这个个人 Codex 私聊上传附件"


def attachment_ids(value: object) -> list[str]:
    if (not isinstance(value, list) or not 1 <= len(value) <= MAX_ATTACHMENTS
            or any(not isinstance(item, str) or not _UPLOAD_ID.fullmatch(item) for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("每条消息最多可附 3 份从这个私聊上传的文件")
    return value


def pin_attachments(root: str, member: str, owner: dict, ids: list[str], *, codex_session: str | None = None) -> list[dict]:
    scope = PersonalCodexSessions(root, member, owner).session(codex_session, writable=True).key
    store = ArtifactStore(root, desktop_uploads=True)
    pinned = []
    for file_id in attachment_ids(ids):
        if not store.has_uploaded_file(file_id, 1):
            raise ValueError(_MISSING)
        meta = store.meta(file_id)
        if not meta or meta.get("codex_dm_scope") != scope:
            raise ValueError(_MISSING)
        snapshot = store.uploaded_version(meta, 1)
        if snapshot is None:
            raise ValueError(_MISSING)
        size, digest, name = (snapshot.get(key) for key in ("bytes", "sha256", "name"))
        if (type(size) is not int or not 0 < size <= MAX_CODEX_DOCUMENT_BYTES
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not isinstance(name, str) or not name):
            raise ValueError("附件版本无法核对，请重新上传")
        pinned.append({"id": file_id, "version": 1, "name": name, "bytes": size, "sha256": digest})
    return pinned


def attachment_context(root: str, member: str, owner: dict, manifest: list[dict], *,
                       codex_session: str | None = None) -> str:
    from src.agents.personal_codex_document import extract_codex_document

    if not isinstance(manifest, list) or any(not isinstance(item, dict) for item in manifest):
        raise ValueError(_MISSING)
    if pin_attachments(root, member, owner, [item.get("id") for item in manifest], codex_session=codex_session) != manifest:
        raise ValueError("附件已变化，请重新上传")
    store = ArtifactStore(root, desktop_uploads=True)
    documents = []
    for item in manifest:
        data = store.uploaded_file(item["id"], item["version"], item["bytes"], item["sha256"])
        if data is None:
            raise ValueError(_MISSING)
        documents.append({"filename": item["name"], "text": extract_codex_document(item["name"], data)})
    return json.dumps(documents, ensure_ascii=False)
