"""Wiki v2 可选 Embedding 语义向量配置、OpenAI 兼容 / 本机 Ollama 客户端与增量重建。"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from src.utils.state_dir import ensure_state_gitignore, state_dir
from src.workflow.wiki_index import pack_embedding

DEFAULT_OLLAMA_BASE = "http://127.0.0.1:11434/v1"
DEFAULT_OLLAMA_MODEL = "bge-m3"
_EMBEDDING_HINTS = ("embed", "bge", "nomic", "mxbai", "e5", "gte", "jina", "snowflake")


def _settings_path(root: str) -> Path:
    return state_dir(root) / "wiki" / "embedding.json"


def _default_settings() -> dict[str, Any]:
    return {
        "enabled": False,
        "provider": "ollama",
        "baseUrl": DEFAULT_OLLAMA_BASE,
        "model": DEFAULT_OLLAMA_MODEL,
        "credentialId": None,
        "autoIndex": True,
    }


def load_embedding_settings(root: str) -> dict[str, Any]:
    path = _settings_path(root)
    if not path.exists():
        return _default_settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _default_settings()
    if not isinstance(raw, dict):
        return _default_settings()
    base = _default_settings()
    base["enabled"] = bool(raw.get("enabled", False))
    provider = str(raw.get("provider") or "ollama")
    base["provider"] = provider if provider in ("ollama", "openai_compatible", "credential") else "ollama"
    base["baseUrl"] = str(raw.get("baseUrl") or DEFAULT_OLLAMA_BASE).strip().rstrip("/")
    base["model"] = str(raw.get("model") or DEFAULT_OLLAMA_MODEL).strip()
    cred_id = raw.get("credentialId")
    base["credentialId"] = str(cred_id).strip() if isinstance(cred_id, str) and cred_id.strip() else None
    base["autoIndex"] = bool(raw.get("autoIndex", True))
    return base


def save_embedding_settings(root: str, data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Embedding 配置必须是 JSON 对象")
    current = load_embedding_settings(root)
    enabled = bool(data.get("enabled", current["enabled"]))
    provider = str(data.get("provider", current["provider"])).strip()
    if provider not in ("ollama", "openai_compatible", "credential"):
        raise ValueError("provider 只能是 ollama、openai_compatible 或 credential")
    base_url = str(data.get("baseUrl", current["baseUrl"]) or "").strip().rstrip("/")
    if provider in ("ollama", "openai_compatible"):
        if not base_url.startswith(("http://", "https://")) or len(base_url) > 300:
            raise ValueError("baseUrl 必须是有效的 http:// 或 https:// 地址")
    model = str(data.get("model", current["model"]) or "").strip()
    if not model or len(model) > 160 or any(ord(c) < 32 for c in model):
        raise ValueError("必须提供有效的 Embedding 模型名称")
    cred_raw = data.get("credentialId", current["credentialId"])
    credential_id = str(cred_raw).strip() if isinstance(cred_raw, str) and cred_raw.strip() else None
    if provider == "credential" and not credential_id:
        raise ValueError("选择复用 AI 密钥时必须指定 credentialId")
    auto_index = bool(data.get("autoIndex", current["autoIndex"]))

    updated = {
        "enabled": enabled,
        "provider": provider,
        "baseUrl": base_url or DEFAULT_OLLAMA_BASE,
        "model": model,
        "credentialId": credential_id,
        "autoIndex": auto_index,
    }
    path = _settings_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(updated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    ensure_state_gitignore(root)
    return updated


def resolve_embedding_target(
    root: str,
    *,
    credential_resolver: Callable[[str, str], tuple[str, str] | None] | None = None,
) -> tuple[str, str, str] | None:
    """解析当前启用的 Embedding (base_url, api_key, model)；未启用或不可用返回 None。"""
    cfg = load_embedding_settings(root)
    if not cfg["enabled"] or not cfg["model"]:
        return None
    if cfg["provider"] == "ollama":
        return cfg["baseUrl"], "", cfg["model"]
    if cfg["provider"] == "credential":
        if not cfg["credentialId"] or credential_resolver is None:
            return None
        resolved = credential_resolver(root, cfg["credentialId"])
        if not resolved:
            return None
        base_url, api_key = resolved
        return base_url.rstrip("/"), api_key, cfg["model"]
    api_key = os.getenv("VORTOONE_WIKI_EMBEDDING_API_KEY", "").strip()
    return cfg["baseUrl"], api_key, cfg["model"]


def embed_texts(
    base_url: str,
    api_key: str,
    model: str,
    texts: list[str],
    *,
    timeout: float = 15.0,
) -> list[list[float]]:
    """调用标准 OpenAI 兼容 /embeddings 端点（兼容云端 API 与本机 Ollama）。"""
    if not texts:
        return []
    url = f"{base_url.rstrip('/')}/embeddings"
    payload = json.dumps({"model": model, "input": texts}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        body = json.loads(resp.read().decode("utf-8"))
    items = body.get("data")
    if not isinstance(items, list) or len(items) != len(texts):
        raise ValueError("Embedding 响应条目数与输入不一致")
    ordered = sorted(items, key=lambda item: int(item.get("index", 0)))
    vectors: list[list[float]] = []
    for item in ordered:
        vec = item.get("embedding")
        if not isinstance(vec, list) or not vec:
            raise ValueError("Embedding 向量无效")
        vectors.append([float(x) for x in vec])
    return vectors


def probe_ollama_models(base_url: str = "http://127.0.0.1:11434", *, timeout: float = 2.5) -> dict[str, Any]:
    """探测本机 Ollama 已拉取的模型（标出推荐的 Embedding 模型）。"""
    clean = base_url.strip().rstrip("/")
    if clean.endswith("/v1"):
        clean = clean[:-3]
    url = f"{clean}/api/tags"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError) as error:
        return {"reachable": False, "baseUrl": f"{clean}/v1", "models": [], "error": str(error)}

    models_out: list[dict[str, Any]] = []
    for entry in data.get("models") or ():
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        lower = name.lower()
        models_out.append({
            "name": name,
            "size": int(entry.get("size") or 0),
            "recommended": any(hint in lower for hint in _EMBEDDING_HINTS),
        })
    models_out.sort(key=lambda item: (not item["recommended"], item["name"]))
    return {"reachable": True, "baseUrl": f"{clean}/v1", "models": models_out, "error": None}


def rebuild_wiki_embeddings(
    root: str,
    *,
    credential_resolver: Callable[[str, str], tuple[str, str] | None] | None = None,
    batch_size: int = 16,
    max_chunks: int = 500,
) -> dict[str, Any]:
    """增量重建缺失或旧模型的 Wiki 章节向量（未变且同模型的块直接跳过）。"""
    from src.workflow.wiki import Wiki
    from src.workflow.wiki_index import ensure_indexed

    wiki = Wiki(root, None)  # type: ignore[arg-type]
    if not wiki.path.exists():
        return {"indexed": 0, "skipped": 0, "failed": 0, "totalChunks": 0, "model": None}

    with wiki._database(write=True) as conn:
        ensure_indexed(conn, Wiki._all(conn))
        total_chunks = int(conn.execute("SELECT COUNT(*) FROM page_chunks").fetchone()[0])

    target = resolve_embedding_target(root, credential_resolver=credential_resolver)
    if target is None:
        return {"indexed": 0, "skipped": total_chunks, "failed": 0, "totalChunks": total_chunks, "model": None}

    base_url, api_key, model = target
    with wiki._database() as conn:
        pending = conn.execute(
            "SELECT c.id, m.title, c.section, c.body FROM page_chunks c "
            "JOIN page_meta m ON m.page_id = c.page_id "
            "WHERE m.deleted_at IS NULL AND (c.embedding IS NULL OR c.embedding_model != ?) "
            "ORDER BY c.id ASC LIMIT ?",
            (model, max_chunks),
        ).fetchall()

    indexed = 0
    failed = 0
    for start in range(0, len(pending), batch_size):
        batch = pending[start:start + batch_size]
        texts = [
            f"{row['title']}\n{row['section']}\n{row['body']}".strip()[:2000]
            for row in batch
        ]
        try:
            vectors = embed_texts(base_url, api_key, model, texts)
        except Exception:  # noqa: BLE001
            failed += len(batch)
            continue
        with wiki._database(write=True) as conn:
            for row, vec in zip(batch, vectors):
                conn.execute(
                    "UPDATE page_chunks SET embedding = ?, embedding_model = ?, embedding_dim = ? WHERE id = ?",
                    (pack_embedding(vec), model, len(vec), int(row["id"])),
                )
        indexed += len(batch)

    return {
        "indexed": indexed,
        "skipped": max(0, total_chunks - len(pending)),
        "failed": failed,
        "totalChunks": total_chunks,
        "model": model,
    }
