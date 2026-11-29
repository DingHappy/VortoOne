"""Extract bounded text from synthetic files without reading local documents."""
import io
import sys
import zipfile

import pytest

from src.agents.personal_codex_document import (
    MAX_CODEX_DOCUMENT_BYTES,
    MAX_CODEX_DOCUMENT_CHARS,
    CodexDocumentError,
    extract_codex_document,
)


def docx(text, *, content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Override PartName="/word/document.xml" ContentType="{content_type}"/></Types>'
        ))
        archive.writestr("word/document.xml", text)
        archive.writestr("word/_rels/document.xml.rels", "Not XML. Attachment extraction never reads relationships.")
    return result.getvalue()


def pdf(text, pages=1):
    stream = b"BT /F1 16 Tf 20 60 Td (" + text + b") Tj ET"
    kids = b" ".join(b"%d 0 R" % index for index in range(5, 5 + pages))
    parts = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ] + [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
         b"/Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>"] * pages
    data = b"%PDF-1.4\n"
    offsets = []
    for number, part in enumerate(parts, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n" % number + part + b"\nendobj\n"
    start = len(data)
    return (data + b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1)
            + b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
            + b"trailer\n<< /Root 1 0 R /Size %d >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets) + 1, start))


def test_text_reads_utf8_bom_and_normalizes_newlines():
    assert extract_codex_document("Résumé.MD", "\ufeff标题\r\n平面设计\r".encode()) == "标题\n平面设计"


@pytest.mark.parametrize("filename,data,message", [
    ("brief.txt", b"\xff", "UTF-8"),
    ("secret/brief.txt", b"data", "文件名"),
    ("brief.txt", b"\x00word", "文本字符"),
    ("brief.txt", b"a" * (MAX_CODEX_DOCUMENT_BYTES + 1), "8 MiB"),
    ("brief.txt", b"a" * (MAX_CODEX_DOCUMENT_CHARS + 1), "2 万字"),
    ("brief.docx", b"PK\x03\x04bad", "无法读取"),
    ("brief.pdf", b"not PDF", "格式不符"),
])
def test_rejects_invalid_or_oversized_documents(filename, data, message):
    with pytest.raises(CodexDocumentError, match=message):
        extract_codex_document(filename, data)


def test_docx_reads_word_body_without_relationships_or_field_instructions():
    data = docx('''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <w:body><w:p><w:r><w:t>设计师</w:t><w:tab/><w:t>5 年</w:t></w:r></w:p>
      <w:altChunk/><w:p><w:r><w:instrText>do not resolve this field</w:instrText><w:t>技能</w:t><w:br/>
      <w:t>调研</w:t></w:r></w:p></w:body></w:document>''')
    assert extract_codex_document("履历.docx", data) == "设计师\t5 年\n技能\n调研"


def test_docx_rejects_entity_declarations_and_macro_enabled_document_type():
    with pytest.raises(CodexDocumentError, match="XML"):
        extract_codex_document("x.docx", docx('<!DOCTYPE root [<!ENTITY x "data">]><root>&x;</root>'))
    with pytest.raises(CodexDocumentError, match="普通 DOCX"):
        extract_codex_document("x.docx", docx("<root/>", content_type="application/vnd.ms-word.document.macroEnabled.main+xml"))


@pytest.mark.skipif(sys.platform != "darwin", reason="PDF text extraction uses Apple PDFKit")
def test_pdfkit_reads_synthetic_pdf_with_page_and_text_limits():
    assert extract_codex_document("resume.pdf", pdf(b"Synthetic resume")) == "Synthetic resume"
    with pytest.raises(CodexDocumentError, match="20 页"):
        extract_codex_document("resume.pdf", pdf(b"Synthetic resume", pages=21))
    with pytest.raises(CodexDocumentError, match="可提取的文字"):
        extract_codex_document("resume.pdf", pdf(b""))
