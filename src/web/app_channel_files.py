"""频道和成员私信里的附件：Desktop 与 iPhone 共用的一道门（ADR-039 第 6 步之后，频道附件所有者和成员一起有）。

- 存在团队共享附件库（``workflow/members/channel_attachments.py``），每个附件绑定上传时的那个对话。
- 谁能传：能在这个对话里发言（在册、没归档、有发言权限；仅用本机模型的频道不收），并且持有「上传文件」。
- 谁能取：读得到这个对话的人，并且附件确实属于这个对话。
- 消息正文里用 ``[📎 名字](vorto-artifact://chatt_…)`` 引用附件（iPhone 早就这样写），两端都认。
- agent 不读附件内容：频道里的 agent 只看到附件名，内容要人自己打开。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from email import policy
from email.parser import BytesParser
import json
import os
import re
from typing import Any, Dict, Tuple
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import Response

from src.workflow.members.channel_attachments import MAX_FILE_BYTES

_SAFE_FILENAME_RE = re.compile(r"[^\w.\- ()一-鿿]+")
# 只有这些图片按原类型、页内显示（预览缩略图）；其它一律按下载给，浏览器不解释内容
_INLINE_IMAGES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
# multipart 或 base64 的编码开销，再留一点表单头
_MAX_BODY_BYTES = MAX_FILE_BYTES * 4 // 3 + 64 * 1024


class AttachmentError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def safe_filename(raw: str) -> str:
    base = os.path.basename(str(raw or "").strip().replace("\\", "/"))
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return "attachment.bin"
    return cleaned[:160]


def _too_large() -> AttachmentError:
    return AttachmentError(413, "file_too_large", f"单个附件不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MB")


async def _body(request: Request) -> bytes:
    """按上限读正文：声明的长度超了直接拒，边读边数，超了就停。"""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > _MAX_BODY_BYTES:
        raise _too_large()
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise _too_large()
        body.extend(chunk)
    return bytes(body)


def _form_file(content_type: str, body: bytes) -> Tuple[str, str, bytes]:
    """从 multipart 里取出唯一的 ``file`` 字段（不依赖 python-multipart，与云盘上传同一做法）。"""
    invalid = AttachmentError(400, "invalid_attachment", "附件表单无效")
    if "\r" in content_type or "\n" in content_type:
        raise invalid
    message = BytesParser(policy=policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body)
    if not message.is_multipart() or message.defects:
        raise invalid
    files = [part for part in message.iter_parts()
             if part.get_param("name", header="Content-Disposition") == "file" and not part.is_multipart()]
    if len(files) != 1:
        raise invalid
    part = files[0]
    return part.get_filename() or "", part.get_content_type(), part.get_payload(decode=True) or b""


async def read_upload(request: Request) -> Tuple[str, str, str, bytes]:
    """读一个附件：Desktop 传 multipart 的 ``file``，iPhone 网关传 JSON 的 ``dataBase64``。返回（文件名、标题、类型、内容）。"""
    content_type = request.headers.get("content-type", "")
    kind = content_type.split(";")[0].strip().lower()
    if kind not in {"multipart/form-data", "application/json"}:
        raise AttachmentError(415, "invalid_attachment", "附件要用表单或 JSON 上传")
    raw = await _body(request)
    if kind == "multipart/form-data":
        name, mime, data = await asyncio.to_thread(_form_file, content_type, raw)
        title = ""
    else:
        try:
            body: Dict[str, Any] = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("not an object")
            data = base64.b64decode(str(body.get("dataBase64") or ""), validate=True)
        except (ValueError, binascii.Error, TypeError, UnicodeError):
            raise AttachmentError(400, "invalid_attachment", "附件编码无效") from None
        name, mime, title = str(body.get("filename") or ""), str(body.get("mimeType") or ""), str(body.get("title") or "")
    if not data:
        raise AttachmentError(400, "empty_file", "附件内容不能为空")
    if len(data) > MAX_FILE_BYTES:
        raise _too_large()
    filename = safe_filename(name)
    clean_mime = mime.strip().lower()[:120] or "application/octet-stream"
    return filename, (title.strip()[:180] or filename), clean_mime, data


def described(saved: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": saved["id"], "title": saved["title"], "filename": saved["filename"],
            "mimeType": saved["mime_type"], "size": saved["size"], "kind": "file"}


def file_response(meta: Dict[str, Any], data: bytes) -> Response:
    name = safe_filename(str(meta.get("filename") or "attachment.bin"))
    stored = str(meta.get("mime_type") or "")
    image = stored in _INLINE_IMAGES
    disposition = "inline" if image else "attachment"
    return Response(data, media_type=stored if image else "application/octet-stream", headers={
        "Cache-Control": "no-store",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name, safe='')}",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    })
