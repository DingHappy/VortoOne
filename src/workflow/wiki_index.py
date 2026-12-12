"""Wiki v2 结构化索引、Markdown 章节分块、SQLite FTS5 全文检索与 RRF 混合融合。"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import struct
import unicodedata
from datetime import datetime, timezone
from typing import Any

INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_meta (
    page_id TEXT PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    folder TEXT NOT NULL,
    deleted_at TEXT,
    updated_at TEXT NOT NULL,
    source_key TEXT,
    source_path TEXT,
    content_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_page_meta_folder ON page_meta(folder, deleted_at);
CREATE INDEX IF NOT EXISTS idx_page_meta_source ON page_meta(source_key, source_path);

CREATE TABLE IF NOT EXISTS page_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    section TEXT NOT NULL,
    anchor TEXT NOT NULL,
    body TEXT NOT NULL,
    chunk_hash TEXT NOT NULL,
    embedding BLOB,
    embedding_model TEXT,
    embedding_dim INTEGER,
    updated_at TEXT NOT NULL,
    UNIQUE(page_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_page_chunks_page ON page_chunks(page_id);
CREATE INDEX IF NOT EXISTS idx_page_chunks_hash ON page_chunks(chunk_hash);

CREATE VIRTUAL TABLE IF NOT EXISTS page_chunks_fts USING fts5(
    title,
    folder,
    section,
    body,
    tokenize='unicode61'
);
"""

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _anchor(heading: str) -> str:
    folded = "".join(
        ch for ch in unicodedata.normalize("NFD", heading.lower())
        if unicodedata.category(ch) != "Mn"
    )
    cleaned = re.sub(r"[^\w]+", "-", folded.replace("_", "-")).strip("-")
    return cleaned or "section"


def cjk_index_text(text: str) -> str:
    """为 SQLite unicode61 补充中文 2-gram 分词，使中英文均可原生走 FTS5 BM25。"""
    raw = str(text or "")
    bigrams: list[str] = []
    for run in _CJK_RUN_RE.findall(raw):
        if len(run) == 1:
            bigrams.append(run)
        else:
            for idx in range(len(run) - 1):
                bigrams.append(run[idx:idx + 2])
    if not bigrams:
        return raw
    return f"{raw} {' '.join(bigrams)}"


def _fts_query(query: str) -> str:
    lowered = str(query or "").casefold()
    terms: list[str] = []
    seen: set[str] = set()
    for token in _ASCII_TOKEN_RE.findall(lowered):
        if token not in seen:
            seen.add(token)
            terms.append(f'"{token}"')
    for run in _CJK_RUN_RE.findall(lowered):
        if len(run) == 1:
            if run not in seen:
                seen.add(run)
                terms.append(f'"{run}"')
        else:
            for idx in range(len(run) - 1):
                gram = run[idx:idx + 2]
                if gram not in seen:
                    seen.add(gram)
                    terms.append(f'"{gram}"')
    return " OR ".join(terms[:24])


def chunk_markdown(body: str, *, max_chars: int = 750, overlap: int = 80) -> list[dict[str, str]]:
    """按 Markdown H1/H2/H3 切分章节，超长节按段落二次切块并保留重叠上下文。"""
    lines = str(body or "").splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_heading = ""
    current_lines: list[str] = []
    in_fence = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            current_lines.append(line)
            continue
        if not in_fence:
            match = _HEADING_RE.match(line)
            if match:
                if current_lines or current_heading:
                    sections.append((current_heading, current_lines))
                current_heading = match.group(2).strip()[:160]
                current_lines = []
                continue
        current_lines.append(line)
    if current_lines or current_heading:
        sections.append((current_heading, current_lines))

    chunks: list[dict[str, str]] = []
    for heading, sec_lines in sections:
        text = "\n".join(sec_lines).strip()
        if not text and not heading:
            continue
        anchor = _anchor(heading) if heading else ""
        if len(text) <= max_chars:
            digest = hashlib.sha256(f"{heading}\n{text}".encode("utf-8")).hexdigest()
            chunks.append({"section": heading, "anchor": anchor, "body": text, "chunk_hash": digest})
            continue

        paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
        buf = ""
        for para in paragraphs:
            if len(para) > max_chars:
                if buf:
                    digest = hashlib.sha256(f"{heading}\n{buf}".encode("utf-8")).hexdigest()
                    chunks.append({"section": heading, "anchor": anchor, "body": buf, "chunk_hash": digest})
                    buf = ""
                start = 0
                step = max(120, max_chars - overlap)
                while start < len(para):
                    piece = para[start:start + max_chars].strip()
                    if piece:
                        digest = hashlib.sha256(f"{heading}\n{piece}".encode("utf-8")).hexdigest()
                        chunks.append({"section": heading, "anchor": anchor, "body": piece, "chunk_hash": digest})
                    start += step
                continue
            candidate = f"{buf}\n\n{para}" if buf else para
            if len(candidate) <= max_chars:
                buf = candidate
            else:
                digest = hashlib.sha256(f"{heading}\n{buf}".encode("utf-8")).hexdigest()
                chunks.append({"section": heading, "anchor": anchor, "body": buf, "chunk_hash": digest})
                tail = buf[-overlap:].strip() if overlap > 0 and len(buf) > overlap else ""
                buf = f"{tail}\n\n{para}".strip() if tail else para
        if buf:
            digest = hashlib.sha256(f"{heading}\n{buf}".encode("utf-8")).hexdigest()
            chunks.append({"section": heading, "anchor": anchor, "body": buf, "chunk_hash": digest})

    if not chunks:
        digest = hashlib.sha256(b"").hexdigest()
        chunks.append({"section": "", "anchor": "", "body": "", "chunk_hash": digest})
    return chunks


def _delete_page_chunks(conn: sqlite3.Connection, page_id: str) -> None:
    ids = [row["id"] for row in conn.execute("SELECT id FROM page_chunks WHERE page_id = ?", (page_id,))]
    if ids:
        placeholders = ",".join("?" for _ in ids)
        conn.execute(f"DELETE FROM page_chunks_fts WHERE rowid IN ({placeholders})", ids)
        conn.execute("DELETE FROM page_chunks WHERE page_id = ?", (page_id,))


def index_page(
    conn: sqlite3.Connection,
    page: dict[str, Any],
    *,
    source_key: str | None = None,
    source_path: str | None = None,
    content_hash: str | None = None,
) -> list[int]:
    """在当前 SQLite 事务内同步更新 page_meta、page_chunks（保留未变块向量）及 FTS5 索引。"""
    page_id = str(page["id"])
    existing_meta = conn.execute(
        "SELECT source_key, source_path, content_hash FROM page_meta WHERE page_id = ?",
        (page_id,),
    ).fetchone()
    eff_source_key = source_key if source_key is not None else (existing_meta["source_key"] if existing_meta else None)
    eff_source_path = source_path if source_path is not None else (existing_meta["source_path"] if existing_meta else None)
    eff_hash = content_hash if content_hash is not None else (existing_meta["content_hash"] if existing_meta else None)

    conn.execute(
        "INSERT INTO page_meta(page_id, slug, title, folder, deleted_at, updated_at, source_key, source_path, content_hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(page_id) DO UPDATE SET "
        "slug=excluded.slug, title=excluded.title, folder=excluded.folder, "
        "deleted_at=excluded.deleted_at, updated_at=excluded.updated_at, "
        "source_key=excluded.source_key, source_path=excluded.source_path, content_hash=excluded.content_hash",
        (
            page_id,
            str(page.get("slug") or ""),
            str(page.get("title") or ""),
            str(page.get("folder") or ""),
            page.get("deletedAt"),
            str(page.get("updatedAt") or _now()),
            eff_source_key,
            eff_source_path,
            eff_hash,
        ),
    )

    if page.get("deletedAt"):
        _delete_page_chunks(conn, page_id)
        return []

    cached_vectors: dict[str, tuple[bytes, str, int]] = {}
    for row in conn.execute(
        "SELECT chunk_hash, embedding, embedding_model, embedding_dim FROM page_chunks "
        "WHERE page_id = ? AND embedding IS NOT NULL",
        (page_id,),
    ):
        cached_vectors[row["chunk_hash"]] = (row["embedding"], row["embedding_model"], int(row["embedding_dim"]))

    _delete_page_chunks(conn, page_id)
    chunks = chunk_markdown(str(page.get("body") or ""))
    title_fts = cjk_index_text(str(page.get("title") or ""))
    folder_fts = cjk_index_text(str(page.get("folder") or ""))
    now = _now()
    unembedded_ids: list[int] = []

    for idx, ch in enumerate(chunks):
        cached = cached_vectors.get(ch["chunk_hash"])
        emb_blob = cached[0] if cached else None
        emb_model = cached[1] if cached else None
        emb_dim = cached[2] if cached else None
        cur = conn.execute(
            "INSERT INTO page_chunks("
            "page_id, chunk_index, section, anchor, body, chunk_hash, "
            "embedding, embedding_model, embedding_dim, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (page_id, idx, ch["section"], ch["anchor"], ch["body"], ch["chunk_hash"],
             emb_blob, emb_model, emb_dim, now),
        )
        chunk_id = int(cur.lastrowid or 0)
        conn.execute(
            "INSERT INTO page_chunks_fts(rowid, title, folder, section, body) VALUES (?, ?, ?, ?, ?)",
            (chunk_id, title_fts, folder_fts, cjk_index_text(ch["section"]), cjk_index_text(ch["body"])),
        )
        if emb_blob is None:
            unembedded_ids.append(chunk_id)
    return unembedded_ids


def ensure_indexed(conn: sqlite3.Connection, pages: list[dict[str, Any]]) -> None:
    """对升级前已存在但尚未建立 page_meta/page_chunks 的历史页面按需补建索引。"""
    indexed_ids = {row["page_id"] for row in conn.execute("SELECT page_id FROM page_meta")}
    for page in pages:
        if page["id"] not in indexed_ids:
            index_page(conn, page)


def pack_embedding(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *(float(x) for x in vec))


def unpack_embedding(blob: bytes) -> tuple[float, ...]:
    dim = len(blob) // 4
    return struct.unpack(f"<{dim}f", blob)


def _cosine(a: list[float] | tuple[float, ...], b: tuple[float, ...]) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def hybrid_search_chunks(
    conn: sqlite3.Connection,
    allowed_page_ids: set[str],
    query: str,
    *,
    query_embedding: list[float] | None = None,
    embedding_model: str | None = None,
    limit: int = 12,
    rrf_k: int = 60,
) -> list[dict[str, Any]]:
    """严格在 allowed_page_ids（预过滤结果）内执行 FTS5 BM25 + 可选向量余弦相似度 RRF 融合检索。"""
    if not allowed_page_ids or limit <= 0:
        return []
    allowed_list = sorted(allowed_page_ids)
    placeholders = ",".join("?" for _ in allowed_list)

    fts_ranks: dict[int, int] = {}
    chunk_rows: dict[int, dict[str, Any]] = {}

    fts_expr = _fts_query(query)
    if fts_expr:
        try:
            rows = conn.execute(
                f"SELECT c.id, c.page_id, c.section, c.anchor, c.body, "
                f"bm25(page_chunks_fts, 3.0, 1.5, 2.5, 1.0) AS rank_score "
                f"FROM page_chunks_fts "
                f"JOIN page_chunks c ON c.id = page_chunks_fts.rowid "
                f"WHERE page_chunks_fts MATCH ? AND c.page_id IN ({placeholders}) "
                f"ORDER BY rank_score ASC LIMIT ?",
                [fts_expr, *allowed_list, max(limit * 3, 24)],
            ).fetchall()
        except sqlite3.Error:
            rows = []
        for pos, row in enumerate(rows, start=1):
            cid = int(row["id"])
            fts_ranks[cid] = pos
            chunk_rows[cid] = {
                "chunk_id": cid,
                "page_id": row["page_id"],
                "section": row["section"],
                "anchor": row["anchor"],
                "body": row["body"],
            }

    vec_ranks: dict[int, int] = {}
    if query_embedding and embedding_model:
        dim = len(query_embedding)
        vrows = conn.execute(
            f"SELECT id, page_id, section, anchor, body, embedding FROM page_chunks "
            f"WHERE page_id IN ({placeholders}) AND embedding IS NOT NULL "
            f"AND embedding_model = ? AND embedding_dim = ?",
            [*allowed_list, embedding_model, dim],
        ).fetchall()
        scored_vec: list[tuple[float, int, sqlite3.Row]] = []
        for row in vrows:
            sim = _cosine(query_embedding, unpack_embedding(row["embedding"]))
            if sim > 0.15:
                scored_vec.append((sim, int(row["id"]), row))
        scored_vec.sort(key=lambda item: item[0], reverse=True)
        for pos, (_, cid, row) in enumerate(scored_vec[: max(limit * 3, 24)], start=1):
            vec_ranks[cid] = pos
            chunk_rows.setdefault(
                cid,
                {
                    "chunk_id": cid,
                    "page_id": row["page_id"],
                    "section": row["section"],
                    "anchor": row["anchor"],
                    "body": row["body"],
                },
            )

    if not chunk_rows:
        return []

    fused: list[dict[str, Any]] = []
    for cid, info in chunk_rows.items():
        score = 0.0
        if cid in fts_ranks:
            score += 1.0 / (rrf_k + fts_ranks[cid])
        if cid in vec_ranks:
            score += 1.0 / (rrf_k + vec_ranks[cid])
        fused.append({
            **info,
            "score": score,
            "fts_rank": fts_ranks.get(cid),
            "vec_rank": vec_ranks.get(cid),
        })
    fused.sort(key=lambda item: (-item["score"], item["chunk_id"]))
    return fused[:limit]
