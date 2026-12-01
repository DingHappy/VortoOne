"""vc doctor 自检（b3 PR-6）单测——离线：网络检查 mock，逐项级别与汇总退出码。"""

import pytest

pytest.importorskip("aiohttp")

from src.gateway import doctor  # noqa: E402


def test_check_git_in_repo(tmp_path):
    import subprocess
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    # 光有仓库不够——**提交得了吗**才是流水线真正依赖的（2026-07-26 真机：没配身份，
    # doctor 显示绿，任务却在最后一步 commit 挂掉）。所以 ok 的前提是身份也配了。
    for k, v in (("user.name", "t"), ("user.email", "t@t")):
        subprocess.run(["git", "-C", str(tmp_path), "config", k, v], check=True)
    assert doctor._check_git(str(tmp_path)).level == "ok"
    assert doctor._check_git(str(tmp_path / "nowhere")).level in ("warn", "fail")


def test_check_git_flags_missing_commit_identity(tmp_path, monkeypatch):
    """有仓库但没配提交身份 → 必须报出来，不能显示绿。"""
    import subprocess
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")   # 屏蔽开发机的全局身份
    c = doctor._check_git(str(tmp_path))
    assert c.level == "fail"
    assert "user.email" in c.detail


def test_check_api_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234")
    c = doctor._check_api_key()
    assert c.level == "ok" and "1234" in c.detail             # 只露尾 4 位
    assert "sk-test" not in c.detail                          # 不整段泄漏
    monkeypatch.delenv("OPENAI_API_KEY")
    assert doctor._check_api_key().level == "fail"


@pytest.mark.asyncio
async def test_check_serve_down_is_warn_not_fail(monkeypatch):
    monkeypatch.setenv("VORTOONE_SERVE_URL", "http://127.0.0.1:9")   # 必然拒连
    c = await doctor._check_serve()
    assert c.level == "warn" and "回退" in c.detail            # serve 不在只算 warn（attach 会回退）


@pytest.mark.asyncio
async def test_check_relay_no_key_skips(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert (await doctor._check_relay()).level == "warn"


def test_check_permissions(tmp_path):
    assert doctor._check_permissions(str(tmp_path)).level == "ok"     # 没文件 = 默认面
    d = tmp_path / ".vortoone"
    d.mkdir()
    (d / "permissions.yaml").write_text("deny: [run_command]", encoding="utf-8")
    assert doctor._check_permissions(str(tmp_path)).level == "ok"


def test_check_permissions_bad_yaml_is_fail(tmp_path):
    """坏 YAML 必须报 fail（评审 #142：load_permissions 为运行时安全吞错、静默降级成空权限——
    doctor 借它检查等于永远绿；自检要 strict parse，把静默降级暴露出来）。"""
    d = tmp_path / ".vortoone"
    d.mkdir()
    (d / "permissions.yaml").write_text("deny: [unclosed", encoding="utf-8")   # 评审的复现输入
    c = doctor._check_permissions(str(tmp_path))
    assert c.level == "fail" and "降级" in c.detail
    (d / "permissions.yaml").write_text("- 只是个列表\n- 不是映射", encoding="utf-8")
    c2 = doctor._check_permissions(str(tmp_path))
    assert c2.level == "fail" and "结构不对" in c2.detail


def test_check_sandbox_reports_isolated_off_and_unavailable(monkeypatch):
    from src.sandbox import policy as sb
    monkeypatch.delenv("VORTOONE_SANDBOX", raising=False)
    monkeypatch.setattr(sb, "sandbox_backend", lambda: "seatbelt")
    assert doctor._check_sandbox().level == "ok"

    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    assert doctor._check_sandbox().level == "warn"

    monkeypatch.setenv("VORTOONE_SANDBOX", "required")
    monkeypatch.setattr(sb, "sandbox_backend", lambda: "")
    assert doctor._check_sandbox().level == "fail"


def test_check_im_unconfigured_is_warn(monkeypatch):
    for k in ("VORTOONE_TG_TOKEN", "VORTOONE_TG_OWNER_ID",
              "VORTOONE_DD_CLIENT_ID", "VORTOONE_DD_CLIENT_SECRET", "VORTOONE_DD_OWNER_ID"):
        monkeypatch.delenv(k, raising=False)
    c = doctor._check_im()
    assert c.level == "warn" and "可选" in c.detail


def test_summarize_exit_codes():
    ok = doctor.Check("a", "ok", "好")
    warn = doctor.Check("b", "warn", "缺配置")
    fail = doctor.Check("c", "fail", "硬伤")
    text, code = doctor.summarize([ok, warn])
    assert code == 0 and "无硬伤" in text and "1 项待配置" in text   # warn 不算失败
    text2, code2 = doctor.summarize([ok, fail])
    assert code2 == 1 and "1 项硬伤" in text2


@pytest.mark.asyncio
async def test_run_checks_order_stable_and_isolated(tmp_path, monkeypatch):
    """全项齐、顺序稳定；单项炸不拖全体（gh 检查抛异常 → 记 fail、其余照常）。

    新增检查项必须同步这里——这条契约钉的就是"清单与顺序"，加项漏改会红是**设计如此**
    （2026-07-28 加 im-live/schedule-tz、2026-10-17 加 workers、2026-11-08 加 env-names 时都如约红了一次）。
    """
    monkeypatch.setenv("VORTOONE_SERVE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENAI_API_BASE", "http://127.0.0.1:9/v1")   # 中转站也指向死端口（离线）

    def _boom():
        raise RuntimeError("gh 炸了")

    monkeypatch.setattr(doctor, "_check_gh", _boom)
    checks = await doctor.run_checks(str(tmp_path))
    assert [c.name for c in checks] == ["git", "api-key", "relay", "serve",
                                        "sandbox", "permissions", "gh", "im",
                                        "im-live", "schedule-tz", "workers", "env-names",
                                        "host-health"]
    gh = next(c for c in checks if c.name == "gh")
    assert gh.level == "fail" and "检查本身出错" in gh.detail          # 炸的那项记 fail
    assert checks[-1].name == "host-health"                           # 后续项没被拖死


def test_env_names_check_reminds_about_legacy_names(monkeypatch):
    from src import env_compat
    monkeypatch.setattr(env_compat, "_legacy_seen", set())
    assert doctor._check_env_names().level == "ok"
    monkeypatch.setattr(env_compat, "_legacy_seen", {"VORTOCODE_IM", "VORTOCODE_CRON"})
    check = doctor._check_env_names()
    assert check.level == "warn" and "VORTOCODE_CRON" in check.detail and "VORTOONE_" in check.detail
