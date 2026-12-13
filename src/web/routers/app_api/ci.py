"""GitHub workflow_run 签名入口。只接收可信本机转发，鉴权仍走工作区所有者证明。"""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.workflow.members import mission_ci

from ._common import _error, _local_personal_codex_owner, _pkg

PositiveId = Annotated[int, Field(gt=0, le=2**63 - 1)]
RepoName = Annotated[str, Field(max_length=140, pattern=r"^[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+$")]
Sha = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]


class CIWatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repository: RepoName
    headSha: Sha
    workflowId: PositiveId
    runId: PositiveId
    runAttempt: PositiveId
    recipientId: str = Field(min_length=1, max_length=128)


class _Repository(BaseModel):
    full_name: RepoName


class _Run(BaseModel):
    id: PositiveId
    workflow_id: PositiveId
    run_attempt: PositiveId
    run_number: PositiveId
    head_sha: Sha
    head_repository: _Repository
    status: str
    conclusion: str | None


class _Event(BaseModel):
    action: Literal["requested", "in_progress", "completed"]
    repository: _Repository
    workflow_run: _Run


def secret():
    value = os.environ.get("VORTOONE_GITHUB_CI_SECRET", "").strip()
    return value.encode() if len(value) >= 32 else None


def local_owner(org_id, request):
    # Reuse the existing direct-loopback and authenticated workspace owner checks.
    return _local_personal_codex_owner(_pkg()._root(org_id), request)


async def deliver(org_id, mission_id, request, mission_request):
    """不要把 owner 凭证放在 GitHub。转发器只传入原始字节，原始头由此处独立核验。"""
    if not local_owner(org_id, request):
        return _error(403, "forbidden", "需要本工作区所有者的证明")
    key = secret()
    if not key:
        return _error(409, "ci.disabled", "尚未配置 GitHub CI 签名密钥")
    if request.headers.get("x-github-event") != "workflow_run":
        return _error(400, "ci.invalid_event", "只接受 GitHub workflow_run")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 1024 * 1024:
            return _error(413, "ci.too_large", "构建事件过大")
        data.extend(chunk)
    signature = b"sha256=" + hmac.new(key, data, "sha256").hexdigest().encode()
    if not hmac.compare_digest(request.headers.get("x-hub-signature-256", "").encode(), signature):
        return _error(403, "ci.invalid_signature", "构建事件签名不匹配")
    try:
        event = _Event.model_validate_json(data, strict=True)
    except ValidationError:
        return _error(400, "ci.invalid_event", "构建事件格式不正确")
    run = event.workflow_run
    repo = event.repository.full_name
    if (event.action != "completed" or run.status != "completed" or run.conclusion not in mission_ci.CONCLUSIONS
            or repo.lower() != run.head_repository.full_name.lower()):
        return {"status": "ignored"}

    def record(drafts, actor):
        return mission_ci.receive(drafts, actor, mission_id, repository=repo, head_sha=run.head_sha,
                                  workflow_id=run.workflow_id, run_id=run.id, attempt=run.run_attempt,
                                  run_number=run.run_number, conclusion=run.conclusion,
                                  digest=hashlib.sha256(data).hexdigest())

    return await mission_request(org_id, request, record)
