"""CLI 参数解析测试（离线，不触发任何业务执行）。

只验证 argparse 层：无命令给总览、必填参数被强制、子命令能解析。
不调用 run_*（那些需 LLM/网络），所以这里只测“解析与分发前”的行为。
"""


import sys

import pytest

from src import cli


def test_no_command_prints_overview_and_exits_zero(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["vortocode"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "可用命令" in out
    assert "agent" in out and "analyze" in out             # 仍支持主 Agent 和任务分析
    assert "self-" not in out
    assert "迁移提示" in out
    assert "legacy-inventory" in out and "legacy-verify" in out


@pytest.mark.parametrize("command", ["self-analyze", "self-improve", "self-fix"])
def test_removed_commands_are_unknown(monkeypatch, capsys, command):
    monkeypatch.setattr(sys, "argv", ["vortocode", command])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_run_command_retired(monkeypatch, capsys):
    # 5 角色批处理入口 vc run 已退役（被 agent 隔离 dev 流水线取代）→ 应作为未知命令报错
    monkeypatch.setattr(sys, "argv", ["vortocode", "run", "-t", "x"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code != 0                       # 无效命令：非零退出


def test_help_is_per_command(monkeypatch, capsys):
    # 子命令 -h 只显示该命令自己的参数（不再是全局糊一脸）
    monkeypatch.setattr(sys, "argv", ["vortocode", "analyze", "-h"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "--task" in out
    assert "--stage" not in out          # 其它命令的参数不应出现在任务分析帮助里


# ---- 长跑命令的运行计时（_with_progress）----

@pytest.mark.asyncio
async def test_with_progress_returns_value_and_silent_on_non_tty(monkeypatch, capsys):
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)

    async def work():
        return 42

    assert await cli._with_progress(work(), "x") == 42
    assert capsys.readouterr().err == ""              # 非 TTY（管道/日志）完全静默


@pytest.mark.asyncio
async def test_with_progress_propagates_exception(monkeypatch):
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)

    async def boom():
        raise ValueError("nope")

    with pytest.raises(ValueError, match="nope"):
        await cli._with_progress(boom(), "x")


@pytest.mark.asyncio
async def test_with_progress_ticks_and_clears_on_tty(monkeypatch, capsys):
    import asyncio
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)

    async def work():
        await asyncio.sleep(0.05)
        return "ok"

    assert await cli._with_progress(work(), "测试中") == "ok"
    err = capsys.readouterr().err
    assert "测试中" in err and "⏳" in err             # TTY 下出现计时行
    assert "\x1b[K" in err                             # 结束清掉计时行


# ---- headless agent（仿 claude -p）----

class _ScriptedLLM:
    """按调用顺序依次返回预设 content；用完停在最后一条（与 test_main_agent 同构）。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    async def chat(self, messages, **kwargs):
        i = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return {"content": self.responses[i]}


def test_agent_missing_prompt_exits_2(monkeypatch):
    # 非 TTY stdin 但给空 → 解析为无 prompt → 退出码 2
    monkeypatch.setattr(sys, "argv", ["vortocode", "agent"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)   # 交互式 → 不读 stdin
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 2


# ---- headless agent：图片输入 ----

class _CapturingLLM:
    """记下最后一次 chat 的 messages，便于断言多模态 content 块；恒定回一句。"""

    def __init__(self, reply):
        self.reply = reply
        self.last_messages = None

    async def chat(self, messages, **kwargs):
        self.last_messages = messages
        return {"content": self.reply}


def _png(tmp_path):
    import base64
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    p = tmp_path / "shot.png"
    p.write_bytes(raw)
    return p


def test_agent_bad_image_exits_2(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["vortocode", "agent", "-i", "/no/such.png", "hi"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 2


def _wav(tmp_path):
    import base64
    raw = base64.b64decode("UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=")
    p = tmp_path / "clip.wav"
    p.write_bytes(raw)
    return p


def test_agent_bad_audio_exits_2(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["vortocode", "agent", "-a", "/no/such.mp3", "hi"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 2


# ---- 语音回复（TTS：--speak）----

class _TTSLLM:
    """既能 chat（驱动回合）又能 tts（合成语音）的假 LLM。记下 tts 收到的文本/voice。"""
    def __init__(self, reply, wav=b"RIFFfake"):
        self.reply = reply
        self.wav = wav
        self.tts_calls = []

    async def chat(self, messages, **k):
        return {"content": self.reply}

    async def tts(self, text, voice=None, model=None):
        self.tts_calls.append({"text": text, "voice": voice})
        return self.wav


# ---- cron / heartbeat 子命令（D3）----
def test_cron_subcommand_parses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["vortocode", "cron", "-h"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0
    assert "list" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_run_cron_list_empty_and_populated(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    await cli.run_cron("list")
    assert "无 cron 作业" in capsys.readouterr().out

    d = tmp_path / ".vortoone"
    d.mkdir()
    (d / "cron.yaml").write_text(
        'jobs:\n  - name: nightly\n    schedule: "at 02:00"\n    prompt: 跑夜跑\n', encoding="utf-8")
    await cli.run_cron("list")
    out = capsys.readouterr().out
    assert "nightly" in out and "at 02:00" in out


@pytest.mark.asyncio
async def test_run_cron_run_unknown_exits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        await cli.run_cron("run", "nope")
    assert e.value.code == 2


