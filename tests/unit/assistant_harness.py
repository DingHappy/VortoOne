"""测试用的旧 /api/assistant 助理面板薄层（技能、头像、记忆删除、手机对话记录、连接器、插件）。

旧 v0.2 Desktop 的这组接口已随它停发删除（ADR-015 W2，2026-11-30）。底下的连接器授权与撤销、插件、技能等逻辑
仍在用，为了让原有测试继续断这些行为，同样的薄层留在测试里，挂在只给测试用的应用上：先过同一个鉴权中间件，
其余请求转给真实服务。产品里不再有这些接口。
"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, HTTPException, Request

from src.memory import assistant_profile

router = APIRouter()


def _personal_skills():
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope
    from src.workflow.workbench.personal_skills import PersonalSkills
    if current_workspace_scope() != GENERAL:
        raise HTTPException(403, "个人技能仅在私人助理范围管理")
    return PersonalSkills(os.getcwd())


def _skill_error(error):
    from src.workflow.workbench.personal_skills import SkillConflict
    if isinstance(error, FileNotFoundError):
        return HTTPException(404, "个人技能不存在")
    if isinstance(error, SkillConflict):
        return HTTPException(409, "技能正在更新或版本已变化，请刷新并重新审阅")
    if isinstance(error, PermissionError):
        return HTTPException(403, "导入技能需要经过认证的所有者")
    return HTTPException(400, "个人技能无法处理，请检查格式、长度、版本和存储权限")


def _skill_learning():
    from src.workflow.workbench.skill_learning import SkillLearning
    return SkillLearning(_personal_skills())


@router.get("/api/assistant/skill-proposals")
async def skill_proposals_list():
    learning = _skill_learning()
    try:
        return learning.list()
    except Exception as error:
        raise _skill_error(error) from None


@router.get("/api/assistant/skills/{skill_id}/proposal")
async def skill_proposal_preview(skill_id: str):
    learning = _skill_learning()
    try:
        return learning.preview(skill_id)
    except Exception as error:
        raise _skill_error(error) from None


@router.put("/api/assistant/skills/{skill_id}/proposal")
async def skill_proposal_save(skill_id: str, body: dict):
    learning = _skill_learning()
    try:
        return learning.propose(skill_id, body)
    except Exception as error:
        raise _skill_error(error) from None


@router.post("/api/assistant/skills/{skill_id}/proposal")
async def skill_proposal_decide(skill_id: str, body: dict):
    learning = _skill_learning()
    try:
        return learning.decide(skill_id, body)
    except Exception as error:
        raise _skill_error(error) from None


@router.get("/api/assistant/skills")
async def personal_skills_list():
    skills = _personal_skills()
    try:
        return skills.list()
    except Exception as error:
        raise _skill_error(error) from None


@router.get("/api/assistant/skills/{skill_id}")
async def personal_skill_preview(skill_id: str, request: Request = None):
    from src.web.app_staff import owner_proof

    skills = _personal_skills()
    try:
        item = skills.get(skill_id, preview=True)
        if item["source"] == "upload" and (request is None or not owner_proof(request)):
            raise PermissionError
        return item
    except Exception as error:
        raise _skill_error(error) from None


@router.put("/api/assistant/skills/{skill_id}")
async def personal_skill_save(skill_id: str, body: dict):
    skills = _personal_skills()
    try:
        return skills.save(skill_id, body)
    except Exception as error:
        raise _skill_error(error) from None


@router.put("/api/assistant/skills/{skill_id}/enabled")
async def personal_skill_enabled(skill_id: str, body: dict, request: Request = None):
    from src.web.app_staff import owner_proof

    skills = _personal_skills()
    try:
        if set(body) != {"enabled", "revision"}:
            raise ValueError("需要明确的状态和版本")
        return skills.set_enabled(skill_id, enabled=body["enabled"], revision=body["revision"],
                                  owner_verified=request is not None and owner_proof(request))
    except Exception as error:
        raise _skill_error(error) from None


@router.get("/api/assistant/avatar")
async def get_avatar():
    """助理头像（base64）；没设过返回 avatar=null，界面用名字首字。"""
    return {"avatar": assistant_profile.load_avatar(os.getcwd())}


@router.put("/api/assistant/avatar")
async def put_avatar(body: dict):
    """换头像：{"data": <base64>}。按文件头认 PNG/JPEG/WebP，最大 512KB。"""
    import base64
    import binascii
    raw = (body or {}).get("data")
    if not isinstance(raw, str) or len(raw) > assistant_profile.MAX_AVATAR_BYTES * 4 // 3 + 8:
        raise HTTPException(status_code=400, detail="需要 base64 图片数据（最大 512KB）")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(status_code=400, detail="图片数据不是有效的 base64") from error
    try:
        return {"avatar": assistant_profile.save_avatar(os.getcwd(), data)}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.delete("/api/assistant/avatar")
async def remove_avatar():
    return {"removed": assistant_profile.delete_avatar(os.getcwd())}


@router.delete("/api/assistant/memories/{memory_id}")
async def remove_memory(memory_id: str):
    if not assistant_profile.delete_memory(os.getcwd(), memory_id):
        raise HTTPException(status_code=404, detail="没有这条记忆")
    return {"ok": True}


_IM_PREFIXES = ("telegram-", "dingtalk-")


@router.get("/api/assistant/phone-chats")
async def phone_chats(limit: int = 200):
    """手机上（Telegram / 钉钉）和助理的聊天记录，**只读**：Desktop 只看不接管，
    回复留在手机上——两个进程同时写一段对话会互相覆盖历史。"""
    from src.gateway.session_store import list_sessions, load_session

    root, chats = os.getcwd(), []
    for summary in list_sessions(root):
        sid = str(summary.get("sid") or "")
        if not sid.startswith(_IM_PREFIXES):
            continue
        data = load_session(root, f"sid-{sid}") or {}
        transcript = [{key: item.get(key) for key in ("role", "text", "rid", "at")}
                      for item in data.get("transcript") or [] if isinstance(item, dict)]
        chats.append({"sid": sid, "title": summary.get("title") or sid, "updated": summary.get("updated"),
                      "transcript": transcript[-max(1, min(int(limit), 400)):]})
    return {"chats": chats}


@router.get("/api/assistant/transcript/{sid}")
async def transcript(sid: str, limit: int = 400):
    """一段会话的聊天记录，**只读**。常驻电脑连不上时在本机助理里聊的内容只存在本机引擎里；
    连回常驻电脑后 Desktop 用它读出来给用户看，由用户决定要不要带过去，不做任何合并。"""
    from src.gateway.session_store import load_session, title_from_transcript

    if sid.startswith(_IM_PREFIXES):
        raise HTTPException(status_code=404, detail="手机上的聊天请在手机聊天里看")
    data = load_session(os.getcwd(), f"sid-{sid}")
    if not data:
        raise HTTPException(status_code=404, detail="没有这段会话")
    items = [{key: item.get(key) for key in ("role", "text", "rid", "at")}
             for item in data.get("transcript") or [] if isinstance(item, dict)]
    return {"sid": sid, "title": data.get("title") or title_from_transcript(items),
            "transcript": items[-max(1, min(int(limit), 400)):]}


@router.get("/api/assistant/connectors")
async def connectors_status():
    """本机凭据可用性与设备授权状态；不代表 MCP 已连接，不含令牌。"""
    from src.workflow.workbench import connectors
    return {"connectors": connectors.status(os.getcwd())}


@router.get("/api/assistant/plugins")
async def plugins_status():
    """助理插件（日历、Notion…）的本机凭据状态；不含凭据。"""
    from src.plugins import plugin_status
    return {"plugins": await asyncio.to_thread(plugin_status)}


@router.post("/api/assistant/plugins/{name}/check")
async def plugin_check(name: str):
    """真去读一次，告诉你插件能不能用。"""
    from src.plugins import check_plugin
    try:
        return await asyncio.wait_for(check_plugin(name), 45)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except asyncio.TimeoutError:
        return {"ok": False, "status": "available", "detail": "检查超时，对方太慢或网络不通"}


@router.put("/api/assistant/plugins/{name}")
async def plugin_save(name: str, body: dict):
    """从 Desktop 填插件凭据：写进本机凭据文件后真去读一次。返回里不带凭据。"""
    from src.plugins import check_plugin, save_credential
    credential = body.get("credential") if isinstance(body, dict) else None
    if not isinstance(credential, str):
        raise HTTPException(status_code=400, detail="缺少凭据")
    try:
        await asyncio.to_thread(save_credential, name, credential)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    try:
        check = await asyncio.wait_for(check_plugin(name), 45)
    except asyncio.TimeoutError:
        check = {"ok": False, "status": "available", "detail": "已保存；检查超时，对方太慢或网络不通"}
    return {"saved": True, "check": check}


@router.delete("/api/assistant/plugins/{name}")
async def plugin_remove(name: str):
    from src.plugins import remove_credential
    try:
        return {"removed": await asyncio.to_thread(remove_credential, name)}
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/api/assistant/connectors/{name}/authorize")
async def connector_authorize(name: str):
    """发起设备授权：返回验证码与 github.com/login/device 链接，常驻电脑在后台等你点授权。"""
    from src.workflow.workbench import connectors
    try:
        return await connectors.start_authorization(os.getcwd(), name)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except connectors.AuthorizationSuperseded:
        raise HTTPException(status_code=409, detail="授权已取消或被替换，请核对当前状态。") from None
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="发起授权失败，请检查服务配置后重试。") from None


@router.delete("/api/assistant/connectors/{name}")
async def connector_disconnect(name: str):
    from src.workflow.workbench import connectors
    from src.agents.mcp_session import detach_connector, finish_connector_detach
    from src.web.routers.realtime import _SESSIONS
    detached = []
    def disabled(revocation):
        seen = set()
        for record in list(_SESSIONS.values()):
            agent = record.get('agent') if isinstance(record, dict) else None
            if agent is None or id(agent) in seen:
                continue
            seen.add(id(agent))
            revision = detach_connector(agent, revocation)
            if revision is not None:
                detached.append((agent, revision))
    def cleaned(status):
        for agent, revision in detached:
            finish_connector_detach(agent, revision, status)
    try:
        result = await connectors.disconnect_with_connections(os.getcwd(), name, on_revoke=disabled, on_cleanup=cleaned)
        return {**result, "sessions_updated": len(detached)}
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


def _app():
    from fastapi import FastAPI
    from src.web.auth import auth_middleware
    from src.web.server import app as real
    harness = FastAPI()
    harness.middleware("http")(auth_middleware)
    harness.include_router(router)
    harness.mount("/", real)
    return harness


app = _app()
