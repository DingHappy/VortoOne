"""收件箱的「@我」：只认登记的用户名整词，只看他读得到的频道，已读跟着频道读到的位置。"""
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_team_channels import _create


def _mentions(client, home):
    response = client.get(f"{home['base']}/notifications", params={"filter": "mentions"})
    assert response.status_code == 200, response.text
    return response.json()


def _named(home, client, handle):
    assert client.patch(f"{home['base']}/me", json={"handle": handle}).status_code == 200


def test_exact_handle_mentions_from_others_in_joined_channels(home):
    owner, ana = home["owner"], _join(home)
    _named(home, ana, "xiaowang")
    url = _create(home, "周会")
    assert ana.post(f"{url}/join").status_code == 204
    owner.post(f"{url}/messages", json={"body": "@xiaowang 周三的纪要你来整理"})
    owner.post(f"{url}/messages", json={"body": "发到 team@xiaowang.cn 就行"})      # 邮箱里的不算
    owner.post(f"{url}/messages", json={"body": "@xiaowangzi 是另一个人"})          # 前缀相同不算
    ana.post(f"{url}/messages", json={"body": "@xiaowang 我自己提醒一下"})           # 自己发的不算
    page = _mentions(ana, home)
    assert [item["latest"]["text"] for item in page["items"]] == ["@xiaowang 周三的纪要你来整理"]
    item = page["items"][0]
    assert item["kind"] == "mention" and item["actors"][0]["type"] == "person" and item["readAt"] is None
    assert page["counts"]["mentions"] == 1
    assert _mentions(owner, home)["items"] == []                                     # 没人 @ 所有者


def test_leaving_the_channel_drops_the_mention(home):
    owner, ana = home["owner"], _join(home)
    url = _create(home, "临时讨论")
    assert ana.post(f"{url}/join").status_code == 204
    owner.post(f"{url}/messages", json={"body": f"@{ana.member_id} 看一下"})        # 没设用户名：默认是成员 id
    assert len(_mentions(ana, home)["items"]) == 1
    assert ana.post(f"{url}/leave").status_code == 204
    assert _mentions(ana, home)["items"] == []


def test_mentions_can_be_marked_done_and_read_all(home):
    owner, ana = home["owner"], _join(home)
    _named(home, ana, "xiaowang")
    url = _create(home, "周会")
    assert ana.post(f"{url}/join").status_code == 204
    owner.post(f"{url}/messages", json={"body": "@xiaowang 第一件"})
    inbox = f"{home['base']}/notifications"
    item, = _mentions(ana, home)["items"]
    done = ana.post(f"{inbox}/{item['id']}/done", json={"done": True}).json()
    assert done["doneAt"] and done["readAt"]
    assert _mentions(ana, home)["items"] == []
    assert ana.post(f"{inbox}/{item['id']}/done", json={"done": False}).status_code == 200
    owner.post(f"{url}/messages", json={"body": "@xiaowang 第二件"})
    assert ana.post(f"{inbox}/read-all", json={"filter": "mentions"}).json()["ids"]
    assert all(row["readAt"] for row in _mentions(ana, home)["items"])


def test_reading_the_channel_reads_the_mention(home):
    owner, ana = home["owner"], _join(home)
    _named(home, ana, "xiaowang")
    url = _create(home, "周会")
    assert ana.post(f"{url}/join").status_code == 204
    owner.post(f"{url}/messages", json={"body": "@xiaowang 看一下这个"})
    assert _mentions(ana, home)["items"][0]["readAt"] is None
    assert ana.post(f"{url}/read", json={}).status_code in (200, 204)
    assert _mentions(ana, home)["items"][0]["readAt"]
