"""多 Harness 智能路由策略与双引擎协作流运行历史持久化。

- ``.vortoone/harness_routing.json``：工作区级路由偏好（日常对话 / 编码构建 / 交叉审查各自默认引擎 + 一键开关）；
- ``.vortoone/dual_pipeline_runs.json``：双引擎协作流的实时阶段进度（``preparing`` → ``building`` → ``reviewing`` → ``done`` / ``failed`` / ``merged``）与最近运行历史，刷新页面或切换设备不丢记录。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.utils.state_dir import state_dir

_ROUTING_FILENAME = "harness_routing.json"
_RUNS_FILENAME = "dual_pipeline_runs.json"
_MAX_RUNS = 30
# 运行记录的读改写串行：后台协作流、等额度的唤醒与界面操作会同时改同一个文件
_RUNS_LOCK = threading.RLock()
# 还在进行或等着接着做的运行：裁剪历史时不能丢
ACTIVE_STAGES = frozenset({"preparing", "building", "verifying", "reviewing"})
RESUMABLE_STAGES = frozenset({"waiting_quota", "interrupted"})

_BUILDER_PREFERENCE = ("codex", "claude-code", "opencode")
_REVIEWER_PREFERENCE = ("claude-code", "gemini-cli", "codex", "opencode", "pi", "qwen-code", "antigravity", "deepseek-harness")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def recommend_routing(ready_ids: Sequence[str]) -> Dict[str, str]:
    """根据当前本机已就绪 Harness 列表自动推荐最佳分工。"""
    ready = list(ready_ids)
    ready_set = set(ready)
    build = next((h for h in _BUILDER_PREFERENCE if h in ready_set), "")
    review = next((h for h in _REVIEWER_PREFERENCE if h in ready_set and h != build), "")
    if not review:
        review = next((h for h in _REVIEWER_PREFERENCE if h in ready_set), "") or build
    chat = "vortocode"
    return {
        "chatHarness": chat,
        "buildHarness": build,
        "reviewHarness": review,
    }


def load_routing_policy(workspace_root: str, ready_ids: Sequence[str] = ()) -> Dict[str, Any]:
    """读取工作区智能路由策略，并附带基于当前已就绪引擎的自动推荐值。"""
    rec = recommend_routing(ready_ids)
    path = state_dir(workspace_root) / _ROUTING_FILENAME
    raw = _read_json(path)
    saved = raw if isinstance(raw, dict) else {}
    enabled = bool(saved.get("enabled", True))
    chat_h = str(saved.get("chatHarness") or "").strip() or rec["chatHarness"]
    build_h = str(saved.get("buildHarness") or "").strip() or rec["buildHarness"]
    review_h = str(saved.get("reviewHarness") or "").strip() or rec["reviewHarness"]
    return {
        "enabled": enabled,
        "chatHarness": chat_h,
        "buildHarness": build_h,
        "reviewHarness": review_h,
        "recommended": rec,
        "updatedAt": saved.get("updatedAt"),
    }


def save_routing_policy(
    workspace_root: str,
    *,
    enabled: Optional[bool] = None,
    chat_harness: Optional[str] = None,
    build_harness: Optional[str] = None,
    review_harness: Optional[str] = None,
    ready_ids: Sequence[str] = (),
) -> Dict[str, Any]:
    """持久化工作区智能路由策略。"""
    current = load_routing_policy(workspace_root, ready_ids=ready_ids)
    payload = {
        "enabled": current["enabled"] if enabled is None else bool(enabled),
        "chatHarness": current["chatHarness"] if chat_harness is None else (chat_harness.strip() or "vortocode"),
        "buildHarness": current["buildHarness"] if build_harness is None else build_harness.strip(),
        "reviewHarness": current["reviewHarness"] if review_harness is None else review_harness.strip(),
        "updatedAt": _now_iso(),
    }
    _atomic_write_json(state_dir(workspace_root) / _ROUTING_FILENAME, payload)
    return load_routing_policy(workspace_root, ready_ids=ready_ids)


BUILDER_HARNESSES = _BUILDER_PREFERENCE


def suggest_builder(ready_ids: Sequence[str], exclude: Sequence[str] = ()) -> str:
    """额度用完或不可用时推荐的替补编码引擎：按默认偏好取第一个已就绪、未排除的。"""
    ready_set, skip = set(ready_ids), set(exclude)
    return next((h for h in _BUILDER_PREFERENCE if h in ready_set and h not in skip), "")


def resolve_pipeline_harnesses(
    workspace_root: str,
    ready_ids: Sequence[str],
    builder_id: str = "",
    reviewer_id: str = "",
) -> tuple[str, str]:
    """当调用方省略编码或审查引擎时，按工作区智能路由策略自动补齐。"""
    policy = load_routing_policy(workspace_root, ready_ids=ready_ids)
    ready_set = set(ready_ids)
    b = builder_id.strip()
    if not b:
        cand = policy["buildHarness"] if policy["enabled"] else policy["recommended"]["buildHarness"]
        b = cand if cand in ready_set else policy["recommended"]["buildHarness"]
    r = reviewer_id.strip()
    if not r:
        cand = policy["reviewHarness"] if policy["enabled"] else policy["recommended"]["reviewHarness"]
        r = cand if cand in ready_set else policy["recommended"]["reviewHarness"]
        if r == b:
            alt = next((h for h in _REVIEWER_PREFERENCE if h in ready_set and h != b), "")
            if alt:
                r = alt
    return b, r


# ── 双引擎协作流运行历史与实时阶段状态 ─────────────────────────────────────────


def _load_runs(workspace_root: str) -> List[Dict[str, Any]]:
    raw = _read_json(state_dir(workspace_root) / _RUNS_FILENAME)
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _save_runs(workspace_root: str, runs: List[Dict[str, Any]]) -> None:
    keep = ACTIVE_STAGES | RESUMABLE_STAGES
    pinned = [r for r in runs if r.get("stage") in keep]
    rest = [r for r in runs if r.get("stage") not in keep][: max(0, _MAX_RUNS - len(pinned))]
    kept = {id(r) for r in pinned + rest}
    _atomic_write_json(state_dir(workspace_root) / _RUNS_FILENAME, [r for r in runs if id(r) in kept])


def get_pipeline_run(workspace_root: str, run_id: str) -> Optional[Dict[str, Any]]:
    if not workspace_root or not run_id:
        return None
    with _RUNS_LOCK:
        return next((dict(r) for r in _load_runs(workspace_root) if r.get("id") == run_id), None)


def mutate_pipeline_run(workspace_root: str, run_id: str, change: Any) -> Optional[Dict[str, Any]]:
    """在锁内读出一条运行记录交给 ``change`` 原地修改；``change`` 抛错则什么都不写。返回改后的副本。"""
    if not workspace_root or not run_id:
        return None
    with _RUNS_LOCK:
        runs = _load_runs(workspace_root)
        item = next((r for r in runs if r.get("id") == run_id), None)
        if item is None:
            return None
        change(item)
        item["updatedAt"] = _now_iso()
        _save_runs(workspace_root, runs)
        return dict(item)


def pipeline_runs_in(workspace_root: str, stages: Sequence[str]) -> List[Dict[str, Any]]:
    with _RUNS_LOCK:
        return [dict(r) for r in _load_runs(workspace_root) if r.get("stage") in set(stages)]


def create_pipeline_run(
    workspace_root: str,
    *,
    project: str,
    task: str,
    focus: str,
    builder_harness_id: str,
    reviewer_harness_id: str,
    base_branch: str = "",
) -> Dict[str, Any]:
    now = _now_iso()
    record: Dict[str, Any] = {
        "id": f"pipe-{uuid.uuid4().hex[:10]}",
        "project": project,
        "task": task,
        "focus": focus,
        "builderHarnessId": builder_harness_id,
        "reviewerHarnessId": reviewer_harness_id,
        "stage": "preparing",
        "ok": None,
        "branch": "",
        "baseBranch": base_branch,
        "buildSummary": "",
        "diff": "",
        "diffStat": "",
        "filesCount": 0,
        "truncated": False,
        "reviewOk": False,
        "review": "",
        "reviewError": None,
        "error": None,
        "merged": False,
        "commitSha": None,
        "createdAt": now,
        "updatedAt": now,
    }
    with _RUNS_LOCK:
        runs = _load_runs(workspace_root)
        runs.insert(0, record)
        _save_runs(workspace_root, runs)
    return record


def update_pipeline_run(workspace_root: str, run_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    return mutate_pipeline_run(workspace_root, run_id, lambda item: item.update(fields))


def mark_branch_published(workspace_root: str, project: str, branch: str, pr_url: str | None) -> None:
    """交付分支已推送（并开了 PR）：记到对应的运行记录上，合并由代码托管平台完成。"""
    if not workspace_root or not branch:
        return
    with _RUNS_LOCK:
        runs = _load_runs(workspace_root)
        changed = False
        for item in runs:
            if item.get("project") == project and item.get("branch") == branch:
                item["stage"] = "published"
                item["prUrl"] = pr_url
                item["updatedAt"] = _now_iso()
                changed = True
        if changed:
            _save_runs(workspace_root, runs)


def mark_branch_merged(workspace_root: str, project: str, branch: str, commit_sha: str) -> None:
    if not workspace_root or not branch:
        return
    with _RUNS_LOCK:
        runs = _load_runs(workspace_root)
        changed = False
        for item in runs:
            if item.get("project") == project and item.get("branch") == branch:
                item["merged"] = True
                item["stage"] = "merged"
                item["commitSha"] = commit_sha
                item["updatedAt"] = _now_iso()
                changed = True
        if changed:
            _save_runs(workspace_root, runs)


def list_pipeline_runs(workspace_root: str, *, project: str = "", limit: int = 20) -> List[Dict[str, Any]]:
    with _RUNS_LOCK:
        runs = _load_runs(workspace_root)
    if project:
        runs = [r for r in runs if r.get("project") == project]
    return runs[: max(1, min(50, int(limit)))]
