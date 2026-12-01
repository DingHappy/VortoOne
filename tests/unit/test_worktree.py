"""隔离实现地基：git worktree 生命周期 + 根限定写工具（src/agents/worktree.py, build_write_tools）。

用真实的临时 git 仓库验证：改动只落在一次性 worktree、产出 diff、无论成败都清理。
"""

from tests.tool_authorization import authorized_tools
import subprocess

import pytest

from src.agents import taint, worktree
from src.agents.main_agent import build_write_tools


def _init_repo(path):
    def git(*a):
        subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (path / "a.txt").write_text("hello\n")
    git("add", "-A")
    git("commit", "-q", "-m", "init")


@pytest.mark.asyncio
async def test_parallel_in_worktree_no_git_race(tmp_path):
    """#18：多个 in_worktree 经 asyncio.gather 真并发（git 操作丢线程 + 全局锁）——
    各自 diff 正确、互不串扰、主工作区干净、无残留 worktree（防共享 .git 竞争 / 事件循环冻结）。"""
    import asyncio
    _init_repo(tmp_path)

    def _mk(i):
        async def work(wt):
            (wt / f"f{i}.py").write_text(f"V = {i}\n")       # 每路各写一个独立文件
            await asyncio.sleep(0)                            # 让出，逼真交错调度
            return i
        return work

    results = await asyncio.gather(*[
        worktree.in_worktree(str(tmp_path), f"wt-par-{i}", _mk(i)) for i in range(6)])

    for i, (diff, res) in enumerate(results):
        assert res == i
        assert f"f{i}.py" in diff and f"V = {i}" in diff     # 各路只含自己的改动，无串扰
        assert all(f"f{j}.py" not in diff for j in range(6) if j != i)
    # 主工作区未被碰、所有 worktree 都清理干净
    assert not any((tmp_path / f"f{i}.py").exists() for i in range(6))
    wdir = tmp_path / ".vortoone" / "worktrees"
    assert not wdir.exists() or not any(wdir.iterdir())
    # 主仓库 git 状态干净（无残留登记/锁）
    st = subprocess.run(["git", "-C", str(tmp_path), "status", "--porcelain"],
                        capture_output=True, text=True)
    assert st.stdout.strip() == ""


@pytest.mark.asyncio
async def test_in_worktree_isolates_and_collects_diff(tmp_path):
    _init_repo(tmp_path)

    async def work(wt):
        (wt / "new.py").write_text("print('hi')\n")        # 新文件
        (wt / "a.txt").write_text("changed\n")              # 改已有
        return "done"

    diff, result = await worktree.in_worktree(str(tmp_path), "wt-test", work)
    assert result == "done"
    assert "new.py" in diff and "print('hi')" in diff       # 新文件进 diff
    assert "changed" in diff                                 # 改动进 diff
    # 隔离：主工作区没被碰
    assert (tmp_path / "a.txt").read_text() == "hello\n"
    assert not (tmp_path / "new.py").exists()
    # worktree 已清理
    assert not (tmp_path / ".vortoone" / "worktrees" / "wt-test").exists()


@pytest.mark.asyncio
async def test_collect_diff_excludes_build_artifacts_and_lands(tmp_path):
    # 回归（真实历练发现的 bug）：目标仓库**没有 .gitignore** 时，隔离自测生成的
    # __pycache__/*.pyc 会随 git add -A 进 diff，落分支的 git apply 栽在二进制补丁上。
    # collect_diff 须兜底排除这些噪音，diff 干净、能正常落分支。
    _init_repo(tmp_path)                                     # _init_repo 不建 .gitignore

    async def work(wt):
        (wt / "mod.py").write_text("def f():\n    return 1\n")   # 真实源码改动
        cache = wt / "__pycache__"
        cache.mkdir()
        (cache / "mod.cpython-311.pyc").write_bytes(b"\x00\x01\x02BIN\xff")  # 自测产物（二进制）
        (wt / "sub").mkdir()
        (wt / "sub" / "__pycache__").mkdir()
        (wt / "sub" / "__pycache__" / "x.pyc").write_bytes(b"\xfe\xednested")  # 嵌套也得挡
        (wt / "top.pyc").write_bytes(b"\x00\xfftop")             # 顶层 .pyc
        return None

    diff, _ = await worktree.in_worktree(str(tmp_path), "wt-artifact", work)
    assert "mod.py" in diff and "return 1" in diff              # 源码改动进 diff
    assert "__pycache__" not in diff and ".pyc" not in diff     # 构建噪音被挡在 diff 外
    # 关键：含二进制噪音本会让 git apply 失败；排除后落分支必须成功（绿了能交付）
    res = worktree.apply_diff_to_branch(str(tmp_path), "vorto/artifact", diff, "add mod")
    assert res["ok"] is True, res.get("error")
    tree = subprocess.run(["git", "-C", str(tmp_path), "ls-tree", "-r", "--name-only", "vorto/artifact"],
                          capture_output=True, text=True).stdout
    assert "mod.py" in tree and ".pyc" not in tree             # 分支里有源码、无 .pyc


@pytest.mark.asyncio
async def test_in_worktree_cleans_up_on_error(tmp_path):
    _init_repo(tmp_path)

    async def boom(wt):
        (wt / "x.py").write_text("x")
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError):
        await worktree.in_worktree(str(tmp_path), "wt-err", boom)
    assert not (tmp_path / ".vortoone" / "worktrees" / "wt-err").exists()   # 出错也清理


@pytest.mark.asyncio
async def test_run_isolated_task_with_injected_agent(tmp_path):
    _init_repo(tmp_path)

    class FakeAgent:
        def __init__(self, root):
            self.root = root

        async def run_turn(self, desc, mode, emit):
            from pathlib import Path
            taint.reset_taint()  # mirror MainAgent.run_turn's child-turn reset
            (Path(self.root) / "impl.py").write_text("# " + desc + "\n")
            return "实现完成"

    taint.mark_tainted()
    diff, conclusion, ver = await worktree.run_isolated_task(
        str(tmp_path), "wt-run", "加个模块", lambda root: FakeAgent(root))
    assert taint.is_tainted() is True
    taint.reset_taint()
    assert conclusion == "实现完成"
    assert "impl.py" in diff and "加个模块" in diff
    assert ver is None                                      # 没给 test_cmd → 不验证
    assert not (tmp_path / "impl.py").exists()              # 主工作区干净


@pytest.mark.asyncio
async def test_build_write_tools_edit_write_and_escape_guard(tmp_path):
    (tmp_path / "f.py").write_text("a=1\n")
    tools = {t.name: t for t in authorized_tools(build_write_tools(str(tmp_path)), human=False)}

    await tools["edit_file"].handler({"path": "f.py", "old": "a=1", "new": "a=2"})
    assert (tmp_path / "f.py").read_text() == "a=2\n"

    await tools["write_file"].handler({"path": "sub/new.py", "content": "x\n"})
    assert (tmp_path / "sub" / "new.py").read_text() == "x\n"

    r = await tools["write_file"].handler({"path": "../escape.py", "content": "x"})
    assert "越界" in r and not (tmp_path.parent / "escape.py").exists()   # 不写出 root 之外

    assert all(t.read_only is False for t in authorized_tools(build_write_tools(str(tmp_path)), human=False))   # 是写工具


@pytest.mark.asyncio
async def test_edit_file_replace_all_and_uniqueness(tmp_path):
    (tmp_path / "f.py").write_text("x = OLD\ny = OLD\nz = OLD\n", encoding="utf-8")
    edit = {t.name: t for t in authorized_tools(build_write_tools(str(tmp_path)), human=False)}["edit_file"]

    # 默认（不唯一）→ 拒绝、提示可 replace_all，且不改文件
    r = await edit.handler({"path": "f.py", "old": "OLD", "new": "NEW"})
    assert "出现 3 次" in r and "replace_all" in r
    assert (tmp_path / "f.py").read_text(encoding="utf-8").count("OLD") == 3   # 没动

    # replace_all=true → 一次替换全部
    r2 = await edit.handler({"path": "f.py", "old": "OLD", "new": "NEW", "replace_all": True})
    assert "替换 3 处" in r2
    assert (tmp_path / "f.py").read_text(encoding="utf-8") == "x = NEW\ny = NEW\nz = NEW\n"


@pytest.mark.asyncio
async def test_edit_file_replace_all_accepts_string_flag(tmp_path):
    # 提示式协议里 flag 是字符串 "true"（非原生 bool）也要认
    (tmp_path / "g.py").write_text("A\nA\n", encoding="utf-8")
    edit = {t.name: t for t in authorized_tools(build_write_tools(str(tmp_path)), human=False)}["edit_file"]
    r = await edit.handler({"path": "g.py", "old": "A", "new": "B", "replace_all": "true"})
    assert "替换 2 处" in r and (tmp_path / "g.py").read_text(encoding="utf-8") == "B\nB\n"


@pytest.mark.asyncio
async def test_edit_file_unique_still_replaces_one(tmp_path):
    # 唯一时一切照旧：替 1 处（即便没传 replace_all）
    (tmp_path / "h.py").write_text("only=ONE\nkeep=1\n", encoding="utf-8")
    edit = {t.name: t for t in authorized_tools(build_write_tools(str(tmp_path)), human=False)}["edit_file"]
    r = await edit.handler({"path": "h.py", "old": "ONE", "new": "TWO"})
    assert "替换 1 处" in r and (tmp_path / "h.py").read_text(encoding="utf-8") == "only=TWO\nkeep=1\n"


@pytest.mark.asyncio
async def test_run_isolated_task_with_real_main_agent(monkeypatch, tmp_path):
    # 真集成：真 MainAgent（只读+写工具）+ 假 LLM，在隔离 worktree 里写文件 → 产出 diff、清理
    import src.llm.client as llmmod
    from src.agents.main_agent import MainAgent, build_read_tools, build_write_tools
    _init_repo(tmp_path)

    class FakeLLM:
        def __init__(self, *a, **k):
            self.n = 0

        async def chat(self, messages, **k):
            self.n += 1
            if self.n == 1:                       # 第一步：写个文件
                return {"content": '{"tool":"write_file","args":{"path":"hello.py","content":"print(1)\\n"}}'}
            return {"content": "加了 hello.py。"}  # 第二步：收口

    monkeypatch.setattr(llmmod, "LLMClient", FakeLLM)

    def _build(wt):
        return MainAgent(build_read_tools(wt) + authorized_tools(build_write_tools(wt), human=False), max_steps=6)

    diff, conclusion, ver = await worktree.run_isolated_task(str(tmp_path), "wt-real", "加 hello.py", _build)
    assert "hello.py" in diff and "print(1)" in diff      # 子 agent 的写改动进了 diff
    assert "加了 hello.py" in conclusion
    assert not (tmp_path / "hello.py").exists()            # 主工作区干净


@pytest.mark.asyncio
async def test_apply_diff_to_branch_creates_branch_without_touching_main(tmp_path):
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)

    cur = git("branch", "--show-current").stdout.strip()

    async def work(wt):
        (wt / "feat.py").write_text("x = 1\n")
        return None
    diff, _ = await worktree.in_worktree(str(tmp_path), "wt-diff", work)

    res = worktree.apply_diff_to_branch(str(tmp_path), "vorto/feat-x", diff, "add feat")
    assert res["ok"] is True and res["branch"] == "vorto/feat-x"
    assert "feat.py" in git("ls-tree", "-r", "--name-only", "vorto/feat-x").stdout   # 分支里有新文件
    assert not (tmp_path / "feat.py").exists()                                        # 主工作区没被碰
    assert git("branch", "--show-current").stdout.strip() == cur                      # 当前分支没切走
    wt_dir = tmp_path / ".vortoone" / "worktrees"
    assert not wt_dir.exists() or not any(wt_dir.iterdir())                           # 临时 worktree 已清


def test_apply_diff_to_branch_bad_diff_cleans_up(tmp_path):
    _init_repo(tmp_path)
    res = worktree.apply_diff_to_branch(str(tmp_path), "vorto/bad", "这不是合法 diff\n", "x")
    assert res["ok"] is False and "apply" in res["error"]
    branches = subprocess.run(["git", "-C", str(tmp_path), "branch", "--list", "vorto/bad"],
                              capture_output=True, text=True).stdout
    assert "vorto/bad" not in branches                                                # 残留空分支被删


@pytest.mark.asyncio
async def test_apply_diffs_to_branch_multiple_independent(tmp_path):
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)

    async def w1(wt):
        (wt / "f1.py").write_text("a = 1\n")

    async def w2(wt):
        (wt / "f2.py").write_text("b = 2\n")
    d1, _ = await worktree.in_worktree(str(tmp_path), "wt-1", w1)
    d2, _ = await worktree.in_worktree(str(tmp_path), "wt-2", w2)

    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/multi", [(d1, "add f1"), (d2, "add f2")])
    assert res["ok"] and len(res["applied"]) == 2 and not res["failed"]
    tree = git("ls-tree", "-r", "--name-only", "vorto/multi").stdout
    assert "f1.py" in tree and "f2.py" in tree                          # 两块都进了分支
    log = git("log", "--oneline", "vorto/multi").stdout
    assert "add f1" in log and "add f2" in log                          # 各自一个提交
    assert not (tmp_path / "f1.py").exists()                            # 主工作区没被碰


@pytest.mark.asyncio
async def test_apply_diffs_partial_failure_keeps_good_ones(tmp_path):
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)

    async def wg(wt):
        (wt / "g.py").write_text("ok\n")
    good, _ = await worktree.in_worktree(str(tmp_path), "wt-g", wg)

    res = worktree.apply_diffs_to_branch(
        str(tmp_path), "vorto/partial", [(good, "good"), ("这不是 diff\n", "bad")])
    assert "good" in res["applied"] and len(res["failed"]) == 1         # 好的进了、坏的记账跳过
    assert res["ok"] is True                                            # 有成功的就算 ok
    assert "g.py" in git("ls-tree", "-r", "--name-only", "vorto/partial").stdout


@pytest.mark.asyncio
async def test_apply_diffs_3way_recovers_context_conflict(tmp_path):
    # 两块改同一文件的不同位置，但后一块的 diff 上下文被前一块改过 → 直 apply 会被拒、3way 救回
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)
    (tmp_path / "m.py").write_text("a\nb\nc\nd\ne\nf\ng\n")
    git("add", "-A"); git("commit", "-q", "-m", "add m")

    async def w1(wt):
        (wt / "m.py").write_text("a\nb\nC_CHANGED\nd\ne\nf\ng\n")    # 改中间的 c

    async def w2(wt):
        (wt / "m.py").write_text("A_CHANGED\nb\nc\nd\ne\nf\ng\n")    # 改顶部 a（hunk 上下文含 b,c,d）
    d1, _ = await worktree.in_worktree(str(tmp_path), "wt-c1", w1)
    d2, _ = await worktree.in_worktree(str(tmp_path), "wt-c2", w2)

    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/3way", [(d1, "chg c"), (d2, "chg a")])
    assert len(res["applied"]) == 2 and not res["failed"]            # 3way 把第二块也合上了
    content = git("show", "vorto/3way:m.py").stdout
    assert "A_CHANGED" in content and "C_CHANGED" in content         # 两处改动都在
    assert "<<<<<<<" not in content                                  # 没有冲突 marker


@pytest.mark.asyncio
async def test_apply_diffs_integration_pass(tmp_path):
    # 各块干净落分支后，在集成分支上再跑一遍测试 → 全绿 → integration.ok True
    import sys
    _init_repo(tmp_path)
    (tmp_path / "n.py").write_text("V = 1\n")
    (tmp_path / "test_n.py").write_text("from n import V\ndef test_v(): assert V >= 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "base"], check=True, capture_output=True)

    async def w(wt):
        (wt / "n.py").write_text("V = 2\n")                 # 改后仍满足 V>=1
    d, _ = await worktree.in_worktree(str(tmp_path), "wt-n", w)

    test_cmd = [sys.executable, "-m", "pytest", "-q", "test_n.py"]
    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/integ-ok", [(d, "bump V")], test_cmd)
    assert res["applied"] == ["bump V"]
    assert res["integration"] is not None and res["integration"]["ok"] is True   # 集成测试通过


@pytest.mark.asyncio
async def test_apply_diffs_integration_fail_keeps_branch(tmp_path):
    # 两块改不同文件、各自干净 apply，但合到一起破坏了共用测试（单独绿、合起来红）→ integration.ok False、分支保留
    import sys
    _init_repo(tmp_path)
    (tmp_path / "a.py").write_text("A = 1\n")
    (tmp_path / "b.py").write_text("B = 1\n")
    # 共用测试：A+B 不得超过 3；各自 +1 后单独都 ≤3，合起来 =4 越界
    (tmp_path / "test_ab.py").write_text(
        "from a import A\nfrom b import B\ndef test_sum(): assert A + B <= 3\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "base"], check=True, capture_output=True)

    async def wa(wt):
        (wt / "a.py").write_text("A = 2\n")                 # 只改 a.py：单独 A+B=3 ≤3
    async def wb(wt):
        (wt / "b.py").write_text("B = 2\n")                 # 只改 b.py：单独 A+B=3 ≤3
    da, _ = await worktree.in_worktree(str(tmp_path), "wt-a", wa)
    db, _ = await worktree.in_worktree(str(tmp_path), "wt-b", wb)

    test_cmd = [sys.executable, "-m", "pytest", "-q", "test_ab.py"]
    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/integ-bad", [(da, "A"), (db, "B")], test_cmd)
    assert len(res["applied"]) == 2                          # 改不同文件 → 两块都干净 apply
    # 但合起来 A+B=4 >3 → 集成测试红（单独绿、合起来红，这正是要抓的）
    assert res["integration"] is not None and res["integration"]["ok"] is False
    assert "test_ab" in res["integration"]["output"] or "fail" in res["integration"]["output"].lower()
    # 红了不删分支：保留待修
    branches = subprocess.run(["git", "-C", str(tmp_path), "branch", "--list", "vorto/integ-bad"],
                              capture_output=True, text=True).stdout
    assert "vorto/integ-bad" in branches


@pytest.mark.asyncio
async def test_apply_diffs_no_test_cmd_integration_none(tmp_path):
    # 不给 test_cmd → integration 为 None（向后兼容，老调用方不变）
    _init_repo(tmp_path)

    async def w(wt):
        (wt / "z.py").write_text("z = 1\n")
    d, _ = await worktree.in_worktree(str(tmp_path), "wt-z", w)
    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/nointeg", [(d, "add z")])
    assert res["applied"] == ["add z"] and res["integration"] is None


@pytest.mark.asyncio
async def test_apply_diffs_true_conflict_skipped_no_markers(tmp_path):
    # 两块改同一行 = 真冲突：第二块跳过、记账；分支里只留第一块，绝不提交冲突 marker
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)
    (tmp_path / "m.py").write_text("a\nb\nc\nd\ne\n")
    git("add", "-A"); git("commit", "-q", "-m", "add m")

    async def w1(wt):
        (wt / "m.py").write_text("a\nb\nC1\nd\ne\n")

    async def w2(wt):
        (wt / "m.py").write_text("a\nb\nC2\nd\ne\n")
    d1, _ = await worktree.in_worktree(str(tmp_path), "wt-t1", w1)
    d2, _ = await worktree.in_worktree(str(tmp_path), "wt-t2", w2)

    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/conflict", [(d1, "c1"), (d2, "c2")])
    assert "c1" in res["applied"] and len(res["failed"]) == 1        # 真冲突 → 第二块跳过
    content = git("show", "vorto/conflict:m.py").stdout
    assert "C1" in content and "C2" not in content and "<<<<<<<" not in content  # 第一块在、无 marker
    # reset 干净：只多了一个提交（init + add m + c1 = 3），失败块没留半成品提交
    assert len(git("log", "--oneline", "vorto/conflict").stdout.strip().splitlines()) == 3


# ---- dev_auto 依赖接力：worktree 新原语（真实 git）----

@pytest.mark.asyncio
async def test_ensure_branch_creates_at_head_idempotent(tmp_path):
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)
    worktree.ensure_branch(str(tmp_path), "vorto/base")
    assert "vorto/base" in git("branch", "--list", "vorto/base").stdout
    assert git("rev-parse", "vorto/base").stdout.strip() == git("rev-parse", "HEAD").stdout.strip()
    worktree.ensure_branch(str(tmp_path), "vorto/base")             # 再来一次：幂等不报错
    assert "vorto/base" in git("branch", "--list", "vorto/base").stdout


@pytest.mark.asyncio
async def test_run_dependent_on_branch_green_commits_and_advances_tip(tmp_path):
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)
    worktree.ensure_branch(str(tmp_path), "vorto/dep")
    before = git("rev-parse", "vorto/dep").stdout.strip()

    class FakeAgent:
        def __init__(self, root):
            self.root = root

        async def run_turn(self, desc, mode, emit):
            from pathlib import Path
            (Path(self.root) / "dep.py").write_text("v = 1\n")
            return "做了"

    r = await worktree.run_dependent_on_branch(
        str(tmp_path), "wt-dep", "vorto/dep", "加 dep", lambda root: FakeAgent(root),
        "dep commit", test_cmd=None)
    assert r["ok"] is True
    assert git("rev-parse", "vorto/dep").stdout.strip() != before    # tip 推进
    assert "dep.py" in git("ls-tree", "-r", "--name-only", "vorto/dep").stdout
    assert "dep commit" in git("log", "--oneline", "vorto/dep").stdout
    assert not (tmp_path / "dep.py").exists()                        # 主工作区没碰
    assert not (tmp_path / ".vortoone" / "worktrees" / "wt-dep").exists()   # worktree 清理


@pytest.mark.asyncio
async def test_run_dependent_on_branch_red_does_not_commit(tmp_path):
    import sys
    _init_repo(tmp_path)

    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True)
    (tmp_path / "test_fail.py").write_text("def test_x():\n    assert False\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "failing test"],
                   check=True, capture_output=True)
    worktree.ensure_branch(str(tmp_path), "vorto/depred")
    before = git("rev-parse", "vorto/depred").stdout.strip()

    class FakeAgent:
        def __init__(self, root):
            self.root = root

        async def run_turn(self, desc, mode, emit):
            from pathlib import Path
            (Path(self.root) / "x.py").write_text("y = 1\n")
            return "做了"

    test_cmd = [sys.executable, "-m", "pytest", "-q", "test_fail.py"]
    r = await worktree.run_dependent_on_branch(
        str(tmp_path), "wt-r", "vorto/depred", "改点东西", lambda root: FakeAgent(root),
        "should not commit", test_cmd)
    assert r["ok"] is False                                          # 自测红
    assert git("rev-parse", "vorto/depred").stdout.strip() == before  # 没提交、tip 不动
    assert "x.py" not in git("ls-tree", "-r", "--name-only", "vorto/depred").stdout


@pytest.mark.asyncio
async def test_verify_branch_runs_tests_and_cleans_up(tmp_path):
    import sys
    _init_repo(tmp_path)

    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    git("add", "-A"); git("commit", "-q", "-m", "add test")
    worktree.ensure_branch(str(tmp_path), "vorto/ver")
    test_cmd = [sys.executable, "-m", "pytest", "-q", "test_ok.py"]
    res = worktree.verify_branch(str(tmp_path), "vorto/ver", test_cmd, "wt-ver")
    assert res["ok"] is True
    assert not (tmp_path / ".vortoone" / "worktrees" / "wt-ver").exists()


# ---- 失败子任务自修复重试 ----

# ---- 流水线进度可观测（on_progress）：长任务边跑边播，免得对着静默 prompt 干等 ----

@pytest.mark.asyncio
async def test_build_test_tool_lets_subagent_self_check(tmp_path):
    import sys
    from src.agents.main_agent import build_test_tool
    # 给隔离实现子 agent 的受限 run_tests：只跑测试、不是任意 shell
    t = authorized_tools(build_test_tool(str(tmp_path), [sys.executable, "-c", "import sys; sys.exit(0)"]), human=False)
    assert t.name == "run_tests" and t.read_only is True
    assert "通过" in (await t.handler({})).text
    t2 = authorized_tools(build_test_tool(str(tmp_path), [sys.executable, "-c", "import sys; sys.stderr.write('BOOM'); sys.exit(1)"]), human=False)
    out = (await t2.handler({})).text
    assert "未过" in out and "BOOM" in out                     # 失败带输出，子 agent 据此改


def test_run_tests_pass_and_fail(tmp_path):
    import sys
    from src.agents.worktree import run_tests
    ok = run_tests(tmp_path, [sys.executable, "-c", "print('hi')"])
    assert ok["ok"] is True and ok["sandbox"]["policy"] == "off"
    r = run_tests(tmp_path, [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(1)"])
    assert r["ok"] is False and "boom" in r["output"]


def test_run_tests_unattended_fails_closed_without_backend(tmp_path, monkeypatch):
    import sys
    from src.sandbox import policy as sb
    from src.agents.worktree import run_tests
    marker = tmp_path / "must-not-exist"
    monkeypatch.delenv("VORTOONE_SANDBOX", raising=False)
    monkeypatch.setattr(sb, "sandbox_backend", lambda: "")

    result = run_tests(
        tmp_path, [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"])
    assert not result["ok"] and "无人值守" in result["output"]
    assert not marker.exists()


@pytest.mark.asyncio
async def test_run_isolated_task_verifies_in_worktree(tmp_path):
    import sys
    _init_repo(tmp_path)

    class WriteAgent:
        def __init__(self, root):
            self.root = root

        async def run_turn(self, desc, mode, emit):
            from pathlib import Path
            (Path(self.root) / "m.py").write_text("ok\n")
            return "done"

    # 测试通过 → ok True
    _d, _c, ver = await worktree.run_isolated_task(
        str(tmp_path), "wt-vp", "x", lambda r: WriteAgent(r),
        test_cmd=[sys.executable, "-c", "import sys; sys.exit(0)"])
    assert ver and ver["ok"] is True
    # 测试失败 → ok False + 失败输出（供 agent 据此重试）
    _d, _c, ver2 = await worktree.run_isolated_task(
        str(tmp_path), "wt-vf", "x", lambda r: WriteAgent(r),
        test_cmd=[sys.executable, "-c", "import sys; sys.stderr.write('XFAIL'); sys.exit(1)"])
    assert ver2["ok"] is False and "XFAIL" in ver2["output"]


# —— 基线对比：改动前就红的测试不算这次改动的错（真机 2026-10-11：一个与改动无关的测试红，整单判失败）——

def _baseline_repo(tmp_path):
    import sys
    _init_repo(tmp_path)

    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    (tmp_path / "test_old.py").write_text("def test_old():\n    assert False, 'red on main already'\n")
    (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    git("add", "-A"); git("commit", "-q", "-m", "main with a red test")
    base = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    git("checkout", "-q", "-b", "vorto/x")
    return git, base, [sys.executable, "-m", "pytest", "-q"]


def test_preexisting_failure_does_not_fail_the_change(tmp_path):
    git, base, cmd = _baseline_repo(tmp_path)
    (tmp_path / "test_new.py").write_text("def test_new():\n    assert 1 + 1 == 2\n")
    git("add", "-A"); git("commit", "-q", "-m", "change")
    git("checkout", "-q", base)
    res = worktree.verify_branch(str(tmp_path), "vorto/x", cmd, "wt-base-1", base=base)
    assert res["ok"] is True
    assert res["baseline"]["preexisting"] == ["test_old.py::test_old"] and res["baseline"]["new"] == []
    assert "test_old.py::test_old" in worktree.baseline_note(res)
    assert not list((tmp_path / ".vortoone" / "worktrees").glob("*"))      # 基线 worktree 也清干净


def test_new_failure_still_fails_alongside_preexisting(tmp_path):
    git, base, cmd = _baseline_repo(tmp_path)
    (tmp_path / "test_new.py").write_text("def test_new():\n    assert False\n")
    git("add", "-A"); git("commit", "-q", "-m", "change")
    git("checkout", "-q", base)
    res = worktree.verify_branch(str(tmp_path), "vorto/x", cmd, "wt-base-2", base=base)
    assert res["ok"] is False
    assert res["baseline"]["new"] == ["test_new.py::test_new"]
    assert res["baseline"]["preexisting"] == ["test_old.py::test_old"]


def test_breaking_a_green_test_is_not_excused(tmp_path):
    git, base, cmd = _baseline_repo(tmp_path)
    (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert False\n")
    (tmp_path / "test_old.py").write_text("def test_old():\n    assert True\n")
    git("add", "-A"); git("commit", "-q", "-m", "break ok, fix old")
    git("checkout", "-q", base)
    res = worktree.verify_branch(str(tmp_path), "vorto/x", cmd, "wt-base-3", base=base)
    assert res["ok"] is False and "baseline" not in res
    assert worktree.baseline_note(res) == ""


def test_failed_test_ids_reads_the_pytest_summary():
    output = ("....F\n=== short test summary info ===\n"
              "FAILED tests/unit/test_a.py::test_x - AssertionError: boom\n"
              "ERROR tests/unit/test_b.py::test_y\nFAILED tests/unit/test_a.py::test_x - again\n"
              "1 failed, 1 error in 0.1s\n")
    assert worktree.failed_test_ids(output) == ["tests/unit/test_a.py::test_x", "tests/unit/test_b.py::test_y"]


# —— .worktreeinclude：被 gitignore 的本地配置要显式声明才带进 worktree ——

def _config_repo(tmp_path):
    import sys
    _init_repo(tmp_path)

    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text(".env\n.vortocode/\nbuild/\n")
    (tmp_path / "test_cfg.py").write_text(
        "from pathlib import Path\n\ndef test_cfg():\n    assert Path('.env').read_text().strip() == 'MODE=local'\n")
    git("add", "-A"); git("commit", "-q", "-m", "needs local .env")
    (tmp_path / ".env").write_text("MODE=local\n")
    worktree.ensure_branch(str(tmp_path), "vorto/cfg")
    return git, [sys.executable, "-m", "pytest", "-q", "test_cfg.py"]


def test_ignored_local_config_reaches_tests_only_when_declared(tmp_path):
    _git_, cmd = _config_repo(tmp_path)
    assert worktree.verify_branch(str(tmp_path), "vorto/cfg", cmd, "wt-cfg-1")["ok"] is False
    (tmp_path / ".worktreeinclude").write_text("# 本地配置\n.env\n")
    assert worktree.verify_branch(str(tmp_path), "vorto/cfg", cmd, "wt-cfg-2")["ok"] is True


def test_only_ignored_files_outside_state_dirs_are_selected(tmp_path):
    _config_repo(tmp_path)
    (tmp_path / "notes.txt").write_text("untracked but not ignored\n")           # 会混进 diff：不带
    (tmp_path / ".vortoone" / "worktrees" / "other").mkdir(parents=True)
    (tmp_path / ".vortoone" / "worktrees" / "other" / "x.py").write_text("x\n")   # 别的 worktree：不带
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "out.bin").write_text("artifact\n")
    (tmp_path / ".worktreeinclude").write_text("*\n")
    assert sorted(worktree.local_includes(str(tmp_path))) == [".env", "build/out.bin"]


def test_included_files_are_never_committed_and_secrets_are_named(tmp_path):
    _config_repo(tmp_path)
    (tmp_path / ".worktreeinclude").write_text(".env\n")
    diff = "diff --git a/b.py b/b.py\nnew file mode 100644\n--- /dev/null\n+++ b/b.py\n@@ -0,0 +1 @@\n+B = 1\n"
    res = worktree.apply_diffs_to_branch(str(tmp_path), "vorto/inc", [(diff, "add b")])
    assert res["ok"]
    files = subprocess.run(["git", "-C", str(tmp_path), "ls-tree", "-r", "--name-only", "vorto/inc"],
                           capture_output=True, text=True).stdout.split()
    assert "b.py" in files and ".env" not in files
    note = worktree.included_note([".env", "config/app.yaml"])
    assert ".env 疑似含密钥" in note and "config/app.yaml" in note
    assert worktree.included_note([]) == ""
