# Phase 1 详细技术规格：个人工具聚合空间（My Workbench）

> **配套 ADR**：[ADR-043 企业 AI 工作空间内嵌个人工具聚合空间](PERSONAL_TOOL_SPACE_ADR.md)
> **基线**：`origin/main` `v0.3.53`（`6eda1a36`）
> **默认首屏规则**：记住用户上次停留的空间；新用户首次打开桌面端默认落入「我的工具台」（`/workbench`），一键可切换至「企业空间」（`/org/$orgId/home`）。

---

## 1. 模块边界与分层布局（严格遵守 `test_layering.py`）

1. 安全核心与 `src/agents/backends/*` 不得导入 `workflow`、`gateway`、`scheduling`、`web`、`tui`、`im`；
2. 除 `web/`、`im/`、`cli.py`、`runtime_entry.py` 外，任何下层模块不得导入 `src.web`；
3. 宿主机命令执行唯一经由 `src/sandbox/policy.py:shell_enabled`；
4. 外层仅调用 `workflow/` 公开函数，不导入下划线私有函数或直接持锁读写台账。

```text
src/
├── agents/
│   ├── backends/
│   │   ├── execution.py             # [复用] ExecutionRef / ExecutionSnapshot / ExecutionEvidence v1
│   │   ├── acp.py                   # [复用] ACP 协议客户端（OpenCode / Gemini CLI / Qwen Code）
│   │   ├── pty_runner.py            # [新增] 纯底层 PTY 子进程运行器（仅依赖标准库与 sandbox.policy）
│   │   └── tool_adapters.py         # [新增] 统一适配器协议：AgentCliAdapter / PtyTerminalAdapter / BuiltinAdapter
│   ├── harness_registry.py          # [复用扩展] ToolSpec 静态/发现注册表（CLI 状态检测、安装引导、版本探测）
│   ├── harness_quotas.py            # [复用] 多引擎额度窗口读取与冷却状态
│   └── worktree.py                  # [复用扩展] 受管 Worktree 池操作（创建/列举/Diff收集/基线比对/安全清理）
├── workflow/
│   └── workbench_space/             # [新增] 个人工具空间领域层
│       ├── __init__.py              # 唯一公开 API 导出面
│       ├── store.py                 # SQLite WAL 持久化（desks / tool_sessions / diff_annotations / staging_bundles）
│       ├── service.py               # Desk 生命周期、ToolSession 编排、额度换席、Diff 批注注入下一轮
│       ├── diff_engine.py           # 独立于模型自述的 Git Diff 解析器（hunk/行号寻址、基线隔离）
│       └── policy_guard.py          # PolicyEnvelope 本地缓存与安全内核接线
└── web/
    └── routers/
        └── workbench.py             # [新增] 极薄 HTTP + WS 路由（/api/workbench/* 与 /ws/workbench）

frontend/
├── apps/desktop-dev/src-tauri/src/
│   └── backend.rs                   # [扩展] 双连接模式：remote enterprise_origin + local_workbench_origin 独立引导
├── packages/client/src/
│   ├── api/workbench-types.ts       # [新增] 独立类型文件
│   └── api/workbench-client.ts      # [新增] 独立 Workbench HTTP + WS 客户端
└── apps/web/src/
    ├── routes/workbench.tsx         # [新增] 一级顶层路由 /workbench
    ├── routes/workbench.$deskId.tsx # [新增] 指定工作桌路由
    └── components/workbench/        # [新增] 个人工具台组件家族
```

---

## 2. 持久化数据模型（SQLite WAL，Schema v1）

存储路径：`<local_state_dir>/workbench/workbench.sqlite3`（权限 `0o600`，`journal_mode=WAL`，`foreign_keys=ON`，`busy_timeout=5000`）。

- `desks`：工作桌（`id`, `owner_subject`, `title`, `kind ∈ {'code','general'}`, `execution_host ∈ {'local_sidecar','server_hosted'}`, `repo_root`, `base_branch`, `working_dir`, `status`, `org_id`, `linked_work_id`, `policy_revision`, `created_at`, `updated_at`）。
- `tool_sessions`：工具会话（`id`, `desk_id`, `tool_id`, `tool_kind ∈ {'agent_cli','terminal','interactive'}`, `title`, `worktree_path`, `worktree_branch`, `base_commit`, `native_session_id`, `view_mode ∈ {'structured','terminal','browser'}`, `execution_state`, `execution_ref_json`, `usage_json`, `last_exit_code`, `created_at`, `updated_at`）。
- `session_events`：结构化事件流（`seq`, `session_id`, `turn_id`, `event_type`, `payload_json`, `tainted`, `created_at`）。原始 PTY 字节流另存滚动日志文件 `<local_state_dir>/workbench/pty_logs/<session_id>.log`（单会话上限 4 MB，重连拉取尾部 128 KB）。
- `diff_annotations`：行级 Diff 批注（`id`, `desk_id`, `session_id`, `file_path`, `side ∈ {'old','new'}`, `start_line`, `end_line`, `line_snippet`, `comment`, `status ∈ {'open','sent','resolved','outdated'}`, `sent_turn_id`, `created_at`, `updated_at`）。
- `staging_bundles`：个人暂存交付包（`id`, `desk_id`, `source_session_id`, `summary`, `branch_name`, `head_commit`, `diff_stat_json`, `evidence_json`, `selected_items_json`, `push_state ∈ {'draft','pushed_pr','pushed_enterprise'}`, `pushed_ref`, `created_at`, `updated_at`）。
- `enterprise_links`（Phase 2 写入，Phase 1 预留空表）：从企业空间 Pull 进 Desk 的只读上下文快照（`work` / `channel_thread` / `wiki_page`）。

---

## 3. 统一工具运行层协议

### 3.1 四类标准适配器
- **Claude Code**：`--output-format stream-json` 结构化流 + PTY 交互 + `--resume`。
- **Codex CLI**：官方 CLI 流事件 / PTY + 官方 `codex resume`（不再争抢 Codex Desktop 私有进程锁）。
- **OpenCode / Gemini CLI / Qwen Code**：复用 `src/agents/backends/acp.py`（ACP JSON-RPC）。
- **内置助理**使用 `LLMClient`，仅发送当前成员本会话的文本，不提供文件或工具权限。管理员可在 [模型配置](ENVIRONMENT.md) 中指定 `workbench` 角色。强制企业网关时，内置模型必须属于允许的提供方，无法核实网关路由的外部 CLI 拒绝启动或续跑。
- **Terminal**：macOS/Linux 用标准库 `pty` + `asyncio`（零新增原生编译依赖），Windows 通过 `PtyTransport` 封装 ConPTY。
- **Browser**：复用现有 `BrowserCard` 帧流与「观看 → 人工接管 → 交回」状态机。

### 3.2 实时 WebSocket（`/ws/workbench`）
- 客户端帧：`subscribe`、`pty.input`、`pty.resize`、`session.prompt`（支持携带 `annotationIds`）、`session.interrupt`、`approval.decide`。
- 服务端帧：`pty.output`、`session.event`、`session.state`、`diff.dirty`、`approval.required`、`quota.updated`。

### 3.3 桌面连接与执行位置

- 本机工作空间的所有者可使用本机工具和托管会话。普通成员使用 `server_hosted`。
- 远端企业页面的工单、策略、托管会话和 WebSocket 均使用当前已登录的企业服务。创建和拉取工作桌时选择 `server_hosted`，不发送本机仓库路径。
- Tauri 公布的回环地址只表示发现了本机进程。跨主机交接需要独立认证、本机授权和企业快照传递，当前尚未开放。要使用本机 CLI，请打开本机工作空间。

### 3.4 删除工作树

删除工作桌会先检查所有待清理工作树。存在未提交或未跟踪文件时返回 HTTP 409，保留工作树及记录。可以先提交改动，或使用 `cleanupWorktrees=false` 保留目录。API 的 `force=true` 只停止活动会话，只有明确设置 `discardChanges=true` 才允许清理未提交文件。

---

## 4. 紧凑 HTTP API 契约（`/api/workbench/*`，19 条）

- **工具与额度**：`GET /api/workbench/tools`、`GET /api/workbench/quotas`
- **工作桌**：`GET / POST /api/workbench/desks`、`PATCH / DELETE /api/workbench/desks/{deskId}`
- **工具会话**：`POST /api/workbench/desks/{deskId}/sessions`、`GET / DELETE /api/workbench/sessions/{sessionId}`、`GET .../pty-tail`、`POST .../prompt`、`POST .../handover`、`POST .../stop`
- **Diff 与批注**：`GET /api/workbench/sessions/{sessionId}/diff`、`GET / POST /api/workbench/sessions/{sessionId}/annotations`、`PATCH / DELETE /api/workbench/annotations/{annId}`
- **暂存交付**：`POST /api/workbench/desks/{deskId}/staging`

---

## 5. 前端组件树与依赖纪律

- 遵循 `frontend/packages/ui/src/styles/tokens.css`（Onest + Martian Mono，不引入 Tailwind）。
- 唯一新增前端依赖：`@xterm/xterm`、`@xterm/addon-fit`、`@xterm/addon-webgl`；Diff 查看器复用扩展 `@vortoone/ui` 的 `Diff.tsx`，浏览器复用 `BrowserCard.tsx`。
- 核心组件树位于 `frontend/apps/web/src/components/workbench/`：
  `WorkbenchLayout` → `WorkbenchRail`（`DeskList` / `NewDeskDialog` / `EnterpriseInboxMini` / `PrivateAssistantBar`）+ `WorkbenchStage`（`SessionTabBar` / `SplitPaneHost` / `AgentStructuredView` / `RawTerminalView` / `AnnotatedDiffView` / `BrowserToolPane` / `SessionComposer`）+ `WorkbenchContextDrawer`（`WorktreeInspector` / `PolicyBadgeCard` / `EnterpriseContextCard` / `StagingBundlePanel`）。

---

## 6. 拆包实施顺序（6 个独立可合入 PR）

1. **PR-0（Phase 0 止血包）**：落盘 ADR-043 与本规格；`i18n` 缩回 `zh-Hans` + `en`；退役无客户端调用的旧移动端 v1 路由。
2. **PR-1（后端底座）**：`workbench_space/{store,diff_engine,policy_guard}.py` + Worktree 池扩展 + 离线单测。
3. **PR-2（统一执行器与 API）**：`pty_runner.py` + `tool_adapters.py` + `workbench_space/service.py` + `routers/workbench.py`（19 条路由 + `/ws/workbench`）。
4. **PR-3（Tauri 双连接侧车）**：扩展 `backend.rs` 与 `workbench-client.ts`。
5. **PR-4（前端骨架）**：顶层双模式切换 + `/workbench` + `DeskRail` + `SplitPane` + `RawTerminalView`。
6. **PR-5（高价值闭环）**：行级 Diff 批注回传 + `BrowserToolPane` + `StagingBundle` 本地提交/开 PR + 额度一键换引擎。
