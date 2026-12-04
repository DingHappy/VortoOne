# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

VortoOne 是本地优先、可常驻在线的个人与小团队 AI 工作空间（不再是「AI 编码 agent 框架」）：一个人用是私人助理，邀请成员后是带身份组权限、频道与 Mission、共享 Wiki、每人一个私人助理的团队工作空间。入口是 Desktop 0.3.x（`frontend/`）、iPhone（`mobile/ios`）、IM 通知与转发和远程 MCP；后端是 Python（`src/`），各入口共用同一个 agent runtime 与安全内核。改代码交给项目登记的开发 agent（OpenCode / Codex，在一次性 worktree 里做、落 `vorto/*` 分支）。仓库注释与文档以中文为主。

## 常用命令

```bash
pip install -e '.[dev]'          # 开发依赖（ruff/mypy/black/pytest）。功能全开用 '.[all]'
# 依赖锁：pyproject 是唯一来源，CI 用 -c constraints.txt 安装。改了依赖或要升级时刷新锁并单独提 PR：
uv pip compile pyproject.toml --extra llm --extra dev --extra evals --extra mobile --universal --python-version 3.10 -o constraints.txt

# 测试
python -m pytest tests/ -q                          # 全量
python -m pytest tests/unit/test_taint.py -q        # 单文件
python -m pytest tests/unit/test_taint.py::test_x -q   # 单条用例
# asyncio_mode=auto：async 测试无需显式 @pytest.mark.asyncio

# 合并前门禁——ruff + mypy + pytest + desktop 四道关，强制离线环境（CI 也在跑，见下）
./scripts/ci-local.sh            # 全量（unit+basic+integration+live + desktop）
./scripts/ci-local.sh quick      # 只跑 unit+basic，快一半（不含 desktop）
SKIP_DESKTOP=1 ./scripts/ci-local.sh   # 逃生口：跳过 desktop 段

# 单项检查（与门禁同口径）
python -m ruff check src tests   # 只拦真错误：E9/F63/F7/F82/F401/F403
python -m mypy                   # 范围见 pyproject [tool.mypy]，只圈 llm + 三个安全模块
black src tests                  # 格式化，line-length=100

# 运行
vortoone-runtime server          # 后端服务（Desktop 连它），默认 127.0.0.1:8080
vc --help                        # 兼容入口的其余子命令：im/doctor/workers/home-backup…（`vc agent` 已退役）
```

**CI 状态**：私有仓库可通过 `CI_RUNNER` 使用受信任的自托管 runner；仓库公开后，工作流会强制改用 GitHub 托管 runner。**合并到 main 前仍要本地跑 `./scripts/ci-local.sh`**：它刻意清空 `OPENAI_API_KEY/VORTOONE_API_TOKEN/VORTOONE_ENABLE_SHELL/ENABLE_BROWSER`，保证测试离线、确定性——别依赖你 `.env` 里的 key 让本地变绿。

> ⚠️ **CI 全红先区分基础设施故障与代码故障**：如果所有 job 都在 "Set up job" 阶段因下载 action 或 TLS 失败，先检查 runner 到 GitHub 的网络；job 尚未执行项目代码。通用排查见 `docs/OPS.md` 第六节。

**desktop 与 frontend 段均只跑离线子集**：根目录 `desktop/` 已退役旧版 v0.2 UI/Rust，仅保留 0.3.x 桌面端复用的 Python 运行时与发版辅助脚本，本地门禁与 GitHub CI `desktop` job 运行离线 `node --test desktop/scripts/*.test.mjs`（不触发 `sidecar:build` 的外网下载）。现行 0.3.x 桌面端与 Web 源码在 `frontend/`，由本地门禁 `frontend` 段与 `.github/workflows/frontend.yml`（含三平台 `desktop-dev` Rust 宿主测试）覆盖。缺 node/node_modules/cargo 或 crate 冷缓存时**跳过并计入收尾的「跳过清单」**，且此时结论不会说「全部通过」——跳过 ≠ 通过。

## 架构大图

产品定位、功能与代码落点、已退役/冻结/待收敛清单见 `docs/CURRENT_ARCHITECTURE.md`（先读它）；`docs/ARCHITECTURE.md` 是历史蓝图。两处现状别照着学：新版 Desktop 的业务装配大量写在 `src/web/app_*.py`；iPhone 走单独的 `/api/mobile/*` 与手机网关，Desktop 走 `/api/app/*`。

**入口**：内部服务/诊断 `vortoone-runtime` → `src/runtime_entry.py:main`，见 `docs/INTERNAL_RUNTIME.md`。`vc`/`vortocode` → `src/cli.py:main` 与 `main.py` 暂留兼容，依赖迁完后退出用户入口。包采用**扁平布局**：包名就是 `src`，一律 `from src.xxx import ...`。

**一个 runtime，多个前端（"三端同源"）**：Desktop（经 Web API + `/ws`）/ IM 桥接都通过 `src/gateway/agent_session.py` 的 `build_session(kind=...)` 工厂装配同一个 `MainAgent`（**`src/agents/agent_loop.py`**；`main_agent.py` 再导出，存量 `from src.agents.main_agent import MainAgent` 照常可用）。无人值守（cron/heartbeat）走 `src/gateway/session.py` 的 `run_isolated_session`（全新隔离上下文，不读写主会话）。`/ws` 的协议在 `src/gateway/protocol.py`（命令行 attach 客户端 `client.py` 已随 `vc agent` 退役）；内核仍保留 `kind="cli"`（本机终端档）的装配，三端契约表照旧覆盖它，清理另做。终端 TUI 已于 2026-10-17 退役删除。

**安全内核（改动前必读——最容易踩的地方）**：安全规则**上收到内核一处**，别在每个端各写一遍（那正是"加一端漏一端"的历史病根，`tests/unit/test_three_end_contract.py` 是钉死它的能力矩阵契约表）。
- **确认门** `make_confirm_gate`（**`src/agents/gate.py`**，main_agent 仅再导出）：唯一的确认/放行判定。各端只声明能力（`auto_approve` 是否 headless、`can_ask_human` 是否有真人），**由内核决定问不问、能不能免**。别再往 `build_agent_tools` 塞裸 confirm。
- **污点追踪** `src/agents/taint.py`（`contextvars.ContextVar`，多会话并发互不串扰）：本回合摄入过 web/search/MCP 外部内容即"污点"，**污点态下一切免确认授权失效**（防提示注入 D0）。共享主要聊天后，外部工具结果和不可信入口（IM）的消息在历史里带出处标记（`taint.EXTERNAL_MARK`，发给模型前剥掉），**上下文里还留着它们时回合起点就是污点**（ADR-012），直到压缩或滚出窗口。
- **能力档案** `src/agents/capabilities.py`：local/external/unattended 三档，另有 `owner_device`（手机 App 发起的回合，ADR-012：只读检索、查资料、改主人自己的事项与记忆；命令、写文件、操控电脑与浏览器、派活、对外发送一律拒绝，白名单见 `OWNER_DEVICE_WRITE_TOOLS`）。`UNATTENDED_PROFILE`（cron/heartbeat）**fail-closed 且不给出网工具**（`with_web=False`）——因为无人值守下系统提示可能被本地文件污染，而 web_fetch 的 GET query 就是外传通道。
- **记忆写入策略** `src/memory/write_policy.py`：durable/proposal/quarantine/reject 四级；污点回合的指令性文本与疑似凭据不进长期记忆。
- **前缀缓存稳定**：system prompt 在**同一会话内必须字节级稳定**（静态注入，装配时读一次），否则破坏 relay 侧前缀缓存命中。仓库记忆（`src/agents/repo_memory.py`）等静态注入项都遵守这条。

**运行循环、工具执行与能力装配分离**：`agents/agent_loop.py` 负责模型回合、历史、上下文预算和媒体消息；`agents/tool_runtime.py` 独立承担工具能力/权限检查、plan 升级、Hook/审计、串并行调度和污点传播。`agents/tool.py` 提供必填操作类别的 Tool 合同与声明/schema 导出；确认由 `tool_runtime` 统一调用内核，工具准备具体预览与待执行动作。其它 Agent 核心可通过可信宿主适配调用同一个工具运行层，不需要构造 MainAgent；外部核心自带的工具仍由其原生权限系统执行。接入合同见 `docs/TOOL_RUNTIME.md`。`main_agent.py`、`delegation.py`、`staff.py` 和 `agents/tools/*` 等负责具体能力及业务装配，可组合公开的 workflow/scheduling 服务。工具实现并非一律无状态，不能把整个 `agents/` 都描述为不依赖业务层的底层内核。

**外部核心控制**：`agents/backends/control.py` 定义现有会话的状态/启动新轮次/补充指令/请求停止合同；`backends/codex.py` 通过注入的 RPC 连接适配 Codex。观察员的已批准动作由 `entry.control_existing` 核对显式来源后交回原控制器，执行前读取最新状态，自动建议与停止绑定原轮次。回执只代表受理，不代表完成；不自动重试、不调整外部核心的权限/模型/沙箱。Gateway 主会话仍使用 MainAgent，尚未实现整会话自由切换。边界见 `docs/AGENT_BACKENDS.md`。这些适配模块同样不得导入 workflow/gateway/scheduling/web/im，分层测试覆盖。

**共同执行观测**：`agents/backends/execution.py` 提供 ExecutionRef / ExecutionSnapshot v1 和只读 ExecutionReporter。自有 Agent、外部 CLI 包装器、ACP、Codex 会话适配器已接入；旧执行方法与台账保留。native 与固定项目开发专员的报告在原协作任务内关联，`workflow/staff/executions.py` 核对回调并提供只读投影。backend/feature 名称开放，未知状态保守 unknown，不兼容版本拒绝；默认身份仅进程有效，持久宿主身份必须显式提供。结果/证据不从模型自述或退出码推断验收，费用未知保留 null。此层不得导入上层、加载插件、授予权限或创建调度器，详见 `docs/EXECUTION_CONTRACT.md`。

**执行报告展示**：Desktop `executionObservation` 是共同解码入口，原专员最近任务按 task_id 与 round/stale 包装核对；ExecutionDetails 只读显示，不参与批准或验收。今日工作不判断 Codex 原生状态/旗标，旧格式解释集中在 `codexExecution` 来源适配；显式无效报告不能回退旧字段。原任务状态、主人验收和执行状态分开，断线或过期保持未知。只删除已核对无生产调用的兼容包装，不因统一入口删除仍使用的旧来源。

**薄执行入口**：`agents/backends/entry.py` 按生命周期提供 `execute_once` 和 `control_existing`，不创建执行池、不重试或自动接手。一次执行核对显式绑定与原宿主授权，已迁固定项目 OpenCode 开发专员与实验性 CLI 实现/审查；原配置/权限/清理及测试分支交付保留，CLI 实验开关仍默认关闭，恢复与提问仍在原包装器。已有 Codex 会话用固定来源的 SessionRequest 交回原控制合同，不经过一次执行、不新建 CLI；受理与完成继续分开。主核心和旧团队开发路径未迁。维护职责与顺序见 `docs/CURRENT_ARCHITECTURE.md`；入口同样不得反向导入 workflow/gateway/scheduling/web/im。

**观测上报顺序**：`agents/backends/observation_order.py` 是纯数据的前序游标/代次/序号合同。Codex 观察循环先读现有 status 游标再采集，上报在原 state.json 的文件锁内核对并替换；重复包不更新时间或再次生成提醒。发送端冻结 pending 至回执，409 后旧来源停止上报、不自动抢回；已启用有序来源的状态槽拒绝旧格式覆盖。旧服务无协议声明时兼容旧方式。它不是完整事件补收或执行指令重试，见 `docs/OBSERVATION_ORDER.md`。

**包布局**：这是共享 runtime 的装配分层，不是按包名划一条绝对单向链。
- **安全核心**：`agents/gate.py`、`agents/taint.py`、`agents/capabilities.py`、`memory/write_policy.py`、`sandbox/policy.py` 是底层策略；`agents/tool.py` / `tool_runtime.py` 是可复用的工具定义与执行层。这七个模块不得导入 `workflow`、`gateway`、`scheduling`、`web`、`tui`、`im`，含函数内和相对 import，由 `tests/unit/test_layering.py` 的 AST 契约钉住。
- **工具调用解析**：`agents/tool_calls.py` 是无执行能力的纯解析层，与工具运行层遵守相同的下层依赖边界。模型调用整批通过结构校验后才能派发；不能把解析失败的参数当成空字典执行。MainAgent 只做有界格式纠正，不因此升级模式或自动续跑，详见 `docs/TOOL_RUNTIME.md`。
- **工具工厂/能力装配**：`agents/main_agent.py`、`delegation.py`、`task_questions.py`、`dispatch.py`、`agents/tools/*` 等可在函数内组合 `workflow` / `scheduling` 的公开 API，不向 `gateway` 或前端反向取业务能力。媒体发送通过下层注册钩子接线。
- `agents/mcp_session.py` 是现有会话装配例外，仍使用 `gateway.workspace_scope` 的作用域规范化；因此本轮没有声称整个 `agents/` 都不得导入 `gateway`，也没有加条件不成立的全包断言。安全核心名单不因该例外放宽。
- `gateway/`：只管会话装配与传输——`agent_session`/`session`/`sessions`/`session_actor`/事件流/`protocol`/`runtime`/`audit`/IM 内嵌服务。
- `workflow/tasks`：后台任务台账与协作（委派/依赖/续跑/提问/看板投影）；`workflow/review`：Git 评审与交付；`workflow/workbench`：开发目标、命令运行与日志（工作台的接口与终端已随旧 Desktop 删除，ADR-015 W2）；`workflow/pipeline`：信号采集、渠道数据与产出物（`collect`/`stats`/`digest` 作业；工序与人批的非代码流水线已于 2026-12-04 退役）。
- `scheduling/`：cron/heartbeat/自愈/通知台账/中转巡检。
- `sandbox/`：OS 沙箱**策略** `policy.py`（seatbelt/bwrap 决策、写路径白名单、子进程密钥剥离——安全内核，被 shell/hooks/skills/MCP 共用）。代码片段执行入口 `runner.py`/`docker_sandbox.py` 只有 TUI 在用，2026-10 已删除。
- 内核**不得导入** `web/`（制品工具已下沉为 `agents/tools/artifacts.py`，cron 排期计算在 `scheduling/cron.py:next_due`）。新业务模块别再往 `gateway/` 塞。
- **下层一律不导入前端**：除 `web/` `im/` 与入口 `cli.py` / `runtime_entry.py` 外，任何模块（含函数内延迟 import）都不得导入 `src.web`。下层需要通知前端时用注册钩子（如 `scheduling/notices.py:set_notice_broadcaster`，由 Web 启动时注册）。会话存盘在 `gateway/session_store.py`。SQLite 会话/记忆存储另在 `memory/conversation_db.py`，保留 `SessionStore` / `SessionManager` 类名与原数据库路径。`tests/unit/test_layering.py` 钉住。
- **宿主机命令执行开关全仓唯一一份**：`sandbox/policy.py:shell_enabled`（Web 的 `require_shell`、cron 的 command 作业都只认它，均函数内导入以便统一打桩）。别在别处再读 `VORTOONE_ENABLE_SHELL`。
- 外层（web/im/cli/gateway/agents）只用 `workflow` 的**公开名字**：不导入下划线私有函数，也不拿台账锁 `TASK_STATE_LOCK` 自己拼锁内读写——要在锁内完成的操作由 workflow 提供成一个函数（如 `snapshot_runtime_inbox`、`audit_owner_dependencies`）。`tests/unit/test_workflow_boundary.py` 钉住。刻意**不**在 `workflow/__init__` 堆再导出：只改 import 路径不改依赖，不算解耦。

**隔离 dev 流水线已退役（ADR-015 W3，2026-12-01）**：`dev_auto` / `dev_isolated` / `dev_parallel`、后台开发任务（`POST /api/tasks`、IM `/task`、心跳领 BACKLOG）、派活到常驻电脑项目运行时（8082）都已删除；自定义角色里的 `tools: dev` 现在只读。改代码交给项目的开发专员（派活经主人下发，`workflow/staff/dispatch.py`），任务小组交付仍用 `agents/worktree.py` 与 `verify_profiles.py`。`.vortoone/dev_plans/` 下的旧计划只读保留。各阶段 token 用量经 `src/llm/client.py` 的 `usage_scope()` 分段计量。`.vortoone/` 是 gitignored（本地经验：`memory/repo.md`、`agents/*.md` 自定义角色、`artifacts/` 制品）。

**LLM 接入**：自有 Agent 的模型调用统一经 `src/llm/`，连接配置的云端或本机 OpenAI 兼容端点；可使用自建 One API 中转，也可直连兼容服务。角色端点不借用其它 provider 的密钥。默认走**原生 function-calling**，模型不支持则**自动回退提示式协议**；`VORTOONE_NATIVE_TOOLS=0` 强制提示式。外部 CLI 则继续使用其受限透传的原生模型配置。

## 约定与坑

- **结果配对**：`agents/tool_results.py` 是无执行能力的纯编解码层，遵守下层依赖边界。工具结果按版本、名称、字符长度和调用顺序读取；不要靠正文标题切分，也不要把无法配对的整批内容冒充第一项的结果。折叠与原生协议转换共用此合同，见 `docs/TOOL_RUNTIME.md`。

- **本机工具参数合同**：显式 `Tool.argument_schema` 与 `required_args` 由 ToolRuntime 在授权/Hook/handler 前校验，声明与提示式目录复用同一合同；写文件必须显式提供正文，空字符串可用、省略不可用。它只校验文档规定的本机子集，不要把完整外部 `input_schema` 当作已完成本地 JSON Schema 校验，见 `docs/TOOL_RUNTIME.md`。
- **开发侧重（2026-10-07 定）：内核通用、产品聚焦。** 新能力只往内核（`agents/` loop·确认门·污点·能力档案、`tools/`、`llm/`、`memory/`）里加，对外入口是 Desktop、iPhone（+ IM 通知与转发）。**产品形态**：2026-11 起从个人助理扩展为小团队工作空间（成员与身份组 ADR-019、频道与 Mission ADR-021/022、每人私人助理 ADR-032、成员手机 ADR-033）；Desktop 与 iPhone 同构（ADR-012/017），手机发起的回合受 `owner_device` 档案约束。**终端 TUI 与浏览器对话台（`/agent`、PWA、`/artifacts` 画廊）已于 2026-10-17 退役删除**；`src/web/` 保留的是 Desktop 用的 API 与 `/ws`，以及制品查看页 `/artifact/<id>`（流水线审批台 `/review` 已于 2026-12-04 退役）。新增 API 路由前先确认有前端会调用它——2026-10 已删掉一批「没有任何前端调用」的旧接口（61 条）；2026-11-30～12-01 按 ADR-015 W2 删完了只有旧 v0.2 Desktop 调用的接口（约 165 条），0.3.x 正式版的界面在 `frontend/`。
- **任务协作高级功能已冻结（2026-10-22，ADR-008）**：`workflow/tasks` 下的 `task_scan`、`task_dependents`、`task_dependencies`、`task_chain_budget`、`continuations`、`check_reports`、`model_evidence`、`model_comparison`、`runtime_inbox`、`dashboard` 不加新功能，只修安全问题和明确的 bug。助理派活（交给开发专员）照常维护；隔离开发流水线已退役（ADR-015 W3）。新需求先看能不能放进常驻助理或 Codex 监管。
- **改 Web/安全/Agent 前后必跑测试**。`tests/integration/` 是**路由契约安全网**：冻结 API 路由集合 + WS + 鉴权/执行闸/路径穿越。新增 API 路由要同步更新 `tests/integration/server_routes_baseline.json` 基线，否则契约测试红。
- 修 bug 尽量补回归测试（见 `tests/unit/test_bugfix_regressions.py`）。
- **多个 Agent 同时在本仓库工作（2026-10-27 定）**：每个 Agent 用自己的 `vorto/*` 或 `codex/*` 分支，只走 PR；不在别人的 PR 分支上叠提交，也不在别人未提交的工作区里改文件（需要时另开 worktree）。v0.2.21～0.2.23 曾在一个未合并的 PR 分支上叠提交并直接发版，main 因此落后好几天。
- **Desktop 界面（2026-10-27 定）**：界面改动以 `docs/DESIGN_SYSTEM.md` 为准：功能按五层入口放（侧栏一级入口不超过 5 个，右侧只保留助理面板一个），颜色只表达状态，字号、圆角、颜色用变量不写死。变量只改 `design/tokens.json`，再用 `python scripts/design_tokens.py` 生成 Desktop 的 `tokens.css` 和 iPhone 的 `DesignTokens.swift`；两端共用的界面词只改 `design/copy.json`，同一个脚本生成（ADR-017，iPhone 结构也按它对齐 Desktop）。现有界面按其第 8 节分批迁移。
- **发版（2026-10-27 定）**：只从 main 发，需要时就发、不按固定周期；先合并再打包，`npm run release:verify -- --mode release` 的 `commitOnMain` 关卡会拦下不在 main 上的提交。装好后跑 `npm run check:installed`；改到连接、恢复或 Codex 控制时，按 `docs/P1_ACCEPTANCE.md` 跑对应场景。
- **产品名（2026-11-08 定，ADR-018）**：产品叫 **VortoOne**（原名 VortoCode），新写的内容一律用 VortoOne。环境变量已改为 `VORTOONE_*`（新代码只读新名字；旧名字 `VORTOCODE_*` 由 `src/env_compat.py` 在启动时统一换名，别再逐处写回落）。状态目录已改为 `.vortoone`（拼 `<根目录>/.vortoone` 一律用 `src/utils/state_dir.py` 的 `state_dir()`，它负责从旧目录 `.vortocode` 搬家；判断「是不是 VortoOne 自己的状态目录」的地方两个名字都要认，用 `STATE_DIRNAMES`）。iPhone 的 bundle id 已改为 `com.vortoone.mobile`（扩展、共享钥匙串分组同前缀）；Desktop 的 bundle id 已改为 `com.vorto.vortoone`，钥匙串服务名 `com.vortoone.desktop.*`（旧名字由 `KeychainItem` 读到后搬过去，按 bundle id 命名的数据目录由 `data_dirs.rs` 启动时搬家）。其余内部标识（包名与命令、仓库地址、登录回调的 URL scheme）按 ADR-018 的五批逐步改，每批都带兼容旧名字的读取或迁移；没轮到的批次别单独动。
- **测试必须离线、确定性**：live/联网/烧 token 的测试默认跳过；不要引入真实 API 依赖。
- **契约测试断行为、不断源码**：不要用 `inspect.getsource` 查子串来"证明"某个防护存在——那种测试会在它声称要防的回归里保持绿色（本仓已清理过一轮此类安慰剂）。
- 历史文档（`docs/ARCHITECTURE.md`、`docs/DEVELOPMENT_SUMMARY.md` 等）里的 5 角色批处理编排引擎、workspaces、独立 verification_loop、终端执行接口等子系统**已删除**，别照着那些历史设计写代码；当前真实能力以 README「核心能力」、`docs/CURRENT_ARCHITECTURE.md` 与实际代码为准。
- 对外暴露的服务默认只听 127.0.0.1；暴露前必须设 `VORTOONE_API_TOKEN`（设了则所有 `/api/*` 与 `/ws` 强制鉴权）。命令执行走 `require_shell()` 闸，文件路径必须经 `resolve_within()` 限定在工作目录内。
