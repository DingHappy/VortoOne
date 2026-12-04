"""交付工具面必须名副其实：`deliver` 角色真有发送工具，且不能改仓库。

真机 2026-09-10：一个声称「已发布」的角色手上其实没有任何对外工具，回执只能是编的。
流水线工序的逐道核对已随非代码流水线退役（2026-12-04）；这里只钉住工具面本身。
"""
import pytest


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".vortoone" / "agents").mkdir(parents=True)
    return tmp_path


def _role(repo, name, tools):
    (repo / ".vortoone" / "agents" / f"{name}.md").write_text(
        f"---\nname: {name}\ndescription: d\ntools: {tools}\n---\n你是 {name}。\n",
        encoding="utf-8")


@pytest.mark.asyncio
async def test_the_deliver_face_actually_carries_sending_tools(repo):
    """`deliver` 得名副其实——否则判据放行了，工具面却还是空的。"""
    from src.agents.main_agent import build_subagent
    from src.agents.subagents import registry_for

    _role(repo, "publisher", "deliver")
    sub = build_subagent(str(repo), registry_for(str(repo)).get("publisher"))
    names = set(sub.tools)                    # MainAgent.tools 是 name -> tool 的字典
    assert {"send_file", "send_image", "send_document"} <= names
    assert "write_file" not in names          # 交付者不该能改仓库里任何一个文件


@pytest.mark.asyncio
async def test_a_read_role_has_no_sending_tools(repo):
    from src.agents.main_agent import build_subagent
    from src.agents.subagents import registry_for

    _role(repo, "analyst", "read")
    sub = build_subagent(str(repo), registry_for(str(repo)).get("analyst"))
    assert not {"send_file", "send_image", "send_document"} & set(sub.tools)
