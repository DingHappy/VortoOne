"""IM 桥内嵌 serve（b3 PR-5）单测——单进程唯一状态所有者 + 通知三路收口。

假 adapter（不触网）驱动：内嵌登记/注销、共享 runner 的 kind 分发、通知三路
（台账/WS/IM）都到、凭证 fail-closed。真机端到端等用户 IM 凭证（与 D2 一起验）。
"""

import asyncio

import pytest

pytest.importorskip("fastapi")

from src.gateway import im_service  # noqa: E402


class FakeAdapter:
    """最小通道 adapter：记录出站消息；poll 挂起（测试不走轮询）。"""
    edits_supported = True

    def __init__(self):
        self.sent: list = []

    async def send_text(self, text):
        self.sent.append(str(text))

    async def send_confirm(self, text, cid):
        self.sent.append(f"[confirm:{cid}] {text}")

    async def poll(self):
        while True:
            await asyncio.sleep(3600)
            yield None                                       # pragma: no cover

    async def ack_callback(self, ev):
        pass

    async def close(self):
        pass


class FakeRunner:
    """最小共享 runner：记录 submit 与订阅（subscribe 返回真退订，供泄漏断言）。"""
    def __init__(self):
        self.submitted: list = []
        self.subs: list = []

    async def submit(self, prompt, kind="dev"):
        from src.workflow.tasks.tasks import BackgroundTask
        t = BackgroundTask.new(kind, prompt)
        self.submitted.append((kind, prompt))
        return t

    def subscribe(self, cb):
        self.subs.append(cb)
        return lambda: self.subs.remove(cb)


@pytest.fixture(autouse=True)
def _clean_registry():
    yield
    im_service.stop_embedded()                               # 每例后注销，防串测


# ------------------------------------------------------------ 内嵌装配：共享 runner + kind 分发
@pytest.mark.asyncio
async def test_notification_role_blocks_commands_and_approvals_without_agent(tmp_path, monkeypatch):
    from src.im.bridge import IMBridge
    from src.im.channel import ChannelEvent
    from src.workflow.tasks.tasks import BackgroundTask

    monkeypatch.setenv("VORTOONE_IM_ROLE", "notify")
    monkeypatch.setattr(IMBridge, "_build_agent", lambda self: pytest.fail("notification sink built an agent"))
    adapter, runner = FakeAdapter(), FakeRunner()
    bridge, _ = im_service.start_embedded("telegram", str(tmp_path), adapter=adapter,
                                        owner="42", runner=runner)
    assert bridge.liveness()["role"] == "notify"
    pending = asyncio.get_running_loop().create_future()
    bridge._pending["confirmation"] = pending
    for text in ("/task change code", "/mode build", "change code"):
        await bridge._on_event(ChannelEvent(kind="message", sender_id="42", text=text))
    await bridge._on_event(ChannelEvent(kind="callback", sender_id="42", callback_id="confirmation", approved=True))
    assert not runner.submitted and not pending.done() and not adapter.sent
    task = BackgroundTask(id="notify-test", kind="dev", prompt="test", status="running", log=["progress"])
    bridge._on_task_update(task)
    await asyncio.sleep(0)
    assert not adapter.sent
    for status in ("done", "failed", "blocked"):
        task.status = status
        bridge._on_task_update(task)
        await asyncio.sleep(0)
    assert any("notify-test" in text for text in adapter.sent)
    assert len(adapter.sent) == 3
    im_service.stop_embedded()

@pytest.mark.asyncio
async def test_restart_embedded_leaves_single_subscription(tmp_path):
    """启-停-再启（lifespan 重启/动态启停）：订阅数始终 1，不随轮次累积。"""
    runner = FakeRunner()
    for _ in range(3):
        im_service.start_embedded("telegram", str(tmp_path),
                                  adapter=FakeAdapter(), owner="42", runner=runner)
        assert len(runner.subs) == 1
        im_service.stop_embedded()
        assert len(runner.subs) == 0


# ------------------------------------------------------------ 通知三路（#129 收口）
@pytest.mark.asyncio
async def test_notifier_delivers_three_ways(tmp_path, monkeypatch):
    """make_notifier：台账 + WS 广播 + IM 推 owner 三路都到；一路挂不拖另两路。"""
    import src.web.task_events as task_events
    from src.web.routers import tasks as tr

    ws_got: list = []
    monkeypatch.setattr(task_events, "broadcast_notice", ws_got.append)
    adapter = FakeAdapter()
    im_service.start_embedded("telegram", str(tmp_path),
                              adapter=adapter, owner="42", runner=FakeRunner())
    notify = tr.make_notifier(str(tmp_path))
    await notify("cron 作业 nightly 跑完：全绿")
    assert any("nightly" in n.get("text", "") for n in tr.load_notices(str(tmp_path), 10))  # ① 台账
    assert ws_got and "nightly" in ws_got[0]                 # ② WS 广播
    assert adapter.sent and "nightly" in adapter.sent[-1]    # ③ IM 推 owner


@pytest.mark.asyncio
async def test_notifier_without_bridge_still_two_ways(tmp_path, monkeypatch):
    """没内嵌 bridge：IM 路 no-op，台账/WS 照常（不抛、不丢）。"""
    import src.web.task_events as task_events
    from src.web.routers import tasks as tr
    ws_got: list = []
    monkeypatch.setattr(task_events, "broadcast_notice", ws_got.append)
    notify = tr.make_notifier(str(tmp_path))
    await notify("值班发现：CI 红了")
    assert any("CI 红" in n.get("text", "") for n in tr.load_notices(str(tmp_path), 10))
    assert ws_got


@pytest.mark.asyncio
async def test_notify_owner_im_failure_swallowed(tmp_path):
    """IM 发送炸了：不抛、不拖垮调度循环——但必须返回 **False**。

    以前注册的是 `_safe_send`（吞异常），发送失败被吞在半路，notify_owner 报 True——
    "台账说投了、手机没响、查无痕迹"（真机 2026-07-28 早上）。现在注册不吞异常的
    `notify_send`，失败如实变成 False，投递器才落得下"未送达"的账。
    """
    class BoomAdapter(FakeAdapter):
        async def send_text(self, text):
            raise RuntimeError("网断了")

    im_service.start_embedded("telegram", str(tmp_path),
                              adapter=BoomAdapter(), owner="42", runner=FakeRunner())
    assert await im_service.notify_owner("hi") is False    # 不抛，但绝不谎报送达


@pytest.mark.asyncio
async def test_notifier_records_undelivered_marker(tmp_path, monkeypatch):
    """IM 那路没送到 → 台账必须多一条"未送达"标记（source=delivery）。

    三路里只有台账有持久保证，而"送到了"和"没送到"在台账上曾长得一模一样——
    2026-07-28 早上排查时唯一的证据是"手机没响"这个否定事实本身。
    """
    import src.web.task_events as task_events
    from src.gateway import im_runtime
    from src.web.routers import tasks as tr

    monkeypatch.setattr(task_events, "broadcast_notice", lambda _t: None)
    im_runtime.set_owner_notifier(None)                    # 明确无桥（不受前面测试注册的影响）
    await tr.make_notifier(str(tmp_path))("早报内容")
    entries = tr.load_notices(str(tmp_path), 10)
    marker = [n for n in entries if n.get("source") == "delivery"]
    assert marker and "未能推到 IM" in marker[0]["text"] and "早报内容" in marker[0]["text"]
    assert any("早报内容" in n.get("text", "") and n.get("source") != "delivery"
               for n in entries), "正文那条也要照常落账"


@pytest.mark.asyncio
async def test_notifier_no_marker_when_delivered(tmp_path, monkeypatch):
    """反向对照：真送到了就不许有标记——狼来了三次，标记就没人看了。"""
    import src.web.task_events as task_events
    from src.web.routers import tasks as tr

    monkeypatch.setattr(task_events, "broadcast_notice", lambda _t: None)
    adapter = FakeAdapter()
    im_service.start_embedded("telegram", str(tmp_path),
                              adapter=adapter, owner="42", runner=FakeRunner())
    await tr.make_notifier(str(tmp_path))("顺利送达的通知")
    assert adapter.sent and "顺利送达" in adapter.sent[-1]
    assert not [n for n in tr.load_notices(str(tmp_path), 10)
                if n.get("source") == "delivery"]


# ------------------------------------------------------------ 凭证 fail-closed
def test_build_adapter_fail_closed_on_missing_creds(monkeypatch):
    for k in ("VORTOONE_TG_TOKEN", "VORTOONE_TG_OWNER_ID",
              "VORTOONE_DD_CLIENT_ID", "VORTOONE_DD_CLIENT_SECRET", "VORTOONE_DD_OWNER_ID"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(im_service.IMConfigError, match="VORTOONE_TG_TOKEN"):
        im_service.build_adapter("telegram")
    with pytest.raises(im_service.IMConfigError, match="VORTOONE_DD_CLIENT_ID"):
        im_service.build_adapter("dingtalk")
    with pytest.raises(im_service.IMConfigError, match="未知"):
        im_service.build_adapter("wechat")


def test_server_start_fail_closed_on_im_without_creds(monkeypatch):
    """vc server --im telegram 但没配凭证：启动前就拒（显式要了就不能静默没有）。"""
    for k in ("VORTOONE_TG_TOKEN", "VORTOONE_TG_OWNER_ID"):
        monkeypatch.delenv(k, raising=False)
    from src.web.server import start_server
    with pytest.raises(SystemExit, match="VORTOONE_TG_TOKEN"):
        start_server(im="telegram")
