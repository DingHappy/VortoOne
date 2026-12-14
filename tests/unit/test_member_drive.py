"""成员自己的云盘（ADR-039 第 6 步「上传文件」）。

持有「上传文件」的成员往自己的云盘里加文件；只有他本人看得到，所有者和别的成员都看不到。
收回这一项后，已有的文件还是他的：能看、能下载、能删，只是加不了新的。
云盘放在他的个人空间里，移出后跟着个人空间保留 7 天再删。
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.agents.tools.artifacts import ArtifactStore
from src.web import app_views as views
from src.workflow.members import personal_space
from tests.unit.test_member_login import ORIGIN, _join, home  # noqa: F401 - fixture

MD = b"# plan\n"


def _files(name="plan.md", body=MD, kind="text/markdown"):
    return {"file": (name, body, kind)}


def _me(browser) -> str:
    return browser.get("/api/app/me").json()["user"]["id"]


def lands_in_own_drive(home, response) -> dict:
    """成员的上传进了他自己的云盘，不进所有者上传的私有库。其它测试文件也用它。"""
    assert response.status_code == 201, response.text
    made = response.json()
    person = made["createdBy"]
    assert person["type"] == "person" and person["id"].startswith("m_")
    assert ArtifactStore(home["root"], desktop_uploads=True).meta(made["id"]) is None
    assert views.member_drive(home["root"], person["id"]).meta(made["id"]) is not None
    return made


def _drop_upload_from_everyone(home):
    owner, base = home["owner"], home["base"]
    everyone = next(r for r in owner.get(f"{base}/roles").json()["roles"] if r["id"] == "everyone")
    assert "upload_files" in everyone["permissions"]
    kept = [item for item in everyone["permissions"] if item != "upload_files"]
    assert owner.patch(f"{base}/roles/everyone", json={"permissions": kept}).status_code == 204


def test_a_members_upload_is_theirs_alone(home):
    owner, drive = home["owner"], f"{home['base']}/artifacts"
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    made = lands_in_own_drive(home, ana.post(f"{drive}/files", files=_files()))
    aid = made["id"]
    assert made["createdBy"] == {"type": "person", "id": _me(ana)}
    assert made["canDelete"] is True and made["canEdit"] is True
    assert made["content"]["text"] == MD.decode()

    assert [row["id"] for row in ana.get(drive).json()["artifacts"]] == [aid]
    assert ana.get(f"{drive}/{aid}").json()["content"]["name"] == "plan.md"
    assert [row["version"] for row in ana.get(f"{drive}/{aid}/versions").json()["versions"]] == [1]
    link = ana.get(f"{drive}/{aid}/download").json()["url"]
    assert ana.get(link).content == MD
    assert ana.get(f"{drive}/{aid}/file").content == MD

    # 所有者看不到，别的成员也看不到；带着她的下载地址也取不到
    assert aid not in [row["id"] for row in owner.get(drive).json()["artifacts"]]
    assert owner.get(f"{drive}/{aid}").status_code == 404
    assert owner.get(f"{drive}/{aid}/file").status_code in {404, 409}
    assert owner.get(link).status_code == 403
    assert bo.get(drive).json()["artifacts"] == []
    assert bo.get(f"{drive}/{aid}").status_code == 404
    assert bo.get(f"{drive}/{aid}/versions").status_code == 404
    assert bo.get(link).status_code == 403
    assert bo.post(f"{drive}/{aid}/files", files=_files(body=b"bo")).status_code == 404
    assert bo.delete(f"{drive}/{aid}").status_code == 404
    assert ana.get(f"{drive}/{aid}/file").content == MD


def test_a_member_never_reaches_the_owners_uploads(home):
    owner, drive = home["owner"], f"{home['base']}/artifacts"
    mine = owner.post(f"{drive}/files", files=_files("owner.md", b"secret")).json()["id"]
    ana = _join(home)
    ours = lands_in_own_drive(home, ana.post(f"{drive}/files", files=_files()))["id"]
    assert [row["id"] for row in ana.get(drive).json()["artifacts"]] == [ours]
    for path in (f"{drive}/{mine}", f"{drive}/{mine}/versions", f"{drive}/{mine}/download", f"{drive}/{mine}/file"):
        assert ana.get(path).status_code == 404, path
    assert ana.post(f"{drive}/{mine}/files", files=_files("owner.md", b"x")).status_code == 404
    assert ana.delete(f"{drive}/{mine}").status_code == 404
    assert ana.post(f"{drive}/{mine}/restore", json={}).status_code == 404
    assert owner.get(f"{drive}/{mine}/file").content == b"secret"


def test_documents_and_new_versions_stay_in_the_members_drive(home):
    drive = f"{home['base']}/artifacts"
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    doc = lands_in_own_drive(home, ana.post(drive, json={"title": "周报", "content": {"kind": "document", "markdown": "一"}}))
    edited = ana.post(f"{drive}/{doc['id']}/versions", json={"baseVersion": 1, "content": {"kind": "document", "markdown": "二"}})
    assert edited.status_code == 200 and edited.json()["version"] == 2
    assert bo.post(f"{drive}/{doc['id']}/versions",
                   json={"baseVersion": 2, "content": {"kind": "document", "markdown": "抢"}}).status_code == 404

    text = lands_in_own_drive(home, ana.post(f"{drive}/files", files=_files()))
    second = ana.post(f"{drive}/{text['id']}/files", files=_files(body=b"# plan v2\n"))
    assert second.status_code == 201 and second.json()["version"] == 2
    assert [row["version"] for row in ana.get(f"{drive}/{text['id']}/versions").json()["versions"]] == [2, 1]
    assert ana.get(f"{drive}/{text['id']}/file", params={"version": 1}).content == MD


def test_adding_needs_the_item_but_keeping_does_not(home):
    drive = f"{home['base']}/artifacts"
    ana = _join(home)
    aid = lands_in_own_drive(home, ana.post(f"{drive}/files", files=_files()))["id"]
    _drop_upload_from_everyone(home)
    assert ana.post(f"{drive}/files", files=_files("more.md")).status_code == 403
    assert ana.post(drive, json={"title": "x", "content": {"kind": "document", "markdown": "x"}}).status_code == 403
    assert ana.post(f"{drive}/{aid}/files", files=_files(body=b"v2")).status_code == 403
    # 已有的还是她的
    assert [row["id"] for row in ana.get(drive).json()["artifacts"]] == [aid]
    assert ana.get(f"{drive}/{aid}/file").content == MD
    assert ana.delete(f"{drive}/{aid}").status_code == 204
    assert [row["id"] for row in ana.get(f"{home['base']}/artifacts-trash").json()["files"]] == [aid]


def test_each_member_has_their_own_trash(home):
    owner, base = home["owner"], home["base"]
    drive = f"{base}/artifacts"
    ana, bo = _join(home), _join(home, "bo@example.com", "小波")
    aid = lands_in_own_drive(home, ana.post(f"{drive}/files", files=_files()))["id"]
    assert ana.delete(f"{drive}/{aid}").status_code == 204
    assert ana.get(drive).json()["artifacts"] == []
    trashed = ana.get(f"{base}/artifacts-trash").json()["files"]
    assert [row["id"] for row in trashed] == [aid]
    assert trashed[0]["createdBy"] == {"type": "person", "id": _me(ana)}
    assert bo.get(f"{base}/artifacts-trash").json() == {"files": []}
    assert aid not in [row["id"] for row in owner.get(f"{base}/artifacts-trash").json()["files"]]
    assert bo.post(f"{drive}/{aid}/restore", json={}).status_code == 404
    assert owner.post(f"{drive}/{aid}/restore", json={}).status_code == 404
    assert owner.delete(f"{base}/artifacts-trash/{aid}").status_code == 404

    assert ana.post(f"{drive}/{aid}/restore", json={}).status_code == 204
    assert ana.get(f"{drive}/{aid}/file").content == MD
    assert ana.delete(f"{drive}/{aid}").status_code == 204
    assert ana.delete(f"{base}/artifacts-trash/{aid}").status_code == 204
    assert ana.get(f"{base}/artifacts-trash").json() == {"files": []}


def test_the_drive_lives_in_the_personal_space_and_leaves_with_it(home):
    owner, base = home["owner"], home["base"]
    ana = _join(home)
    member_id = _me(ana)
    lands_in_own_drive(home, ana.post(f"{base}/artifacts/files", files=_files()))
    space = personal_space.space_root(home["root"], member_id)
    assert views.member_drive(home["root"], member_id).root.is_relative_to(space)

    assert owner.delete(f"{base}/members/{member_id}").status_code == 204
    assert ana.get(f"{base}/artifacts").status_code in {401, 403}
    later = datetime.now(timezone.utc) + timedelta(days=personal_space.KEEP_DAYS, minutes=1)
    assert personal_space.purge_due(home["root"], now=later) == [member_id]
    assert not Path(space).exists()


def test_nobody_reaches_a_drive_without_signing_in(home):
    drive = f"{home['base']}/artifacts"
    ana = _join(home)
    aid = lands_in_own_drive(home, ana.post(f"{drive}/files", files=_files()))["id"]
    link = ana.get(f"{drive}/{aid}/download").json()["url"]
    stranger = TestClient(home["app"], headers=ORIGIN)
    assert stranger.get(link).status_code in {401, 403}
    assert stranger.post(f"{drive}/files", files=_files()).status_code in {401, 403}
