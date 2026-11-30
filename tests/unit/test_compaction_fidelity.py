"""对话压缩的保真：纪要长度随预算伸缩、长消息保留结尾、老段分块滚动压缩；压缩时把值得长期记住的事提成待确认记忆。"""
import pytest

from src.agents.main_agent import MainAgent
from src.agents.taint import EXTERNAL_MARK
from src.memory import assistant_profile as profile


class ChunkLLM:
    """压缩器请求依次返回 replies 里的内容（不够就重复最后一条）；可指定第几次失败。普通回合回「好的」。"""

    def __init__(self, replies, fail_at=None):
        self.replies, self.fail_at = list(replies), fail_at
        self.systems: list[str] = []
        self.prompts: list[str] = []

    async def chat(self, messages, **kwargs):
        system = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
        if "对话压缩器" not in system:
            return {"content": "好的。"}
        self.systems.append(system)
        self.prompts.append(messages[1]["content"])
        if self.fail_at is not None and len(self.prompts) == self.fail_at:
            raise RuntimeError("summary failed")
        return {"content": self.replies[min(len(self.prompts), len(self.replies)) - 1]}


def _agent(llm, budget, **kwargs):
    agent = MainAgent([], llm=llm, **kwargs)
    agent._context_limit = lambda mode=None: budget
    return agent


def test_summary_limit_scales_with_budget_between_floor_and_ceiling():
    assert _agent(ChunkLLM(["x"]), 8_000)._summary_limit() == 2_000          # 小预算：不低于原来的 2000 字
    assert _agent(ChunkLLM(["x"]), 200_000)._summary_limit() == 6_000        # 20 万 token 预算：3%
    assert _agent(ChunkLLM(["x"]), 2_000_000)._summary_limit() == 12_000     # 封顶


async def test_long_digest_is_kept_up_to_the_scaled_limit():
    long_digest = "纪" * 5_000
    small = _agent(ChunkLLM([long_digest]), 8_000)
    large = _agent(ChunkLLM([long_digest]), 200_000)
    assert len(await small._summarize([{"role": "user", "content": "总结"}])) == 2_000
    assert len(await large._summarize([{"role": "user", "content": "总结"}])) == 5_000


async def test_long_message_keeps_its_ending_for_the_summarizer():
    llm = ChunkLLM(["纪要"])
    agent = _agent(llm, 8_000)
    text = "HEAD_MARK " + "过程" * 6_000 + " TAIL_FAILURE"
    await agent._summarize([{"role": "tool", "content": text}])
    assert "HEAD_MARK" in llm.prompts[0] and "TAIL_FAILURE" in llm.prompts[0]
    assert "中间省略" in llm.prompts[0]


async def test_long_history_is_summarized_in_rolling_chunks():
    llm = ChunkLLM(["第一块纪要", "第二块纪要", "最终纪要"])
    agent = _agent(llm, 200_000)
    msgs = [{"role": "user", "content": f"M{i}_" + "字" * 3_500} for i in range(20)]
    digest = await agent._summarize(msgs)
    assert len(llm.prompts) >= 2
    assert "【已有纪要】\n第一块纪要" in llm.prompts[1]               # 下一块带着上一块的纪要
    assert digest == llm.replies[min(len(llm.prompts), 3) - 1]
    assert "M0_" in llm.prompts[0] and "M19_" in llm.prompts[-1]    # 从头到尾每条都进了压缩器
    assert all(len(prompt) < 30_000 for prompt in llm.prompts)


async def test_a_failed_chunk_abandons_the_whole_compaction():
    llm = ChunkLLM(["第一块纪要"], fail_at=2)
    agent = _agent(llm, 200_000)
    agent._summary = "旧纪要"
    msgs = [{"role": "user", "content": "字" * 3_500} for _ in range(20)]
    assert await agent._summarize(msgs) == ""
    assert agent._summary == "旧纪要"


def _fill(agent, n=8, external=False):
    agent.history = [{"role": "user", "content": "原始任务：整理旅行计划"}]
    for i in range(n):
        agent.history.append({"role": "assistant", "content": f"决策{i}"})
        message = {"role": "user", "content": f"u{i}"}
        if external and i == 0:
            message[EXTERNAL_MARK] = "web"
        agent.history.append(message)


REPLY_WITH_NOTES = ("纪要：在排行程，已定好去杭州。\n【值得长期记住】\n- 汇报先给结论再说细节\n"
                    "- 出差不坐红眼航班\n- 部署 password=super-secret-value")


async def test_compaction_hands_notes_to_the_host_after_it_lands():
    received = []
    llm = ChunkLLM([REPLY_WITH_NOTES])
    agent = MainAgent([], llm=llm, max_context_tokens=60,
                      on_compaction_notes=lambda items, tainted: received.append((items, tainted)))
    _fill(agent)
    await agent.run_turn("继续", mode="plan", say=lambda m: None, emit=lambda m: None)
    assert "【值得长期记住】" in llm.systems[0]
    assert "值得长期记住" not in agent._summary and "红眼航班" not in agent._summary   # 候选不混进纪要
    [(items, tainted)] = received
    assert items[:2] == ["汇报先给结论再说细节", "出差不坐红眼航班"]
    assert all("super-secret-value" not in item for item in items)                 # 疑似凭据照样抹掉
    assert tainted is False


async def test_notes_from_external_history_are_marked_tainted():
    received = []
    agent = MainAgent([], llm=ChunkLLM([REPLY_WITH_NOTES]), max_context_tokens=60,
                      on_compaction_notes=lambda items, tainted: received.append(tainted))
    _fill(agent, external=True)
    await agent.run_turn("继续", mode="plan", say=lambda m: None, emit=lambda m: None)
    assert received == [True]


async def test_no_notes_are_asked_for_or_handed_over_without_a_host_sink():
    llm = ChunkLLM(["纪要：在排行程。"])
    agent = MainAgent([], llm=llm, max_context_tokens=60)
    _fill(agent)
    await agent.run_turn("继续", mode="plan", say=lambda m: None, emit=lambda m: None)
    assert llm.systems and "值得长期记住" not in llm.systems[0]


async def test_failed_compaction_hands_over_nothing():
    received = []
    agent = MainAgent([], llm=ChunkLLM([REPLY_WITH_NOTES], fail_at=1), max_context_tokens=60,
                      on_compaction_notes=lambda items, tainted: received.append(items))
    _fill(agent)
    before = list(agent.history)
    await agent.run_turn("继续", mode="plan", say=lambda m: None, emit=lambda m: None)
    assert received == []
    assert agent.history[: len(before)] == before


async def test_a_broken_host_sink_does_not_break_compaction():
    def sink(items, tainted):
        raise OSError("disk full")

    agent = MainAgent([], llm=ChunkLLM([REPLY_WITH_NOTES]), max_context_tokens=60, on_compaction_notes=sink)
    _fill(agent)
    await agent.run_turn("继续", mode="plan", say=lambda m: None, emit=lambda m: None)
    assert agent._summary.startswith("纪要：在排行程")


@pytest.mark.parametrize("kind, tainted", [("web", False), ("im", True)])
def test_session_sink_only_creates_pending_proposals(tmp_path, kind, tainted):
    from src.gateway.agent_session import _compaction_notes_sink

    (tmp_path / ".vortoone").mkdir()
    _compaction_notes_sink(str(tmp_path), kind)(["汇报先给结论再说细节"], False)
    [pending] = profile.list_memory_proposals(str(tmp_path))
    assert pending["content"] == "汇报先给结论再说细节"
    assert profile.list_memories(str(tmp_path)) == []                     # 没批准就不生效
    assert bool(pending.get("tainted")) is tainted
