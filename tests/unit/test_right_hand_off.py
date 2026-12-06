"""「右手代批」没有打开过：没有代批决定可以撤销。"""

from tests.unit.test_member_agents import home  # noqa: F401 - pytest fixture


def test_there_is_no_decision_to_undo(home):
    owner, base = home["owner"], home["base"]
    assert owner.post(f"{base}/right-hand-decisions/anything/undo", json={}).status_code == 404
