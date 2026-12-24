# ADR-043：企业 AI 工作空间内嵌个人工具聚合空间（双层架构与裁剪定调）

> **日期**：2026-12-23
> **状态**：已确认（2026-12-23，主人拍板 D1–D5 及默认首屏/模块保留边界）
> **基线**：`origin/main` `v0.3.53`（`6eda1a36`）
> **配套规格**：[Phase 1 个人工具聚合空间技术规格](WORKBENCH_PHASE1_SPEC.md)

---

## 1. 背景与要解决的矛盾

2026-12 的演进暴露了四个产品与工程上的核心矛盾：
1. **战略定位与实际投入撕裂**：[ADR-037](TEAM_ENTERPRISE_POSITIONING_ADR.md) 将定位定为「200–500 人私有化企业协作空间，写代码只是 P4」；但近期最重投入却在 Harness Hub、Local Codex 会话接管（C1–C7，85 个文件）与多引擎编排上。
2. **算力拓扑与企业多人场景冲突**：当前所有外部 CLI / Harness 都运行在单台主机上并绑定所有者个人订阅，[ADR-042](COMPUTERS_FOR_PEOPLE_ADR.md)（每人一台电脑）已于 2026-12-15 因复杂度过高被迫暂缓。
3. **体量与概念膨胀**：仓库已膨胀至约 79 万行、854 条路由记录、116 个前端页面、13.3 MB 十四国语言字典；「一件活」仍分裂为 `Issues` / `Missions` / `workflow/tasks` / `Proposals` 多套模型；`src/workflow/members/` 的 JSON 全局排它锁在 500 人并发下形成串行瓶颈。
4. **个人高频生产力与企业治理的缺口**：类似 Orca（`stablyai/orca`）的多工具/多 Agent 聚合工作台证明了高频个人生产力的价值，但缺乏企业上下文、团队验收闭环与安全治理；反之，纯企业聊天/知识空间缺乏一线员工每天离不开的多工具生产力。

---

## 2. 修订后的产品定位

> **VortoOne 是自带「个人工具聚合空间」的企业私有化 AI 工作空间：外层管团队协作、排期计划、知识沉淀、团队邮箱与安全合规；内层给每位成员一个高密度、可插拔的多工具工作台。**

- **不再区分「个人版 vs 团队版」两套割裂产品**：一个人使用时，就是「1 人组织 + 1 个个人工具聚合空间」，体验天然同构。
- **双层协同心智**：
  - **外层——企业协作空间（Team Space）**：成员与角色、频道与话题、**统一工作（Work）与交付验收**、**日历协作（团队任务排期、计划与例行工作）**、共享知识库（Wiki）、**团队邮箱**、审批拍板与策略治理。
  - **内层——个人工具聚合空间（My Workbench）**：聚合该成员的 CLI Agent（Claude Code / Codex / OpenCode / Gemini CLI / 内置助理）、PTY 终端、Worktree 与行级 Diff 批注、内嵌浏览器、MCP 与本地脚本；**过程默认私密，成果显式交付，底线受企业策略护栏约束**。
- **默认首屏体验**：记住用户上次停留的空间；**新用户首次打开桌面端默认落入「我的工具台」**，一键可切换至「企业空间」。

---

## 3. 已拍板的五项核心决策

| # | 议题 | 正式决定 | 架构影响 |
| --- | --- | --- | --- |
| **D1** | **个人工具空间运行拓扑** | **默认跑在员工本机 Desktop Sidecar**；同时在协议与数据模型上**为非技术岗位（产品/运营等）预留「服务器轻量托管」模式**（`execution_host: "local_sidecar" \| "server_hosted"`） | 彻底解除单主机算力瓶颈；Desktop 连接远程企业服务器时，始终同时运行本机回环 Sidecar 承接个人工作台；Phase 1 先交付 `local_sidecar`，Phase 3 开放 `server_hosted` |
| **D2** | **Phase 1 首发重心与 Codex C7 处置** | **Phase 1 先打透研发/AI 极客高频流**（Desk + Worktree + 多 CLI 并排 + 原始 PTY/结构化视图切换 + 行级 Diff 批注 + 内嵌 Browser）；**Codex C7 私有桌面进程/socket 并发抢锁接管正式止损** | 工具接入全面收口到标准协议（**CLI PTY + ACP + MCP**）；工作台自己拉起并托管 CLI 会话（复用 `--resume` / 持久会话），原有 C6 本机历史能力保留为「只读导入/派生新会话」，不再追赶第三方 GUI 私有内部协议 |
| **D3** | **企业层保留与减法红线** | **明确保留「日历协作」（团队任务排期与计划）与「团队邮箱」**；空壳仪表盘（`DASHBOARDS_SHOWN = false`）维持冻结不新增投入。同时立即执行三项硬裁剪：<br>1. **14 国语言缩回 `zh-Hans` / `en` 2 种**；<br>2. **退役无客户端调用的旧移动端 v1 / 浏览器 BFF / 旧配对路由**，统一向 `mobile v2` 收口；<br>3. **将 `Issues / Missions / workflow/tasks / Proposals` 收拢为唯一「工作（Work）」概念** | 团队空间收拢为清晰 5 入口：`总览（唯一等你拍板）/ 工作（Work）/ 日历与日程（Schedule）/ 知识库（Wiki）/ 团队与频道`（团队邮箱作为团队协作能力保留） |
| **D4** | **模型归属与企业登录优先级** | 模型策略由企业管理员配置，**支持「强制公司统一网关」与「允许员工 BYOS（自带订阅/Key）」两种模式切换**；企业登录先做**通用 OIDC**，随后接国内办公套件（**飞书 / 企业微信 / 钉钉**） | 本机 Sidecar 启动与每轮执行前校验企业下发的 `PolicyEnvelope`；BYOS 凭据绝不上传企业服务器；通用 OIDC 统一对接 `accounts.external_identity`（ADR-036/041） |
| **D5** | **存储与工程治理纪律** | **个人工具空间所有新状态一律用 SQLite（WAL 模式）**，禁止新增 JSON 文件 + `fcntl` 锁；禁止继续往 `src/web/app_*.py` 堆积领域逻辑；企业成员登记 `space.json`/`accounts.json` 纳入 Phase 3 SQLite 迁移 | 根治并发串行锁与 Web 层膨胀问题；新模块严格通过 `tests/unit/test_layering.py` 与 `tests/unit/test_workflow_boundary.py` 契约门禁 |

---

## 4. 修订与取代的旧决定对照

| 旧决定 | 处置 | 说明 |
| --- | --- | --- |
| **ADR-037 P4**（写代码不再带动路线） | **修订** | 写代码/工具聚合不再是孤立分支，而是作为**个人工具聚合空间（Phase 1 首发形态）**内嵌到企业工作空间中，与企业协作层互为双引擎 |
| **ADR-042**（每人一台电脑，暂缓） | **吸收取代** | 员工自己的 Desktop 本机 Sidecar 天然就是其个人工具运行端，企业只下发策略与做 Pull/Push 桥接；非技术岗位通过 `server_hosted` 轻量托管补齐 |
| **Codex C7 交接计划**（`CODEX_DESKTOP_HANDOFF.md`） | **止损降级** | 不再实现桌面私有进程抢锁与双端同轮共享写入；保留 C6 只读目录/历史查看作为「导入会话」入口，可写开发全面走标准 CLI PTY/ACP 托管 |
| **ADR-034 / ADR-036**（移动端接口收敛） | **加速落地** | 退役无客户端调用的旧移动端 v1 / 浏览器 BFF / 旧配对接口；iPhone 现役仍引用的原生认证与成员收件箱路由保留至迁移完毕，全部新能力只走 `mobile v2` |
| **ADR-012 / ADR-029 / ADR-032 / H3 / H5** | **严格保持** | 安全内核、团队邮箱、个人空间隔离、单家非多租户保持不变 |

---

## 5. 双层信任与数据边界（四条铁律）

1. **Private by Default**：个人工具台的探索对话、终端原始输出、未提交草稿与私人记忆默认仅存本机 SQLite（或 `server_hosted` 下的个人加密隔离目录），企业管理员与其他成员不可见。
2. **Policy Down, Evidence Up**：企业通过签名 `PolicyEnvelope` 约束模型白名单/网关、允许工具类别、沙箱强制与脱敏规则；本机内核 fail-closed 执行；上报企业审计日志默认仅含元信息（`capturePromptContent: false`）。
3. **Zero Credential Leakage**：外部 CLI 永不接触企业登录 Token，亦不可直接向频道发言或合入代码；通过每次运行临时启动的 `127.0.0.1` `BridgeMcp` 只读已 Pull 的上下文并写入本机 `StagingBundle`。
4. **Verified Evidence Only**：所有推送到企业 Work 的交付包，其代码 Diff 与命令/测试退出码必须由运行层从磁盘与真实子进程独立采集，绝不以模型自述作为验收依据（沿用 `ExecutionEvidence` 合同）。

---

## 6. 团队空间信息架构收口

随着个人工具聚合空间升级为与团队空间平级的顶层模式切换（`我的工具台 ↔ 企业空间`），团队空间左侧栏严格收口为 **5 个一级工作区 + 协作名录**：

| 一级工作区 | 收口后的职责 | 说明 |
| --- | --- | --- |
| **总览** | 晴空问候 + 唯一完整的「等你拍板」清单（待审批、待验收交付、待决研讨、卡住的工作）+ 团队动态组件 | 吸收首页、`/waiting`、审批待办、话题目标待办 |
| **工作（Work）** | 团队统一工作看板 / 列表 / 详情与交付验收流；支持一键「Pull 到我的工具台」 | 收拢 `Issues`、`Missions`（话题目标）、旧 `Tasks`、`Proposals` |
| **日历与日程（Schedule）** | 团队任务排期、计划日历（日/周/月/议程）+ 个人/团队例行工作（Routines），与统一 `Work` 排期双向联动 | 明确保留并强化团队排期协作 |
| **知识库（Wiki）** | 团队嵌套文档树 + 规格书/决策备忘/交付沉淀 + 附件；按页授权给工具台 Pull | 合并 `Wiki` + `Drive` |
| **团队（Team）** | 成员、身份组权限矩阵、AI 角色卡与席位、团队邮箱配置、用量与策略概览 | 团队页 + 权限矩阵 + 团队邮箱保留 |

---

## 7. 四阶段实施路线

| 阶段 | 核心交付 | 独立验收判据 |
| --- | --- | --- |
| **Phase 0：定调与止血** | 合入本 ADR 与 Phase 1 规格；`frontend/packages/i18n` 缩回 `zh-Hans` + `en`；退役无客户端调用的旧移动端 v1 / 浏览器 BFF 路由；标记 Codex C7 止损 | `./scripts/ci-local.sh` 全绿；i18n 体积下降 >80%；路由基线干净缩减 |
| **Phase 1：个人工具聚合空间 MVP** | 详见 [WORKBENCH_PHASE1_SPEC.md](WORKBENCH_PHASE1_SPEC.md)：`Desk` + `ToolSession`（Claude Code/Codex/OpenCode/内置助理/PTY/Browser）+ Worktree + 行级 Diff 批注回传 + Tauri 双连接侧车 | 用 VortoOne 自己的工具台完成 VortoOne 的一次真实开发 PR |
| **Phase 2：企业 ↔ 个人桥接与统一 Work** | `BridgeMcp` + 企业 Work/Wiki 一键 Pull + `StagingBundle` 一键 Push 交付卡；`PolicyEnvelope` 下发（公司网关/BYOS 切换）；`Issues/Missions/Proposals` 收拢为唯一 `Work` 并联动日历排期 | 跑通：频道建 Work 排期进日历 → 成员 Pull 到本机工具台 → 多工具完成 → Push 交付卡 → 测试 Agent 核验 → 手机端拍板验收 |
| **Phase 3：企业底座与双托管开放** | `space.json`/`accounts.json` 迁 SQLite；通用 OIDC 登录（随后接飞书/企微/钉钉）；多位管理员与审计导出；开放 `server_hosted` 轻量个人工具环境供非技术成员使用 | 500 人压测 p95 < 50ms；非所有者员工用自己笔记本 Desktop 运行本机工具台连入企业服务并通过策略/审计验收 |
