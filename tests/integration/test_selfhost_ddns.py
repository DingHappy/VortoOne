"""Self-hosted member sessions survive a DNS change at the same HTTPS origin.

Use the real application behind an in-process ASGI reverse proxy. DNS and TLS
termination are simulated, and no network socket or official service is needed.
"""

import socket
from urllib.parse import urlsplit

import pytest

from tests.unit.test_app_invitations import PUBLIC_ORIGIN, _accept_and_sign_in, _native_owner
from tests.unit.test_member_login import home  # noqa: F401 - temporary workspace fixture
from tests.unit.test_team_channels import _create


class _Proxy:
    """Only the address currently mapped by the simulated router reaches Home."""

    def __init__(self, app):
        self.app = app
        self.wan = self.dns = "192.0.2.10"

    async def __call__(self, scope, receive, send):
        address = urlsplit(PUBLIC_ORIGIN)
        assert scope["scheme"] in ("https", "wss")
        assert dict(scope["headers"])[b"host"].decode() == address.netloc
        if self.dns != self.wan:
            raise ConnectionError("stale DNS record")
        # The proxy preserves the requested host and supplies the remote client IP.
        forwarded = [(b"x-forwarded-proto", b"https"), (b"x-forwarded-host", address.netloc.encode())]
        await self.app(
            {**scope, "server": ("127.0.0.1", 8080), "client": ("198.51.100.9", 44012),
             "headers": [*scope["headers"], *forwarded]},
            receive, send,
        )


def test_selfhosted_invitation_reconnects_to_same_origin_without_official_services(
    home, monkeypatch, tmp_path
):
    def no_network(*args, **kwargs):
        pytest.fail("a self-hosted invitation attempted external access")

    for variable in ("VORTOONE_PUBLIC_URL", "VORTOONE_MOBILE_PUBLIC_ORIGIN", "VORTOONE_PLATFORM_HOME_TOKEN"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr("src.gateway.official_relay.home", no_network)
    monkeypatch.setattr("src.gateway.remote_access.detect_remote_tools", lambda **kwargs: {})
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<p>Desktop UI fixture</p>", encoding="utf-8")
    monkeypatch.setenv("VORTOONE_APP_UI_DIR", str(ui))

    owner = _native_owner(home)
    saved = owner.put(
        home["base"] + "/remote-access",
        json={"mode": "custom", "publicOrigin": PUBLIC_ORIGIN, "startTunnel": False},
    )
    assert saved.status_code == 200
    assert saved.json()["effectiveOrigin"] == PUBLIC_ORIGIN
    assert not saved.json()["platformLinked"]
    email = "selfhosted@example.test"
    invite = owner.post(home["base"] + "/invitations", json={"email": email})
    assert invite.status_code == 200 and invite.json()["url"].startswith(PUBLIC_ORIGIN + "/invite/")

    proxy = _Proxy(home["app"])
    member, user_id = _accept_and_sign_in(
        {**home, "app": proxy}, invite.json()["url"], email, "Local member"
    )
    channel = _create(home, "selfhosted")
    assert member.post(channel + "/join").status_code == 204
    channel_id = channel.rsplit("/", 1)[1]
    path = channel + "/messages"
    wss = PUBLIC_ORIGIN.replace("https://", "wss://") + "/api/ws?orgId=" + home["org"]

    def exchange(text):
        with member.websocket_connect(wss) as ws:
            assert ws.receive_json()["userId"] == user_id
            ws.send_json({"type": "subscribe", "channelId": channel_id})
            assert ws.receive_json() == {"type": "subscribed", "channelId": channel_id}
            sent = owner.post(path, json={"body": text})
            assert sent.status_code == 200
            assert ws.receive_json()["event"]["messageId"] == sent.json()["id"]
        assert member.post(path, json={"body": text + " received"}).status_code == 200

    exchange("first")
    proxy.wan = "192.0.2.11"
    with pytest.raises(ConnectionError, match="stale DNS"):
        member.get(path)
    proxy.dns = proxy.wan
    assert member.get("/api/app/me").json()["user"]["id"] == user_id
    exchange("second")

    for client in (owner, member):
        assert [row["body"] for row in client.get(path).json()["messages"]] == [
            "first", "first received", "second", "second received",
        ]
