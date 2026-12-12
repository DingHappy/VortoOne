"""Direct report assignments and amendments are disjoint, explicit intents."""
import pytest

from src.workflow.members.report_request import report_addition, requested_report


@pytest.mark.parametrize("body", [
    "@helper 请整理上周的客户反馈，交付一份周报，给团队讨论。",
    "@mia 整理一份周报，给团队讨论。",
    "@mia 整理上周客户反馈，生成周报",
    "@mia 帮我整理一下上周的客户反馈周报",
    "@mia 整理上周客户反馈并生成一份周报。",
    "@mia：请根据本条可见数据，整理一份周报，注明来源。\n好评 8 条，差评 2 条。",
    "@mia 请将下列反馈整理成周报：物流慢 3 条。差评单列，按周统计。",
    "@mia 生成一份客户反馈报告，按周统计。",
    "@mia 请起草一份产品需求文档。",
    "@mia Please draft a weekly customer feedback report for the team.",
    "  @mia, prepare a document based on these figures.",
    "@mia Por favor, prepare um relatório semanal de avaliações.",
])
def test_new_report(body):
    assert requested_report(body)
    assert not report_addition(body)


@pytest.mark.parametrize("body", [
    "@mia 差评单列，按周统计。",
    "@mia 请将差评单列",
    "@mia 再补充按周统计",
    "@mia 补充材料：上周物流投诉 12 条。",
    "@mia 补充数据：\n第 1 周 10 条\n第 2 周 5 条",
    "@mia 差评单独列出来",
    "@mia 请补充统计口径。",
    "@mia Please also include the sources.",
    "@mia Inclua as fontes.",
])
def test_report_revision_only(body):
    assert report_addition(body)
    assert not requested_report(body)


@pytest.mark.parametrize("body", [
    "", "整理一份周报。", "转给 @mia 整理一份周报。",
    "@mia @alex 整理一份周报。", "@mia 整理一份周报，@mia 补充材料：好评 5 条。",
    "@mia.example 整理一份周报。", "@mia 整理一份周报，＠alex 复核。",
    "> @mia 整理一份周报。", "@mia\n> 请写一份周报。",
    "@mia 「整理周报」", "@mia 转述：请整理周报。", "@mia `整理周报`",
    "@mia 整理一份周报。\n> 以上是引用", "@mia 整理一份周报，举例说明。",
    "@mia 周报", "@mia 上周大家主要在抱怨什么？", "@mia 这份报告到哪了",
    "@mia 请解释周报的统计口径。", "@mia 请看看上周的周报。", "@mia 整理周报的思路。",
    "@mia 能否生成一份报告", "@mia 整理一份周报，需要多久？", "@mia 整理周报，如何操作",
    "@mia 不用整理周报", "@mia 整理一份周报，先别执行。",
    "@mia 写个文档。先不要创建任务。", "@mia 整理周报，等我确认后再做。",
    "@mia 整理周报。如果方便的话。", "@mia 帮我整理一份周报，只讨论。",
    "@mia 写一个生成周报的脚本。", "@mia 写一个 Python 程序，生成报告。",
    "@mia 整理周报，发给客户。", "@mia 整理周报。请发布到官网。",
    "@mia 整理周报，邮件发送。", "@mia 整理周报并保存到文件。",
    "@mia 差评单列吗", "@mia 请将差评单列的原因解释一下。",
    "@mia 补充材料：  ", "@mia 补充材料：反馈 2 条，发给客户。",
    "@mia 差评单列，先别动。", "@mia 按周统计，@alex 看一下。",
    "@mia 整理一份有关周报的说明。", "@mia 准备评审周报。",
    "@mia 整理周报，多久可以完成", "@mia 写一份周报，等我同意再开始。",
    "@mia Prepare to review the report.", "@mia Write about the report.",
    "@mia Please review the report.", "@mia Write a report generator.",
    "@mia Draft a weekly report and send it by email.", "@mia Draft a report, but do not start.",
    "@mia Include the sources?", "@mia Por favor, gere um relatório e publique.",
])
def test_ordinary_or_ambiguous_message(body):
    assert not requested_report(body)
    assert not report_addition(body)
