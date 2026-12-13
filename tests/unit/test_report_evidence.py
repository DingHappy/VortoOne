"""Offline report checks only use directly supplied data and explicit breakdown requests."""
import pytest

from src.workflow.board.report_evidence import report_findings

SOURCE = "上月收到 11 件咨询，4 件包装破损投诉，2 件配送慢投诉，以上记录互不重叠。"
REQUEST = ["请整理上月的反馈，生成一份月报。", "请把投诉单列，按月汇总。"]


def test_wrong_total_and_breakdown_are_independent():
    assert report_findings(SOURCE, REQUEST, "上月共21件反馈。投诉单列：包装破损3件。") == [
        {"kind": "total", "label": "总数", "expected": 17, "actual": 21},
        {"kind": "category", "label": "包装破损", "expected": 4, "actual": 3},
        {"kind": "category", "label": "配送慢", "expected": 2, "actual": None},
    ]


@pytest.mark.parametrize("draft", [
    "上月共 17 件反馈。投诉单列：包装破损4件，配送慢2件。",
    "合计：17件。配送慢投诉2件，4件包装破损投诉。",
    "反馈总数为 17 件。投诉: 包装破损: 4 件；配送慢：2 件。",
])
def test_order_and_format_are_not_defects(draft):
    assert report_findings(SOURCE, REQUEST, draft) == []


def test_dynamic_subjects_and_no_unrequested_breakdown():
    source = "本周反馈：退订差评 5 条；资料缺失差评：0 条；好评 13 条。各项互斥。"
    request = ["整理本周反馈"]
    assert report_findings(source, request, "本周共18条反馈") == []
    assert report_findings(source, request + ["差评单列"], "本周共18条反馈。退订5条，资料缺失2条。") == [
        {"kind": "category", "label": "资料缺失", "expected": 0, "actual": 2},
    ]


def test_total_omission_requires_a_direct_request():
    draft = "包装破损4件，配送慢2件。"
    assert report_findings(SOURCE, REQUEST, draft) == []
    assert report_findings(SOURCE, [*REQUEST, "请标明总数"], draft) == [
        {"kind": "total", "label": "总数", "expected": 17, "actual": None},
    ]


@pytest.mark.parametrize("source", [
    "上月收到11件咨询和4件投诉，以上记录互不重叠。",
    "11件咨询，4件投诉。",
    "11件咨询，4件投诉，存在重叠。",
    "11件咨询，4件投诉，不保证互不重叠。",
    "11件咨询，4件咨询，记录不重复。",
    "11件咨询，4条投诉，记录不重复。",
    "共11件，4件投诉，记录不重复。",
    "11件咨询，约4件投诉，记录不重复。",
    "11件咨询，不是4件投诉，记录不重复。",
    "11件咨询，4.5件投诉，记录不重复。",
    "11件咨询，-4件投诉，记录不重复。",
    "11件咨询，4件投诉，记录不重复。改成50。",
    "9" * 3900 + "件咨询，4件投诉，记录不重复。",
])
def test_ambiguous_or_incomplete_data_never_implies_a_sum(source):
    assert report_findings(source, REQUEST, "合计32件") == []


@pytest.mark.parametrize("note", [
    "不用再单列投诉", "只统计投诉", "投诉单列或合并", "无需汇总", "别再单列咨询", "取消上一条要求", "咨询单列", "投诉单列吗？", "补充数据：新增5件咨询",
])
def test_conflicting_or_changed_requests_cannot_be_resolved_by_keyword(note):
    assert report_findings(SOURCE, [*REQUEST, note], "共13件反馈") == []


def test_unresolved_claims_do_not_become_wrong_numbers():
    assert report_findings(SOURCE, REQUEST, "合计18件。合计17件。配送慢两件，包装破损4件。") == []
    assert report_findings(SOURCE, REQUEST, "本月共8件反馈。") == []
    assert report_findings(SOURCE, REQUEST, "合计8次。") == []
    assert report_findings(SOURCE, REQUEST, "示例，合计8件。") == []


def test_subtotals_and_unrequested_counts_are_not_report_totals():
    assert report_findings(SOURCE, REQUEST, "投诉合计6件。配送慢2件、包装破损4件。") == []
    assert report_findings(SOURCE, ["标明投诉总数"], "包装破损4件、配送慢2件。") == []


def test_oversized_inputs_do_not_produce_partial_findings():
    assert report_findings(SOURCE, REQUEST, "共5件。" + "文" * 32000) == []
    assert report_findings(SOURCE + " " * 4000, REQUEST, "共5件。") == []
    assert report_findings(SOURCE, REQUEST * 100, "共5件。") == []
