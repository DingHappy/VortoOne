"""新版 Desktop 上等你确认的两类东西：手机钥匙申请、记忆候选（ADR-015 W2 迁移，2026-11-30 主人定）。

旧 v0.2 Desktop 停发后，这两件事在 0.3.x 里没有地方做：新手机登录后签名钥匙没人批，就不能写入和批准；
助理每回合、对话压缩时提的记忆候选也没人看。这里给新界面提供同样的读写，判定规则不变。

- 手机钥匙：只有所有者。批准的是「这对钥匙」，以后这台手机重新登录不用再批；移除后这台手机下一次写入就签不过。
  每次批准、拒绝、移除都记审计。
- 记忆候选：每个人看自己那一份。所有者看主助理的（家里的长期记忆），成员看自己私人助理的（他的个人空间）。
  批准时可以顺带替换旧记忆，但只能从服务端此刻算出的相关记忆里选（``review_memory_proposal`` 负责）。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List

_CODE = re.compile(r"[0-9A-F]{4}-[0-9A-F]{4}")
MAX_REPLACE = 5


class ReviewError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def _devices(root: str):
    from src.gateway.mobile_devices import MobileDevices
    return MobileDevices(root)


def _store_call(fn, *args):
    from src.gateway.mobile_devices import MobileStoreError
    try:
        return fn(*args)
    except (MobileStoreError, OSError):
        raise ReviewError(503, "unavailable", "设备记录暂不可用，请稍后重试") from None
    except ValueError as error:
        raise ReviewError(409, "conflict", str(error)) from None
    except KeyError:
        raise ReviewError(404, "not_found", "没有这份申请，可能已处理或手机已退出") from None


def phone_keys(root: str) -> Dict[str, Any]:
    raw = _store_call(_devices(root).key_requests)
    return {"pending": [{"deviceId": item["device_id"], "name": item["name"], "requestedAt": item["requested_at"],
                         "code": item["code"]} for item in raw["pending"]],
            "trusted": [{"code": item["code"], "name": item["name"], "approvedAt": item["approved_at"]}
                        for item in raw["trusted"]]}


def _audit(root: str, event: str, data: Dict[str, Any]) -> None:
    from src.gateway.audit import record_event_audit
    record_event_audit(os.fspath(root), session="runtime", mode="settings", event=event, data=data)


def decide_phone_key(root: str, device_id: str, approve: bool) -> Dict[str, Any]:
    if type(approve) is not bool:
        raise ReviewError(400, "invalid", "approve 只能是 true 或 false")
    result = _store_call(_devices(root).decide_keys, device_id, approve)
    _audit(root, "phone_key_decided", {"approved": approve, "code": result["code"]})
    return phone_keys(root)


def remove_trusted_phone(root: str, code: str) -> Dict[str, Any]:
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        raise ReviewError(404, "not_found", "没有这台手机")
    _store_call(_devices(root).untrust_keys, code)
    _audit(root, "phone_key_removed", {"code": code})
    return phone_keys(root)


def _memory_root(root: str, who) -> str:
    """这个人自己那一份记忆所在的根目录：所有者是家，成员是他的个人空间。"""
    if who.is_owner:
        return root
    from src.workflow.members.personal_space import space_root
    return os.fspath(space_root(root, who.id))


def memory_candidates(root: str, who) -> Dict[str, Any]:
    from src.memory.assistant_profile import list_memory_proposals
    rows = list_memory_proposals(_memory_root(root, who))
    return {"candidates": [{"id": row["id"], "text": row["content"], "createdAt": row["created_at"],
                            "fromOutside": row["tainted"],
                            "related": [{"id": item["id"], "text": item["content"]} for item in row["related"]]}
                           for row in rows]}


def decide_memory_candidate(root: str, who, candidate_id: str, approve: Any, replace: Any) -> Dict[str, Any]:
    from src.memory.assistant_profile import review_memory_proposal
    if type(approve) is not bool:
        raise ReviewError(400, "invalid", "approve 只能是 true 或 false")
    if replace is None:
        replace = []
    if not isinstance(replace, list) or len(replace) > MAX_REPLACE or not all(isinstance(i, str) for i in replace):
        raise ReviewError(400, "invalid", f"replace 必须是最多 {MAX_REPLACE} 个记忆 id 的列表")
    if not approve and replace:
        raise ReviewError(400, "invalid", "不记的候选不能替换旧记忆")
    place = _memory_root(root, who)
    result = review_memory_proposal(place, str(candidate_id), approve, replace=list(replace))
    if not result.get("ok"):
        raise ReviewError(409, "conflict", str(result.get("error") or "无法处理这条候选"))
    out: Dict[str, Any] = memory_candidates(root, who)
    out["replaced"] = list(result.get("replaced") or [])
    return out


__all__: List[str] = ["ReviewError", "decide_memory_candidate", "decide_phone_key", "memory_candidates",
                      "phone_keys", "remove_trusted_phone"]
