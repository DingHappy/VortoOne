"""成员路由声明式权限策略（src/web/member_auth.py::MemberAPIRouter）单测与契约守门。"""
from __future__ import annotations

import pytest

from src.web import member_auth


def test_compile_route_pattern_validates_param_names():
    pat = member_auth.compile_route_pattern(
        "/api/app/organizations/{org_id}/channels/{channel_id}/mute",
        member_auth.ALLOW_TEAM_CHANNEL.params,
    )
    import re
    compiled = re.compile(pat)
    assert compiled.match("/api/app/organizations/o1/channels/ch_" + "a" * 32 + "/mute")
    assert not compiled.match("/api/app/organizations/o1/channels/pd_" + "a" * 32 + "/mute")
    assert not compiled.match("/api/app/organizations/o1/channels/anything/mute")

    # 拼错路径参数名必须在装配路由时立即报错，不能静默忽略
    with pytest.raises(ValueError, match="不在路由路径"):
        member_auth.compile_route_pattern(
            "/api/app/organizations/{org_id}/channels/{channel_id}/mute",
            (("chanel_id", r"ch_[a-f0-9]{32}"),),
        )


def test_policy_registration_rejects_invalid_combinations(monkeypatch):
    monkeypatch.setattr(member_auth, "_DECLARED_ALLOW", {})
    monkeypatch.setattr(member_auth, "_DECLARED_EMPTY", {})
    monkeypatch.setattr(member_auth, "_DECLARED_DELETING", set())
    monkeypatch.setattr(member_auth, "_EMPTY_CACHE", [])

    router = member_auth.MemberAPIRouter()

    # 未标注 member=... 的路由默认不登记（fail-closed：仅所有者可调）
    @router.get("/api/app/owner-only")
    async def owner_only():
        return {"ok": True}

    assert member_auth._DECLARED_ALLOW == {}
    assert member_auth._DECLARED_EMPTY == {}

    # empty() 只能用于 GET 路由
    with pytest.raises(ValueError, match="只能用于 GET"):
        @router.post("/api/app/bad-empty", member=member_auth.empty({"items": []}))
        async def bad_empty():
            return {}

    # ALLOW_DELETING 只能用于固定静态路径
    with pytest.raises(ValueError, match="固定静态路径"):
        @router.get("/api/app/bad-deleting/{item_id}", member=member_auth.ALLOW_DELETING)
        async def bad_deleting(item_id: str):
            return {"id": item_id}

    # allow_if() 必须至少带一个合法正则参数
    with pytest.raises(ValueError):
        member_auth.allow_if()


def test_declared_deleting_routes_and_constrained_routes_match_contract():
    # 注销等待期内放行的固定路由恰好由路由声明汇总而来
    assert set(member_auth.DELETING_ROUTES) == {
        ("GET", "/api/app/me"),
        ("GET", "/api/app/account/deletion"),
        ("DELETE", "/api/app/account/deletion"),
    }

    # 参数约束在中间件层拦截非法 id，不让成员触及所有者通用路径
    def allowed(method: str, path: str) -> bool:
        return any(m == method and pat.match(path) for m, pat in member_auth.MEMBER_ROUTES)

    org = "/api/app/organizations/org1"
    ch = "ch_" + "0" * 32
    pd = "pd_" + "0" * 32
    blk = "blk_" + "0" * 32
    cat = "cat_" + "0" * 32

    assert allowed("GET", f"{org}/artifacts/{blk}")
    assert allowed("GET", f"{org}/artifacts/owner-artifact-id")   # 成员自己的云盘（ADR-039 第 6 步）；处理函数只给他自己的
    assert allowed("POST", f"{org}/channels/{ch}/read")
    assert allowed("POST", f"{org}/channels/{pd}/read")
    assert not allowed("POST", f"{org}/channels/main-chat-channel/read")
    assert allowed("GET", f"{org}/channels/{pd}/reads")
    assert not allowed("GET", f"{org}/channels/{ch}/reads")
    assert allowed("PATCH", f"{org}/channel-categories/{cat}")
    assert not allowed("PATCH", f"{org}/channel-categories/bad-cat")
    assert allowed("GET", f"{org}/gifs/abc123/media")
    assert not allowed("GET", f"{org}/gifs/abc.123/media")
    assert allowed("GET", f"{org}/voice/clip_1-2/audio")
    assert not allowed("GET", f"{org}/voice/clip.1/audio")

    # 固定空回答按路由声明自动生成且每次返回深拷贝
    first = member_auth.empty_answer("GET", f"{org}/memories")
    assert first == {"memories": []}
    first["memories"].append("mutated")
    assert member_auth.empty_answer("GET", f"{org}/memories") == {"memories": []}
    assert member_auth.empty_answer("POST", f"{org}/memories") is None
