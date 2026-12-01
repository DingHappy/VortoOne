#!/usr/bin/env bash
# 本地门禁——CI 停用期间的等价替身，跑的是和 .github/workflows/ci.yml 一样的三道关。
#
# 为什么需要它：2026-07-12 起 GitHub Actions 因私有仓库免费额度耗尽而无法启动 job，
# 工作流已 `gh workflow disable CI` 暂停。**关掉 CI 而不给替代品，等于没有门禁**——
# 合并前在本地跑这个，至少保证进 main 的东西过了同样的检查。
#
#   ./scripts/ci-local.sh            # 全跑（含 desktop 脚本与 frontend 段，默认）
#   ./scripts/ci-local.sh quick      # 跳过 integration/live、desktop 与 frontend，快一半
#   SKIP_DESKTOP=1 ./scripts/ci-local.sh   # 跳过 desktop/ 打包发版脚本单测（逃生口）
#   SKIP_FRONTEND=1 ./scripts/ci-local.sh  # 跳过 frontend/（含 desktop-dev）段（逃生口）
#   ./scripts/ci-local.sh changed    # 按本分支改动挑关：只改 desktop/ 或 frontend/ 不跑 python 段，反之亦然
#
# 自建 runner 就绪后（装机见 docs/OPS.md）：
#   设仓库变量 CI_RUNNER=self-hosted → gh workflow enable CI → 手动 workflow_dispatch 验一次
# 那之后这个脚本仍然有用（推之前先自查，省一轮往返）。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2

MODE="${1:-full}"
FAILED=()
SKIPPED=()

# changed 模式：相对 main 的合并基点（含未提交改动）判断改了哪一侧。判不出来就全跑——
# 宁可多跑，不可漏跑。desktop/runtime_entry.py 与 local_resident_config.py 归 python 侧：测试在 pytest 里。
RUN_PY=1
RUN_DESKTOP=1
RUN_FRONTEND=1
if [ "$MODE" = "changed" ]; then
  _base="$(git merge-base HEAD main 2>/dev/null || git merge-base HEAD origin/main 2>/dev/null)"
  if [ -n "$_base" ]; then
    _changed="$( { git diff --name-only "$_base"; git ls-files --others --exclude-standard; } | sort -u)"
    if [ -n "$_changed" ]; then
      printf '%s\n' "$_changed" | grep -qvE '^(desktop|frontend)/' \
        || printf '%s\n' "$_changed" | grep -qE '^desktop/(runtime_entry|local_resident_config)\.py$' \
        || RUN_PY=0
      printf '%s\n' "$_changed" | grep -qE '^(desktop/|frontend/apps/desktop-dev/src-tauri/tauri\.stable\.conf\.json$)' || RUN_DESKTOP=0
      printf '%s\n' "$_changed" | grep -qE '^(frontend/|\.github/workflows/frontend\.yml$)' || RUN_FRONTEND=0
    fi
  fi
  MODE=full
fi

run_gate() {
  local name="$1"; shift
  echo ""
  echo "──────── $name ────────"
  if "$@"; then
    echo "✓ $name"
  else
    echo "✗ $name"
    FAILED+=("$name")
  fi
}

# 跳过 ≠ 通过。记进 SKIPPED，收尾时再列一次——一条滚过去的警告在 4 分钟的输出里等于没说。
skip_gate() {
  local name="$1" reason="$2"
  echo ""
  echo "──────── $name ────────"
  echo "⚠️  跳过：$reason"
  SKIPPED+=("$name —— $reason")
}

# python 工具没装 ≠ 检查没通过。`python3 -m ruff` 缺模块时退 1，跟"发现真错误"长得一模一样，
# 于是一台没装 dev 依赖的机器会收到一排假红灯——2026-09-08 实测就是这样：mypy 没装，门禁
# 报"mypy 失败"，装上再跑 8 个源文件零问题。这跟下面 node_modules / cargo 缺失是同一类，
# 那两处早就降级成跳过了，python 侧一直没跟上。
run_python_gate() {
  local name="$1" module="$2"; shift 2
  if ! python3 -c "import $module" 2>/dev/null; then
    skip_gate "$name" "没装 ${module}——先 pip install -e '.[dev]'"
    return
  fi
  run_gate "$name" "$@"
}

run_python_section() {
run_python_gate "ruff（真错误门禁）" ruff python3 -m ruff check src tests
run_python_gate "mypy（范围见 pyproject [tool.mypy]）" mypy python3 -m mypy

# CI 刻意不给 API key / shell / browser：保证测试离线、确定性。这里保持一致，
# 否则本地"绿"可能只是因为你的 .env 里有 key，而 CI 上根本不是这个环境。
export OPENAI_API_KEY=""
export VORTOONE_API_TOKEN=""
export VORTOONE_ENABLE_SHELL=""
export VORTOONE_ENABLE_BROWSER=""
# 同理屏蔽**全局 git 身份**：开发机上 user.name/email 是配好的，CI runner 上没有。
# 依赖这份"环境自带身份"的测试在本地永远绿、一上 CI 全红——2026-07-26 就这么被咬了一次
# （新加的流水线预检打挂 8 条存量测试，本地门禁却全绿）。测试要自带身份，不许蹭环境的。
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_CONFIG_SYSTEM=/dev/null

# 并行跑测试（装了 pytest-xdist 才开；没装就照旧串行，不因此判失败）。
#
# 实测 2026-08-01（本机 10 核）：串行 260s → 并行 82s。
#   --dist loadfile：**同一个文件的用例始终落在同一个 worker**。文件级的 fixture 与
#   模块状态假设因此照旧成立——按用例散开（默认 load）才是把隐藏耦合变成随机红的那种改法。
#   0 = 显式关掉（VORTOONE_GATE_JOBS=0），排查疑似并行相关的怪现象时用。
#
# 注意先后：**先把那条 69 秒的空跑测试修掉再谈并行**。并行只是把墙钟摊开，
# 单条 69 秒的用例照样卡住它所在的 worker——那条占了全套 349s 里的 20%（见 #T3）。
PYTEST_PAR=()
JOBS="${VORTOONE_GATE_JOBS:-${VORTOCODE_GATE_JOBS:-auto}}"
if [ "$JOBS" != "0" ] && python3 -c "import xdist" 2>/dev/null; then
  PYTEST_PAR=(-n "$JOBS" --dist loadfile)
fi

if [ "$MODE" = "quick" ]; then
  run_python_gate "pytest（unit）" pytest \
    python3 -m pytest tests/unit tests/test_basic.py -q "${PYTEST_PAR[@]}"
else
  run_python_gate "pytest（全量，同 CI 的两个 suite）" pytest \
    python3 -m pytest tests/unit tests/test_basic.py tests/integration tests/live -q \
      "${PYTEST_PAR[@]}"
fi

# e2e 交付链路（canary）——**quick 也跑**，只要十几秒。
# 单测证明每一段对，这一段证明接缝没断：2026-07-27 一天里五个真机 bug 全是"每段单测都绿、
# 东西没送到人手机上"（cron_run 漏传 notify、确认门绕过分档函数、三处硬编码教钉钉用户按 Tab）。
# 那类缺陷对"断函数返回值"的测试天然免疫——返回值确实是对的。
run_python_gate "pytest（e2e 交付链路 canary）" pytest python3 -m pytest tests/e2e -q
}

if [ "$RUN_PY" = "1" ]; then
  run_python_section
else
  skip_gate "python（ruff/mypy/pytest）" "changed 模式：本分支只改了 desktop/ 或 frontend/"
fi

# ─────────────────────────────────────────────────────────────
# desktop 段 —— 根目录 desktop/ 已退役旧版 v0.2 UI/Rust，仅保留 0.3.x 桌面端复用的
# Python 运行时与跨平台发版辅助脚本。这里只跑零外部依赖的离线 node:test 单测，
# 刻意不触发 build-sidecar.mjs（会联网拉取 python-build-standalone 归档）。
# ─────────────────────────────────────────────────────────────
desktop_scripts_test_gate() {
  node --test desktop/scripts/*.test.mjs
}

run_desktop_section() {
  if [ "$RUN_DESKTOP" != "1" ]; then
    skip_gate "desktop" "changed 模式：本分支没改 desktop/ 或正式版更新配置"
    return
  fi
  if [ -n "${SKIP_DESKTOP:-}" ]; then
    skip_gate "desktop" "SKIP_DESKTOP=1 显式跳过"
    return
  fi
  if [ "$MODE" = "quick" ]; then
    skip_gate "desktop" "quick 模式不含 desktop（单独验：node --test desktop/scripts/*.test.mjs）"
    return
  fi
  if [ ! -d desktop/scripts ]; then
    skip_gate "desktop" "没有 desktop/scripts/ 目录"
    return
  fi
  if ! command -v node >/dev/null 2>&1; then
    skip_gate "desktop · 打包与发版脚本单测" "没装 node——装了再跑，或 SKIP_DESKTOP=1"
    return
  fi
  run_gate "desktop · 打包与发版脚本单测" desktop_scripts_test_gate
}

run_desktop_section

# ─────────────────────────────────────────────────────────────
# frontend 段（新桌面端外壳 @vortoone/web + @vortoone/desktop + desktop-dev Rust 宿主）
# 同样只跑离线、确定性检查，避免本门禁依赖外网。
# ─────────────────────────────────────────────────────────────
frontend_typecheck_gate() { ( cd frontend && npm run typecheck ); }
frontend_test_gate() { ( cd frontend && npm test ); }

frontend_desktop_dev_rust_gate() {
  local out status
  out="$( cd frontend \
          && cargo test --offline --locked --manifest-path apps/desktop-dev/src-tauri/Cargo.toml --quiet 2>&1 )"
  status=$?
  printf '%s\n' "$out"
  if [ $status -ne 0 ] \
     && printf '%s' "$out" | grep -qE 'attempting to make an HTTP request|offline mode \(via'; then
    return 111
  fi
  return $status
}

_frontend_desktop_dev_inputs_missing() {
  [ -f frontend/apps/web/dist/index.html ] || { echo "frontend/apps/web/dist/index.html"; return; }
  [ -f frontend/apps/desktop-dev/dist/shell/index.html ] || { echo "frontend/apps/desktop-dev/dist/shell/index.html"; return; }
  echo ""
}

run_frontend_section() {
  if [ "$RUN_FRONTEND" != "1" ]; then
    skip_gate "frontend" "changed 模式：本分支没改 frontend/"
    return
  fi
  if [ -n "${SKIP_FRONTEND:-}" ]; then
    skip_gate "frontend" "SKIP_FRONTEND=1 显式跳过"
    return
  fi
  if [ "$MODE" = "quick" ]; then
    skip_gate "frontend" "quick 模式不含 frontend（单独验：cd frontend && npm run typecheck && npm test）"
    return
  fi
  if [ ! -d frontend ]; then
    skip_gate "frontend" "没有 frontend/ 目录"
    return
  fi

  if ! command -v npm >/dev/null 2>&1; then
    skip_gate "frontend · typecheck + tests" "没装 node/npm——装了再跑，或 SKIP_FRONTEND=1"
  elif [ ! -d frontend/node_modules ]; then
    skip_gate "frontend · typecheck + tests" "frontend/node_modules 缺失——先 cd frontend && npm ci --ignore-scripts（需联网）"
  else
    run_gate "frontend · typecheck" frontend_typecheck_gate
    run_gate "frontend · tests（含 computers.test.mjs）" frontend_test_gate
  fi

  _missing_fe="$(_frontend_desktop_dev_inputs_missing)"
  if [ -n "$_missing_fe" ]; then
    skip_gate "frontend · desktop-dev cargo" \
      "打包资源缺失（${_missing_fe}）——先 cd frontend && node scripts/prepare-desktop-dev.mjs"
    return
  fi
  if ! command -v cargo >/dev/null 2>&1; then
    skip_gate "frontend · desktop-dev cargo" "没装 cargo——装 Rust 工具链再跑，或 SKIP_FRONTEND=1"
    return
  fi
  echo ""
  echo "──────── frontend · desktop-dev cargo（单测） ────────"
  frontend_desktop_dev_rust_gate
  case $? in
    0)   echo "✓ frontend · desktop-dev cargo（单测）" ;;
    111) SKIPPED+=("frontend · desktop-dev cargo —— crate 依赖未缓存，--offline 取不到；先联网跑一次 cd frontend && cargo fetch --manifest-path apps/desktop-dev/src-tauri/Cargo.toml")
         echo "⚠️  跳过：crate 依赖未缓存（--offline 取不到）——先联网 cargo fetch 一次" ;;
    *)   echo "✗ frontend · desktop-dev cargo（单测）"
         FAILED+=("frontend · desktop-dev cargo（单测）") ;;
  esac
}

run_frontend_section

echo ""
if [ ${#SKIPPED[@]} -ne 0 ]; then
  echo "⚠️  跳过的检查（**不等于通过**）："
  for item in "${SKIPPED[@]}"; do echo "   · $item"; done
  echo ""
fi
if [ ${#FAILED[@]} -eq 0 ]; then
  if [ ${#SKIPPED[@]} -ne 0 ]; then
    # 有跳过项时不说"全部通过"——那正是 B6-2 要防的假绿。
    echo "════ 已跑的都通过，但有 ${#SKIPPED[@]} 项被跳过（见上）════"
  else
    echo "════ 全部通过 ════"
  fi
  exit 0
fi
echo "════ 失败：${FAILED[*]} ════"
exit 1
