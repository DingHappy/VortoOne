"""agent 返工轮的要求（``team_members.member_prompt``）：每轮都是全新会话，记不得上一轮。

真机 2026-11-04：返工时只给了最初的要求，每轮从头重查、反复超时。原先经任务小组测，小组删除后
（ADR-034 第 3 批）直接用协作任务的记录形状测同一套规则。
"""
from types import SimpleNamespace

from src.agents.team_members import member_prompt


def _task(prompt, acceptance, number, messages):
    return SimpleNamespace(id="task-x", prompt=prompt, collaboration={
        "acceptance": acceptance, "round": number, "dispatch": {"source": "staff"}, "messages": messages})


def test_first_round_adds_nothing_but_the_expected_delivery():
    assert member_prompt(_task("审一下", ["清单"], 1, [])) == "审一下\n\n要交回：清单"


def test_a_rework_round_carries_the_previous_result_and_the_rework_note():
    second = member_prompt(_task("查三家的价格", ["价格表"], 2, [
        {"kind": "submitted", "round": 1, "body": "A 10 元，B 20 元", "truncated": False},
        {"kind": "followup", "round": 2, "body": "缺 C 的价格"}]))
    assert second.startswith("查三家的价格") and "第 2 轮" in second
    assert "【你上一轮交回的】\nA 10 元，B 20 元" in second and "【这次要改的】\n缺 C 的价格" in second
    third = member_prompt(_task("查三家的价格", ["价格表"], 3, [
        {"kind": "submitted", "round": 1, "body": "A 10 元，B 20 元", "truncated": False},
        {"kind": "followup", "round": 2, "body": "缺 C 的价格"},
        {"kind": "failed", "round": 2, "body": "超过单轮时限"},
        {"kind": "followup", "round": 3, "body": "再试一次"}]))
    assert "【上一轮没有交回内容】" in third and "超过单轮时限" in third and "再试一次" in third
    assert "【最近可用的保存稿 · 第 1 轮】\nA 10 元，B 20 元" in third


def test_clipped_and_legacy_drafts_are_not_presented_as_recovered_full_text():
    for saved in ({"kind": "submitted", "round": 1, "body": "稿", "truncated": True},
                  {"kind": "submitted", "round": 1, "body": "稿"}):
        prompt = member_prompt(_task("整理结果", ["正文"], 2, [saved, {"kind": "followup", "round": 2, "body": "核对缺口"}]))
        assert "保存稿完整性待核对" in prompt and "不要编造" in prompt
    complete = member_prompt(_task("整理结果", ["正文"], 2, [
        {"kind": "submitted", "round": 1, "body": "稿", "truncated": False}]))
    assert "保存稿完整性待核对" not in complete


def test_missing_or_future_drafts_do_not_create_context_that_never_existed():
    prompt = member_prompt(_task("查资料", ["正文"], 2, [
        {"kind": "failed", "round": 1, "body": "未取得正文"},
        {"kind": "followup", "round": 2, "body": "明确缺口"},
        {"kind": "submitted", "round": 3, "body": "未来稿件"}]))
    assert "未来稿件" not in prompt and "最近可用的保存稿 ·" not in prompt
    assert "明确缺口" in prompt and "【上一轮没有交回内容】：未取得正文" in prompt
