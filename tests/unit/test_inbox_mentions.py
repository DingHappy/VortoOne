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


def _everyone_may_mention_all(home, allowed):
    roles = home["owner"].get(f"{home['base']}/roles").json()["roles"]
    permissions = set(next(role["permissions"] for role in roles if role["id"] == "everyone"))
    permissions = permissions | {"mention_everyone"} if allowed else permissions - {"mention_everyone"}
    assert home["owner"].patch(f"{home['base']}/roles/everyone",
                               json={"permissions": sorted(permissions)}).status_code == 204


def test_everyone_mentions_count_only_from_people_allowed_to_send_them(home):
    owner, ana, lee = home["owner"], _join(home), _join(home, "lee@example.com", "小李")
    url = _create(home, "全员")
    for person in (ana, lee):
        assert person.post(f"{url}/join").status_code == 204
    owner.post(f"{url}/messages", json={"body": "@所有人 明天十点开会"})                 # 所有者总可以
    _everyone_may_mention_all(home, False)
    lee.post(f"{url}/messages", json={"body": "@everyone 我请大家喝咖啡"})              # 小李没有这个权限
    texts = [item["latest"]["text"] for item in _mentions(ana, home)["items"]]
    assert texts == ["@所有人 明天十点开会"]
    _everyone_may_mention_all(home, True)
    lee.post(f"{url}/messages", json={"body": "@everyone 下午茶"})
    assert "@everyone 下午茶" in [item["latest"]["text"] for item in _mentions(ana, home)["items"]]
    assert all(item["latest"]["text"] != "@everyone 下午茶" for item in _mentions(lee, home)["items"])  # 自己发的不算


def test_unread_person_dms_show_until_read(home):
    owner, ana = home["owner"], _join(home)
    opened = owner.post(f"{home['base']}/dms", json={"userId": ana.member_id})
    assert opened.status_code == 200, opened.text
    channel = opened.json()["channelId"]
    assert owner.post(f"{home['base']}/channels/{channel}/messages", json={"body": "周五前把报销交了"}).status_code == 200
    item, = [row for row in _mentions(ana, home)["items"] if row["kind"] == "dm"]
    assert item["latest"]["text"] == "周五前把报销交了" and item["source"]["channelId"] == channel
    assert [row for row in _mentions(owner, home)["items"] if row["kind"] == "dm"] == []   # 自己发的私聊不算
    assert ana.post(f"{home['base']}/channels/{channel}/read", json={}).status_code in (200, 204)
    assert [row for row in _mentions(ana, home)["items"] if row["kind"] == "dm"] == []
