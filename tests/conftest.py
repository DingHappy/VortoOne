"""Pytest 共享夹具（全套件）。"""
import os
import shlex
import shutil

import pytest


@pytest.fixture
def isolated_personal_codex_git(tmp_path_factory, monkeypatch):
    """Keep the host's Git configuration out of temporary-repository tests."""
    git = shutil.which("git")
    assert git is not None
    directory = tmp_path_factory.mktemp("personal-codex-git")
    global_config = directory / "gitconfig"
    global_config.touch()
    wrapper = directory / "git"
    # personal_git strips inherited GIT_* variables, so set these inside the wrapper.
    wrapper.write_text(
        "#!/bin/sh\n"
        "unset GIT_CONFIG GIT_CONFIG_PARAMETERS\n"
        f"export GIT_CONFIG_GLOBAL={shlex.quote(str(global_config))}\n"
        "export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_COUNT=0\n"
        f'exec {shlex.quote(git)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(directory), prepend=os.pathsep)
    return global_config


MAX_PARAM_ID = 120


def pytest_make_parametrize_id(config, val, argname):
    """参数化时把超大的输入换成「长度 + 摘要」当测试名，不把输入本身当名字。

    有的用例拿几十万字符的输入测上限，pytest 默认把整个值拼进 nodeid（最长 56 万字符）。CI 用 ``-vv``
    逐条打印 nodeid，2026-11-22 卡在打印一条 26 万字符的名字上，两个 worker 一起停住，20 分钟超时。
    """
    if not isinstance(val, (str, bytes)) or len(val) <= MAX_PARAM_ID:
        return None                                 # 其余照 pytest 默认
    import hashlib
    data = val.encode("utf-8", "surrogatepass") if isinstance(val, str) else val
    return f"{argname}-{type(val).__name__}{len(val)}-{hashlib.sha256(data).hexdigest()[:8]}"


@pytest.fixture(autouse=True)
def _default_prompt_protocol(monkeypatch):
    """把测试套件默认钉在**提示式**工具协议（VORTOONE_NATIVE_TOOLS=0）。

    2026-07 起 native_default() 默认**开**（真机对照 dogfood：native 3/3 正确落地 vs 提示式 1/3，
    对 mimo 明显更可靠）。但大量 loop-mechanics 测试用脚本化 LLM 输出**提示式 JSON** 工具调用
    （`{"tool":...}`）——若默认走 native，这些 JSON 不会被当工具调用解析、测试全崩。故此处把套件
    默认钉在提示式，保证确定性、匹配这些 stub。

    需要另一种行为的用例自行覆盖：显式测 native 的传 `native=True` 或 `setenv(...,"1")`；测
    `native_default()` 真实默认的用例先 `delenv`（去掉这里设的 0 → 读到默认开）。
    """
    monkeypatch.setenv("VORTOONE_NATIVE_TOOLS", "0")


@pytest.fixture(autouse=True)
def _state_dir_migration_off(monkeypatch):
    """不搬状态目录（`.vortocode` → `.vortoone`，ADR-018）：只认位置。

    有些用例走 `vc` 入口、`home_state_dir()`，或者起子进程跑 `src`，用的是**真实家目录**与当前目录。
    2026-11-08 跑批次 C 门禁时，套件就把开发机上真实的 `~/.vortocode`、Application Support 和主工作区的
    `.vortocode` 提前搬了。用环境变量关掉，子进程也跟着关；测搬家的用例自己 delenv。
    """
    monkeypatch.setenv("VORTOONE_STATE_DIR_MIGRATION", "off")


@pytest.fixture(autouse=True)
def _usage_ledger_in_tmp(monkeypatch, tmp_path_factory):
    """模型用量台账写到临时目录：测试里的假模型调用不能记进真实的 ~/.vortoone/usage。"""
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path_factory.mktemp("usage")))


@pytest.fixture(autouse=True)
def _default_dev_review_off(monkeypatch):
    """把测试套件默认钉在**关闭** dev_auto 的 PR 前审查段（VORTOONE_DEV_REVIEW=0）。

    生产默认**开**，但审查段会另起 reviewer 子 agent（需 LLM），且给 dev_auto 输出追加审查注记——
    会干扰无关的 dev_auto 单测。审查段有自己的专门测试（test_review.py 直接测 run_gate）。测真实默认
    的用例先 `delenv`（去掉这里设的 0 → 读到默认开）。
    """
    monkeypatch.setenv("VORTOONE_DEV_REVIEW", "0")


@pytest.fixture(autouse=True)
def _explicit_test_sandbox_off(monkeypatch):
    """Unit fixtures execute tiny local commands, so authorize host execution explicitly.

    Production defaults to ``auto`` and unattended generated-code paths fail closed when
    no Seatbelt/bubblewrap backend is available. The sandbox policy and argv construction
    have dedicated tests which delete/override this variable as needed; unrelated unit
    tests should not depend on the CI runner having bubblewrap installed.
    """
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")


@pytest.fixture(autouse=True)
def _hermetic_ambient_credentials(monkeypatch):
    """把套件与**机器自带的凭据/开关**隔开：`.env` 里有什么都不该改变测试结论。

    `scripts/ci-local.sh` 与 CI 都把这四个设成空串，这本身是对的。但**保护来自调用方**，
    而 CLAUDE.md 教人敲的是裸命令 `python -m pytest tests/ -q`——在 `.env` 里配了
    `VORTOONE_API_TOKEN` 的机器上（生产机就是），那条命令会红 55 条，
    报错还长得像代码坏了（`KeyError: 'artifacts'`——其实是 401 的响应体里没有那个键）。

    **空串而不是 delenv，这个区别是要命的**：`load_dotenv(override=False)` 的判据是
    "键在不在 `os.environ` 里"，空串也算在。所以
        `VORTOONE_API_TOKEN=""`  → dotenv 不覆盖 → 真的空
        `env -u VORTOONE_API_TOKEN` → 键没了 → dotenv 从 `.env` 读回来 → 反而有值
    两种"清掉"的写法效果完全相反。2026-09-10 我就是用后者去验生产机，把 55 条环境失败
    误判成回归，查了半天。

    真要这些值的用例自行 `monkeypatch.setenv(...)` 覆盖——与本文件其他夹具同一约定。
    """
    for name in ("OPENAI_API_KEY", "VORTOONE_API_TOKEN",
                 "VORTOONE_ENABLE_SHELL", "VORTOONE_ENABLE_BROWSER", "VORTOONE_IM_BINDINGS_FILE",
                 # 凭据加密：开发机的 .env 里配了主密钥也不该让测试读写密文（测加密的用例自己 setenv）
                 "VORTOONE_MASTER_KEY", "VORTOONE_MASTER_KEY_FILE"):
        monkeypatch.setenv(name, "")


@pytest.fixture(autouse=True)
def _hermetic_user_instructions(monkeypatch, tmp_path_factory):
    """不让机器上真实的 `~/.vortoone/AGENTS.md` 混进被测的系统提示。

    全局指令对所有会话生效，开发者本机若写过它，断言系统提示内容的测试就会随机器变。默认指向
    一个不存在的路径；测它本身的用例自行 `monkeypatch.setattr(project, "USER_INSTRUCTIONS_PATH", …)`。
    """
    from src.agents import project
    monkeypatch.setattr(project, "USER_INSTRUCTIONS_PATH",
                        tmp_path_factory.mktemp("no-user-instructions") / "AGENTS.md")


@pytest.fixture(autouse=True)
def _isolated_channel_ownership(monkeypatch, tmp_path_factory, request):
    import hashlib
    identity = hashlib.sha256(request.node.nodeid.encode()).hexdigest()
    directory = tmp_path_factory.getbasetemp() / "channel-locks" / identity
    monkeypatch.setenv("VORTOONE_IM_LOCK_DIR", str(directory))


@pytest.fixture(autouse=True)
def _no_ambient_plugins(monkeypatch):
    """机器上放了插件凭据（如 ~/.vortoone/connectors/calendar.token）也不该改变测试结论：
    默认一律当作没接插件。测插件的用例自行把 plugin_ready 换回原函数并指向临时 HOME。"""
    import src.plugins
    monkeypatch.setattr(src.plugins, "plugin_ready", lambda name: False)
