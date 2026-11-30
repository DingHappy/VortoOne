"""收件箱的提醒反馈（ADR-032 6.6）：所有者对台账里的通知标「不用提醒」「应该早点」，只记下来和影子记录对照。"""
import json

from src.scheduling.decision_shadow import text_hash
from src.scheduling.notices import record_notice
from src.utils.state_dir import state_dir
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture

TEXT = "🧩 后台子任务「整理周报」交回了汇报。回到对话里让我汇报。"


def _item(home):
    record_notice(home["root"], TEXT, source="assistant")
    item, = [row for row in home["owner"].get(f"{home['base']}/notifications").json()["items"]
             if row["latest"].get("text") == TEXT]
    return item


def test_owner_marks_and_withdraws_feedback_on_a_ledger_notice(home):
    item = _item(home)
    assert item["feedbackable"] is True and item["feedback"] is None
    url = f"{home['base']}/notifications/{item['id']}/feedback"
    marked = home["owner"].post(url, json={"value": "less"})
    assert marked.status_code == 200, marked.text
    assert marked.json()["feedback"] == "less"
    again, = [row for row in home["owner"].get(f"{home['base']}/notifications").json()["items"] if row["id"] == item["id"]]
    assert again["feedback"] == "less" and again["readAt"] == item["readAt"]      # 不改已读、不改提醒
    stored = json.loads((state_dir(home["root"]) / "logs" / "notice_feedback.json").read_text(encoding="utf-8"))
    assert stored[item["id"]]["value"] == "less" and stored[item["id"]]["textHash"] == text_hash(TEXT)
    assert home["owner"].post(url, json={"value": "sooner"}).json()["feedback"] == "sooner"
    assert home["owner"].post(url, json={"value": None}).json()["feedback"] is None
    assert item["id"] not in json.loads((state_dir(home["root"]) / "logs" / "notice_feedback.json").read_text())


def test_only_the_owner_and_only_ledger_notices(home):
    item = _item(home)
    member = _join(home)
    url = f"{home['base']}/notifications/{item['id']}/feedback"
    assert member.post(url, json={"value": "less"}).status_code in (403, 404)
    assert home["owner"].post(url, json={"value": "maybe"}).status_code == 422
    missing = f"{home['base']}/notifications/not-a-notice/feedback"
    assert home["owner"].post(missing, json={"value": "less"}).status_code == 404


def test_the_shadow_record_and_the_feedback_share_one_fingerprint():
    assert text_hash(TEXT) == text_hash(TEXT.replace("。", "。 "))     # 空白差异不算两条
    assert text_hash(TEXT) != text_hash(TEXT + "另一件")
