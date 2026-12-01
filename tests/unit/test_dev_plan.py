"""C1 · dev_auto 计划持久化 + 断点续跑（src/agents/dev_plan.py + build_dev_tools 的 dev_resume）。

不真跑流水线：monkeypatch worktree 层的实现/落分支/验证，聚焦验证
①计划文件 schema 往返 ②write-ahead 时序（崩溃不超前标 landed）③dev_resume 跳过已 landed、
只重跑未完成 ④全 landed 时幂等（只重验集成）⑤手改计划文件后按改后的跑。
"""

from tests.tool_authorization import authorized_tools
import subprocess

import pytest

from src.agents import dev_plan as dp
from src.agents import main_agent as ma


# --------------------------------------------------------------------- 纯数据：schema 往返 / 落盘
def test_devplan_roundtrip(tmp_path):
    plan = dp.DevPlan.new("大任务", "vorto/auto-x", "main", test_sel="tests/", want_pr=True)
    plan.blocks.append(dp.Block(id="ind-0", kind="independent", desc="做甲"))
    plan.blocks.append(dp.Block(id="d1", kind="dependent", desc="做乙", title="乙", deps=["ind-0"]))
    plan.satisfied_ids = ["ind-0"]
    assert dp.save_plan(str(tmp_path), plan) is True

    got = dp.load_plan(str(tmp_path), plan.plan_id)
    assert got is not None
    assert got.task == "大任务" and got.branch == "vorto/auto-x" and got.want_pr is True
    assert [b.id for b in got.blocks] == ["ind-0", "d1"]
    assert got.block("d1").deps == ["ind-0"] and got.block("d1").title == "乙"
    assert got.updated                                    # 落盘刷新了时间戳


def test_load_plan_missing_and_bad(tmp_path):
    assert dp.load_plan(str(tmp_path), "nope") is None
    p = tmp_path / ".vortoone" / "dev_plans" / "broken.json"
    p.parent.mkdir(parents=True)
    p.write_text("{not json", encoding="utf-8")
    assert dp.load_plan(str(tmp_path), "broken") is None


def test_plan_id_sanitized_against_traversal(tmp_path):
    plan = dp.DevPlan.new("t", "b", "main", plan_id="../../etc/passwd")
    assert dp.save_plan(str(tmp_path), plan) is True
    # 清洗后落在 dev_plans 目录内，不逃逸
    files = list((tmp_path / ".vortoone" / "dev_plans").glob("*.json"))
    assert files and all(f.parent.name == "dev_plans" for f in files)


def test_from_dict_tolerates_unknown_keys(tmp_path):
    d = {"plan_id": "p1", "task": "t", "branch": "b", "base": "main",
         "blocks": [{"id": "x", "kind": "independent", "desc": "d", "future_field": 9}],
         "unknown_top": 1}
    plan = dp.DevPlan.from_dict(d)                         # 向前兼容：多余字段不炸
    assert plan.plan_id == "p1" and plan.blocks[0].id == "x"


def _porcelain(repo):
    return subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                          capture_output=True, text=True).stdout


def test_save_plan_leaves_worktree_clean(tmp_path):
    """save_plan 落 .vortoone/dev_plans/ 后，目标仓库（无自带 .gitignore）git status 仍干净——
    工具生成态经 .vortoone/.gitignore 自忽略，不污染用户工作区（评测 dependency_chain clean=False 根治）。"""
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    git("init", "-q"); git("config", "user.email", "t@t"); git("config", "user.name", "t")
    (tmp_path / "mod.py").write_text("x=1\n", encoding="utf-8")
    git("add", "-A"); git("commit", "-q", "-m", "init")
    assert _porcelain(tmp_path).strip() == ""            # 起点干净

    plan = dp.DevPlan.new("任务", "vorto/auto-x", "main")
    plan.blocks = [dp.Block(id="d1", kind="dependent", desc="做甲")]
    dp.save_plan(str(tmp_path), plan)
    assert (tmp_path / ".vortoone" / "dev_plans").is_dir()      # 计划确实落了盘
    assert (tmp_path / ".vortoone" / ".gitignore").is_file()    # 自忽略清单已放
    assert _porcelain(tmp_path).strip() == ""            # .vortoone/ 生成态对 git status 隐形


def test_state_gitignore_keeps_user_config_versionable(tmp_path):
    """自忽略清单只挡生成态；用户配置（permissions.yaml 等）仍可 git add。"""
    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)
    git("init", "-q"); git("config", "user.email", "t@t"); git("config", "user.name", "t")
    (tmp_path / "mod.py").write_text("x=1\n", encoding="utf-8"); git("add", "-A"); git("commit", "-qm", "init")
    dp.ensure_state_gitignore(str(tmp_path))
    (tmp_path / ".vortoone" / "dev_plans").mkdir(parents=True)
    (tmp_path / ".vortoone" / "dev_plans" / "x.json").write_text("{}", encoding="utf-8")   # 生成态
    (tmp_path / ".vortoone" / "permissions.yaml").write_text("deny: []", encoding="utf-8")  # 用户配置
    git("add", ".vortoone/")
    staged = git("diff", "--cached", "--name-only").stdout
    assert "permissions.yaml" in staged and "dev_plans" not in staged


def test_ensure_state_gitignore_upgrades_legacy_and_keeps_custom(tmp_path):
    """旧版无标记文件缺托管条目 → 追加托管区（老仓库也能收到清单升级，#140 评审）；
    用户自定义行逐字保留。"""
    d = tmp_path / ".vortoone"; d.mkdir()
    (d / ".gitignore").write_text("custom\nworktrees/\n", encoding="utf-8")   # 旧清单：缺新条目
    dp.ensure_state_gitignore(str(tmp_path))
    content = (d / ".gitignore").read_text(encoding="utf-8")
    assert content.startswith("custom\nworktrees/\n")             # 用户自定义逐字保留
    assert "tui_history" in content and "notices.jsonl" in content  # 缺的托管条目补上了
    assert dp._MANAGED_BEGIN in content                           # 已迁到托管区（下次幂等升级）


def test_ensure_state_gitignore_legacy_fully_covered_untouched(tmp_path):
    """旧版无标记文件但托管条目**全齐**（用户可能删过注释/改过顺序）→ 一字不动（grandfather）。"""
    d = tmp_path / ".vortoone"; d.mkdir()
    legacy = "\n".join(["# 我的注释"] + dp._STATE_ENTRIES) + "\n"
    (d / ".gitignore").write_text(legacy, encoding="utf-8")
    dp.ensure_state_gitignore(str(tmp_path))
    assert (d / ".gitignore").read_text(encoding="utf-8") == legacy


def test_ensure_state_gitignore_managed_block_idempotent_upgrade(tmp_path):
    """标记区内容过期 → 原地重写补齐；区外（用户前后自定义）原样保留；再跑一遍零改动（幂等）。"""
    d = tmp_path / ".vortoone"; d.mkdir()
    stale = (f"pre-custom\n{dp._MANAGED_BEGIN}\nworktrees/\n{dp._MANAGED_END}\npost-custom\n")
    (d / ".gitignore").write_text(stale, encoding="utf-8")
    dp.ensure_state_gitignore(str(tmp_path))
    content = (d / ".gitignore").read_text(encoding="utf-8")
    assert content.startswith("pre-custom\n") and content.rstrip().endswith("post-custom")
    assert "tui_history" in content and "notices.jsonl" in content
    dp.ensure_state_gitignore(str(tmp_path))                      # 幂等：第二遍无变化
    assert (d / ".gitignore").read_text(encoding="utf-8") == content


def test_list_plans_sorted(tmp_path):
    a = dp.DevPlan.new("任务A", "vorto/a", "main")
    dp.save_plan(str(tmp_path), a)
    b = dp.DevPlan.new("任务B", "vorto/b", "main")
    dp.save_plan(str(tmp_path), b)
    listed = dp.list_plans(str(tmp_path))
    assert {p["plan_id"] for p in listed} == {a.plan_id, b.plan_id}
    assert all("summary" in p and "status" in p for p in listed)


def test_format_plan_list_and_detail(tmp_path):
    plan = dp.DevPlan.new("实现任务面板", "vorto/tasks", "main", plan_id="task-panel")
    plan.blocks = [
        dp.Block(id="ind-0", kind="independent", desc="已完成块", status="landed"),
        dp.Block(id="dep-1", kind="dependent", desc="待续跑块", title="续跑块", status="failed",
                 deps=["ind-0"], attempts=2, note="测试失败"),
    ]
    plan.integration = {"ok": False, "cmd": "pytest"}
    dp.save_plan(str(tmp_path), plan)
    plans = dp.list_plans(str(tmp_path))

    listed = dp.format_plan_list(plans)
    detail = dp.format_plan_detail(dp.load_plan(str(tmp_path), "task-panel"))

    assert "task-panel" in listed
    assert "vorto/tasks" in listed
    assert "Dev 计划详情: task-panel" in detail
    assert "进度 1/2 landed" in detail
    assert "dep-1 [dependent] failed deps=ind-0 attempts=2" in detail
    assert "dev_resume(plan_id=task-panel)" in detail


# --------------------------------------------------------------------- 编排：write-ahead + resume
def _init_repo(tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "f.txt").write_text("x\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "init")


class _Sub:
    def __init__(self, sid, title="", deps=None):
        self.id = sid
        self.title = title
        self.description = title or sid
        self.dependencies = deps or []
        self.acceptance_criteria = []


def _dev_tools(tmp_path, on_progress=None):
    return {t.name: t for t in authorized_tools(ma.build_dev_tools(str(tmp_path), on_progress=on_progress), human=False)}


# ---------------------------------------------------------------- 无改动时要说清为什么
# ---------------------------------------------------------------- 失败原因要按真实死因分流
# ---------------------------------------------------------------- 异常类型不能丢
@pytest.mark.parametrize("exc,want", [
    (KeyError("descriptions"), "KeyError"),
    (TimeoutError(), "TimeoutError"),          # str(e) 是空串——只写 {e} 等于什么都没说
    (ValueError("坏 JSON"), "ValueError"),
    (RuntimeError("502 Bad Gateway"), "502"),
])
def test_exc_text_keeps_the_type(exc, want):
    """用户可见的失败文案必须带**异常类型**——断的是生产函数，不是在测试里重算一遍。

    KeyError 的 str(e) 只是 `'descriptions'`，TimeoutError 的干脆是空串。只写 {e} 的话，
    人看到的是「(任务分解出错: 'descriptions')」甚至「(出错: )」，无从下手。
    """
    from src.agents.main_agent import _exc_text

    text = _exc_text(exc)
    assert want in text
    assert text and not text.endswith(":"), f"渲染出空壳: {text!r}"


# ---------------------------------------------------------------- 纯验证子任务要被滤掉
