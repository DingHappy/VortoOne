"""「我的助理什么时候先问我」（ADR-032 A6）：每个人给自己的助理选档位，只到内核的上限，互不影响。"""
from src.agents import principal as P
from src.gateway.trust_setting import get_trust_level
from src.web import app_member_assistant as assistant
from src.workflow.members.personal_space import space_root
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture


def _url(home):
    return f"{home['base']}/me/assistant-trust"


def test_owner_and_member_each_set_their_own(home):
    owner, ana = home["owner"], _join(home)
    assert owner.get(_url(home)).json() == {"level": "ask", "effective": "ask", "ceiling": "reads",
                                            "levels": ["ask", "reads"]}
    assert ana.get(_url(home)).json()["levels"] == ["ask", "reads"]
    assert ana.put(_url(home), json={"level": "reads"}).json()["level"] == "reads"
    assert get_trust_level(space_root(home["root"], ana.member_id)) == "reads"
    assert get_trust_level(home["root"]) == "ask"                       # 成员改的不影响所有者
    assert owner.put(_url(home), json={"level": "reads"}).json()["effective"] == "reads"
    assert get_trust_level(home["root"]) == "reads"


def test_levels_above_the_ceiling_or_unknown_are_refused(home):
    ana = _join(home)
    for bad in ("full", "root", None):
        assert ana.put(_url(home), json={"level": bad}).status_code == 400
    assert ana.put(_url(home), json={"level": "reads", "extra": 1}).status_code == 400
    assert get_trust_level(space_root(home["root"], ana.member_id)) == "ask"


async def test_the_members_own_level_reaches_their_assistants_gate(home):
    ana = _join(home)
    assert ana.put(_url(home), json={"level": "reads"}).status_code == 200
    assistant.reset()
    asked = []

    async def ask(message, kind=None):
        asked.append(kind)
        return False
    agent = assistant._session(home["root"], ana.member_id)["agent"]
    token = P.set_principal(agent.principal, space=agent.space)
    try:
        # 「读与自己的事」：改自己的目标进度这类 own_data 不再问；写文件类照样问
        assert await agent._confirm_gate("更新我的目标进度", "own_data") is True
    finally:
        P.reset_principal(token)
        assistant.reset()


def test_the_audit_records_who_changed_what(home):
    from src.gateway.audit import audit_snapshot
    ana = _join(home)
    ana.put(_url(home), json={"level": "reads"})
    event = next(e for e in audit_snapshot(home["root"])["entries"] if e.get("event") == "assistant_trust_changed")
    assert event["data"]["person"] == ana.member_id and event["data"]["level"] == "reads"
