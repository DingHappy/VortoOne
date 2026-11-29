"""Read text from bytes of a document explicitly attached to a personal Codex turn."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import PurePath


MAX_CODEX_DOCUMENT_BYTES = 8 * 1024 * 1024
MAX_CODEX_DOCUMENT_CHARS = 20_000
_MAX_DOCX_PART_BYTES = 1024 * 1024
_MAX_DOCX_PARTS = 256
_MAX_PDF_PAGES = 20
_DOCUMENT_XML = "word/document.xml"
_WORD_NAMESPACES = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
_WORD_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_CONTENT_TYPE_TAGS = (
    "{http://schemas.openxmlformats.org/package/2006/content-types}Types",
    "{http://purl.oclc.org/ooxml/package/content-types}Types",
)


class CodexDocumentError(ValueError):
    """An unusable attachment, with a message safe to display in the chat."""


def validate_codex_document(filename: str, data: bytes) -> str:
    """Check the attachment format and inexpensive byte limits before parsing."""
    if not isinstance(filename, str) or len(filename) > 200 or any(
        char in "/\\" or ord(char) < 32 for char in filename
    ):
        raise CodexDocumentError("附件文件名无效")
    suffix = PurePath(filename).suffix.lower()
    if suffix not in {".txt", ".md", ".docx", ".pdf"}:
        raise CodexDocumentError("请选择 TXT、Markdown、DOCX 或含可选中文字的 PDF")
    if not isinstance(data, bytes) or not data:
        raise CodexDocumentError("附件没有可读取的内容")
    if len(data) > MAX_CODEX_DOCUMENT_BYTES:
        raise CodexDocumentError("附件超过 8 MiB，请缩小文件后重试")
    if (suffix == ".docx" and not data.startswith(b"PK\x03\x04")) or (
        suffix == ".pdf" and not data.startswith(b"%PDF-")
    ):
        raise CodexDocumentError("附件内容与文件格式不符")
    return suffix


def extract_codex_document(filename: str, data: bytes) -> str:
    suffix = validate_codex_document(filename, data)
    if suffix == ".docx":
        text = _docx_text(data)
    elif suffix == ".pdf":
        text = _pdf_text(data)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            raise CodexDocumentError("请将文本附件另存为 UTF-8 后重试") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise CodexDocumentError("附件没有可提取的文字，请提供可选中文字的文件")
    if any(ord(char) < 32 and char not in "\t\n" for char in text):
        raise CodexDocumentError("附件包含无法读取的文本字符")
    if len(text) > MAX_CODEX_DOCUMENT_CHARS:
        raise CodexDocumentError("附件文字超过 2 万字，请缩短内容后重试")
    return text


def _docx_xml(archive: zipfile.ZipFile, name: str) -> ET.Element:
    part = archive.getinfo(name)
    if (part.file_size > _MAX_DOCX_PART_BYTES or part.flag_bits & 1 or
            part.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}):
        raise CodexDocumentError("DOCX 附件正文过大或使用了不支持的压缩格式")
    with archive.open(part) as stream:
        raw = stream.read(_MAX_DOCX_PART_BYTES + 1)
    if len(raw) != part.file_size:
        raise CodexDocumentError("DOCX 附件结构有误")
    xml = raw.decode("utf-8-sig")
    # ElementTree does not resolve external entities. Refuse DTDs entirely so a
    # document cannot supply entity expansions, regardless of Python version.
    upper = xml.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise CodexDocumentError("DOCX 附件包含不支持的 XML 定义")
    return ET.fromstring(xml)


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if len(names) > _MAX_DOCX_PARTS or len(set(names)) != len(names):
                raise CodexDocumentError("DOCX 附件内的项目过多或有重复内容")
            types = _docx_xml(archive, "[Content_Types].xml")
            override = types.tag.removesuffix("Types") + "Override"
            if types.tag not in _CONTENT_TYPE_TAGS or not any(
                part.tag == override and part.get("PartName") == "/" + _DOCUMENT_XML
                and part.get("ContentType") == _WORD_CONTENT_TYPE for part in types
            ):
                raise CodexDocumentError("请提供普通 DOCX 文件")
            document = _docx_xml(archive, _DOCUMENT_XML)
    except (KeyError, UnicodeError, ET.ParseError, zipfile.BadZipFile, zlib.error, OSError, RuntimeError, EOFError):
        raise CodexDocumentError("无法读取此 DOCX 附件，请另存为普通 DOCX 后重试") from None

    namespace = next(("{" + item + "}" for item in _WORD_NAMESPACES if document.tag == f"{{{item}}}document"), "")
    body = document.find(namespace + "body") if namespace else None
    if body is None:
        raise CodexDocumentError("DOCX 附件没有有效正文")
    # Only read text from the main document. Never load package relationships,
    # alternate documents, external links, embedded files, or macro contents.
    text_parts = []
    markers = {namespace + "tab": "\t", namespace + "br": "\n", namespace + "cr": "\n"}
    for element in body.iter():
        if element.tag == namespace + "p":
            text_parts.append("\n")
        elif element.tag == namespace + "t":
            text_parts.append(element.text or "")
        elif element.tag in markers:
            text_parts.append(markers[element.tag])
    return "".join(text_parts)


_PDF_SCRIPT = """\
ObjC.import('Foundation');
ObjC.import('PDFKit');
function run(args) {
    const maxPages = Number(args[0]);
    const maxChars = Number(args[1]);
    const bytes = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
    const doc = $.PDFDocument.alloc.initWithData(bytes);
    if (!doc || doc.isNil()) return JSON.stringify({error: 'invalid'});
    if (doc.isEncrypted || doc.isLocked) return JSON.stringify({error: 'locked'});
    const count = Number(doc.pageCount);
    if (!count) return JSON.stringify({error: 'invalid'});
    if (count > maxPages) return JSON.stringify({error: 'pages'});
    let text = '';
    for (let i = 0; i < count; i++) {
        const page = doc.pageAtIndex(i);
        if (!page || page.isNil()) return JSON.stringify({error: 'invalid'});
        text += (ObjC.unwrap(page.string) || '') + '\\n';
        if (text.length > maxChars) return JSON.stringify({error: 'length'});
    }
    return JSON.stringify({text});
}
"""


def _pdf_text(data: bytes) -> str:
    if sys.platform != "darwin":
        raise CodexDocumentError("PDF 文字提取需要 Mac，可改传 TXT 或 DOCX")
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _PDF_SCRIPT,
             str(_MAX_PDF_PAGES), str(MAX_CODEX_DOCUMENT_CHARS)],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
            cwd="/", env={"PATH": os.defpath, "LC_ALL": "en_US.UTF-8"}, check=False,
        )
        if result.returncode != 0:
            raise ValueError
        parsed = json.loads(result.stdout)
        if not isinstance(parsed, dict):
            raise ValueError
    except subprocess.TimeoutExpired:
        raise CodexDocumentError("PDF 读取超时，请缩小文件或改传 TXT") from None
    except (OSError, ValueError):
        raise CodexDocumentError("无法读取此 PDF，请改传含可选中文字的 PDF 或 TXT") from None
    error = {
        "locked": "PDF 受加密保护，请提供可读取的副本",
        "pages": "PDF 超过 20 页，请提取需要的页面后重试",
        "length": "PDF 文字超过 2 万字，请缩短内容后重试",
    }.get(parsed.get("error"))
    if error is not None:
        raise CodexDocumentError(error)
    text = parsed.get("text")
    if not isinstance(text, str):
        raise CodexDocumentError("无法读取此 PDF，请改传含可选中文字的 PDF 或 TXT")
    return text
