"""频道和成员私信里的附件：Desktop 与 iPhone 共用的一道门。

能在这个对话里发言、并且持有「上传文件」才能传；读得到这个对话、并且附件确实传在这里才能取。
"""
import base64

from src.workflow.members.channel_attachments import MAX_FILE_BYTES, ChannelAttachments
from tests.unit.test_app_board import _drop_from_everyone
from tests.unit.test_member_agents import _join, home  # noqa: F401 - fixture
from tests.unit.test_team_channels import _create, _override

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _upload(client, channel_url, name="plan.md", body=b"# plan\n", kind="text/markdown"):
    return client.post(f"{channel_url}/attachments", files={"file": (name, body, kind)})


def _owner_id(home):
    return home["owner"].get("/api/app/me").json()["user"]["id"]


def test_people_in_a_channel_share_its_attachments(home):
    owner = home["owner"]
    ana, bo, outsider = _join(home), _join(home, "bo@example.com", "小波"), _join(home, "cy@example.com", "小慈")
    room = _create(home, "plans", visibility="private", people=[ana.member_id, bo.member_id])
    sent = _upload(ana, room)
    assert sent.status_code == 201, sent.text
    made = sent.json()
    assert made["filename"] == "plan.md" and made["size"] == 7 and made["id"].startswith("chatt_")
    assert ChannelAttachments(home["root"]).get_meta(made["id"])["uploader_id"] == ana.member_id
    link = f"[📎 plan.md](vorto-artifact://{made['id']})"
    assert ana.post(f"{room}/messages", json={"body": f"看看\n\n{link}"}).status_code == 200

    for reader in (bo, owner, ana):
        got = reader.get(f"{room}/attachments/{made['id']}")
        assert got.status_code == 200 and got.content == b"# plan\n"
        assert got.headers["content-type"] == "application/octet-stream"
        assert got.headers["content-disposition"].startswith("attachment;")
        assert got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert got.headers["cache-control"] == "no-store"
    # 不在这个私密频道的人：看不到、也传不进去
    assert outsider.get(f"{room}/attachments/{made['id']}").status_code == 404
    assert _upload(outsider, room).status_code == 404


def test_an_attachment_only_opens_in_the_conversation_it_was_sent_to(home):
    ana = _join(home)
    plans = _create(home, "plans", people=[ana.member_id])
    other = _create(home, "other", people=[ana.member_id])
    made = _upload(ana, plans).json()
    assert ana.get(f"{other}/attachments/{made['id']}").status_code == 404
    assert ana.get(f"{plans}/attachments/chatt_{'0' * 32}").status_code == 404
    assert ana.get(f"{plans}/attachments/{made['id']}").status_code == 200


def test_posting_is_needed_to_attach_but_not_to_open(home):
    owner, ana, bo = home["owner"], _join(home), _join(home, "bo@example.com", "小波")
    room = _create(home, "announcements", people=[ana.member_id, bo.member_id])
    made = _upload(bo, room).json()
    assert _override(owner, room, "person", ana.member_id, deny=["post"]).status_code == 200
    refused = _upload(ana, room)
    assert refused.status_code == 403
    assert ana.get(f"{room}/attachments/{made['id']}").status_code == 200


def test_the_upload_item_is_needed_to_attach(home):
    owner, ana = home["owner"], _join(home)
    room = _create(home, "plans", people=[ana.member_id])
    _drop_from_everyone(home, "upload_files")
    refused = _upload(ana, room)
    assert refused.status_code == 403 and "上传文件" in refused.json()["error"]["message"]
    assert _upload(owner, room).status_code == 201                  # 所有者总是有


def test_people_in_a_person_dm_share_its_attachments(home):
    ana, bo, cy = _join(home), _join(home, "bo@example.com", "小波"), _join(home, "cy@example.com", "小慈")
    channel = ana.post(home["base"] + "/dms", json={"userId": bo.member_id}).json()["channelId"]
    url = f"{home['base']}/channels/{channel}"
    made = _upload(ana, url)
    assert made.status_code == 201, made.text
    assert bo.get(f"{url}/attachments/{made.json()['id']}").content == b"# plan\n"
    assert cy.get(f"{url}/attachments/{made.json()['id']}").status_code == 404
    assert _upload(cy, url).status_code == 404
    with_owner = ana.post(home["base"] + "/dms", json={"userId": _owner_id(home)}).json()["channelId"]
    assert _upload(home["owner"], f"{home['base']}/channels/{with_owner}").status_code == 201


def test_only_images_are_shown_in_place(home):
    ana = _join(home)
    room = _create(home, "plans", people=[ana.member_id])
    picture = _upload(ana, room, "dot.png", PNG, "image/png").json()
    shown = ana.get(f"{room}/attachments/{picture['id']}")
    assert shown.headers["content-type"] == "image/png" and shown.headers["content-disposition"].startswith("inline;")
    page = _upload(ana, room, "x.html", b"<script>alert(1)</script>", "text/html").json()
    served = ana.get(f"{room}/attachments/{page['id']}")
    assert served.headers["content-type"] == "application/octet-stream"
    assert served.headers["content-disposition"].startswith("attachment;")
    risky = _upload(ana, room, "../../etc/passwd", b"x", "text/plain").json()
    assert risky["filename"] == "passwd"


def test_the_phone_gateway_form_and_the_size_limit(home):
    ana = _join(home)
    room = _create(home, "plans", people=[ana.member_id])
    sent = ana.post(f"{room}/attachments", json={
        "filename": "photo.jpg", "mimeType": "image/jpeg", "title": "照片", "dataBase64": base64.b64encode(b"jpg").decode()})
    assert sent.status_code == 201 and sent.json()["title"] == "照片"
    assert ana.post(f"{room}/attachments", json={"filename": "x", "dataBase64": "@@"}).status_code == 400
    assert _upload(ana, room, body=b"").status_code == 400
    assert _upload(ana, room, body=b"x" * (MAX_FILE_BYTES + 1)).status_code == 413


def test_other_conversations_have_no_attachments_here(home):
    owner = home["owner"]
    agent_dm = owner.post(f"{home['base']}/dms", json={"agentId": home["main"]["id"]}).json()["channelId"]
    assert _upload(owner, f"{home['base']}/channels/{agent_dm}").status_code in {403, 404}


def test_a_local_only_channel_takes_text_only(home):
    ana = _join(home)
    made = home["owner"].post(f"{home['base']}/channels", json={
        "name": "local", "visibility": "private", "localOnly": True, "userIds": [ana.member_id]})
    assert made.status_code == 201, made.text
    room = f"{home['base']}/channels/{made.json()['id']}"
    assert ana.post(f"{room}/messages", json={"body": "文字可以"}).status_code == 200
    assert _upload(ana, room).status_code == 403
