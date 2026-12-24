# 当前架构与产品定位

核对日期：2026-12-09，源码基线为 v0.3.28（`ff236e65`）之后的 main；定位按 [ADR-037](TEAM_ENTERPRISE_POSITIONING_ADR.md) 更新。本文说明现在的产品是什么、代码各管什么、哪些已退役、哪些还待收敛。具体数据和安全规则以各自的合同文档为准，这里不另写一套。上一版（0.2.60 基线，以「个人研发助手 + 执行收敛六步」为主线）的内容在 git 历史里；那六步已全部合并，相关合同仍有效，见文末链接。

## 一句话定位

VortoOne 是以团队为中心、可以私有化部署的 AI 工作空间：从小团队起步，能长到企业（[ADR-037](TEAM_ENTERPRISE_POSITIONING_ADR.md)，2026-12-09）。团队里有身份组权限、频道与 Mission、共享 Wiki，每个成员有自己的私人助理；一个人用就是只有一个成员的家。关键动作由人拍板，数据、模型和密钥留在客户自己的机器或内网里——本地优先是部署能力，不再用来描述目标人群。

企业层的做法是「一个企业就是一个家，团队和部门在家里面」，不做多租户。企业登录、几百人规模、多位管理员、审计导出与备份恢复这些底座还没有，按 ADR-037 第 7 节的顺序补；补齐前不对外承诺企业功能。

它不是「AI 编码 agent 框架」：写代码是研发团队的一类工作，交给项目登记的开发 agent 与外部 harness 在一次性副本里做。

本阶段聚焦[团队如何持续推进同一件工作](CONTINUOUS_COLLABORATION.md)（ADR-040，2026-12-12）。人可以在频道直接找数字成员，途中补充要求，最后验收同一件工作的最新成果。个人助理负责私人统筹。文中区分了现有路径、已复现的差异和待实现的改造。

## 谁在用、从哪里进

| 入口 | 现状 | 代码 |
| --- | --- | --- |
| Desktop 0.3.x（macOS / Windows / Ubuntu） | 主入口。正式版 `VortoOne` 与开发版 `VortoOne Dev` 同源、按通道隔离 | `frontend/`（Tauri 宿主 `apps/desktop-dev/src-tauri`、外壳窗口 `apps/desktop`、主界面 `apps/web`、设计系统 `packages/ui`），见 [Desktop 架构](DESKTOP_ARCHITECTURE.md) |
| iPhone | 主人与成员的手机：对话、收件箱、审批、推送 | `mobile/ios`，经单独的手机网关进程访问，见 [手机客户端边界](MOBILE_CLIENT_ARCHITECTURE.md)、[成员的手机](MEMBER_PHONE_PUSH.md) |
| IM（Telegram / 钉钉） | 通知与转发；IM 里不能再发起后台开发任务 | `src/im/` |
| 外部 AI 应用 | 作为远程 MCP 服务接入 | `src/web/mcp_server.py`、`workflow/ai_apps`，见 [AI 应用接入](AI_APPS.md) |

后端可以放在两个地方，同一个程序：Desktop 随包启动在这台电脑上，或者装在一台常开的电脑上供多设备连接（[常开主机安装](INSTALL_SERVER.md)）。云端托管的方向已在 [家的位置与成员权限设计](HOME_AND_MEMBERS_DESIGN.md) 里确认，不要把它当作已经实现。

## 主要功能与代码落点

| 功能 | 做什么 | 主要代码 | 决定 |
| --- | --- | --- | --- |
| 私人助理与主对话 | 所有者用主助理，每个成员有自己隔离的私人助理和个人空间；分级长期记忆，候选记忆由本人确认 | `agents/agent_loop.py`、`gateway/agent_session.py`、`memory/`、`workflow/members/personal_space.py` | ADR-012、ADR-032 |
| 成员与身份组 | 邀请、加入审批、身份组与四档办事级别、注销、改邮箱 | `workflow/members/`、`web/app_members.py`、`web/member_auth.py` | ADR-019、ADR-023、ADR-025、ADR-030 |
| 频道、话题、私信 | 成员和 agent 一起讨论；agent 在频道只用团队安全工具，不自动回答 | `workflow/members/channels.py` 等、`web/app_channel_*.py` | ADR-021 |
| 话题目标（原 Mission） | 所有者或成员给话题设目标，负责的 agent（原生或 Harness Hub 的团队 agent）自动推进，到拍板、交付、额度用完或 10 步停下；拍板人是所有者、设目标的人和被点名的「决定」成员。Desktop 在团队话题「⋯」、`/mission` 或话题页「设目标」里设，设好即开始。iPhone 在话题顶部看进度、开始暂停继续停止，在话题里的拍板卡、交付卡拍板和验收（`/api/mobile/v2/goal`、`goals/*`，`V2/Messages/GoalViews.swift`）。台账与接口沿用 `mission_*` 的名字；加入申请、建议、表态和写代码 Mission 的接口与表已删（7d） | `workflow/members/mission_*.py`、`web/app_missions.py`、`agents/tools/mission.py`、团队工具 `goal_*` | ADR-022、ADR-038 第 7 步 |
| agent（专员）与派活 | 登记的 agent 与岗位；改代码交给项目的开发 agent（OpenCode / Codex），在一次性 worktree 里做，落 `vorto/*` 分支 | `workflow/staff/`、`agents/staff.py`、`agents/team_engines.py` | ADR-013、[专员设计](STAFF_DESIGN.md) |
| 例行工作与通知 | 定时与 webhook 触发的例行工作、巡检、早晚报；通知由代码按收件人送到 Desktop、手机、IM，支持安静时段 | `scheduling/`、`web/app_notice_inbox.py`、`web/app_member_push.py` | ADR-026、ADR-032、ADR-033 |
| Wiki、看板、日历、团队邮箱 | Wiki 可按页开放给 agent 读、Mission 验收存进 Wiki；邮箱只读加草稿，只在所有者发起的事里用 | `workflow/wiki.py`、`web/wiki_agent_tools.py`、`web/app_board.py`、`web/app_calendar.py`、`web/app_mail.py` | ADR-027、ADR-028、ADR-029 |
| 连接的电脑与浏览器 | 多台电脑接入，目录、浏览器、桌面控制逐项授权；服务器本机浏览器只给所有者发起的事 | `web/routers/computers.py`、`devices/`、`browser/` | ADR-020、ADR-031、[连接的电脑](CONNECTED_COMPUTERS.md)；每人一台或共用的提议见 [ADR-042](COMPUTERS_FOR_PEOPLE_ADR.md)（2026-12-15，收敛期间暂缓） |
| 用量与花费 | 按登记价格折美元，可给成员设每月上限，另有花费总闸 | `web/app_usage.py`、`llm/` | ADR-024 |
| 外部 harness 与开发交付 | Harness Hub 登记本机的 Codex、Claude Code、OpenCode 等外部 CLI/ACP 引擎；主助理可切换到外部 harness 并保留原生会话；项目登记、交付分支 diff、跨 harness 交叉审查、交付为推送分支并开 PR（没有远端的仓库才本地合入，且不合进默认分支）、订阅额度看板（全局「编码用谁/审查用谁」路由已按 ADR-038 删除，分工看角色卡）；用 Harness Hub 绑定的专员（含 Claude Code）能进团队频道、被 @ 时在话题里回答，但本机外部引擎算所有者的个人订阅，只有所有者能叫，成员须所有者标成共享才能用：所有者在 agent「设置 › 谁可以对话」里打开「共享你的订阅」，先确认订阅条款允许，开关记团队审计（`plans_shared`，接口 `PUT …/agents/{id}/plan-sharing`，2026-12-15）；个人 Codex 和写代码的 agent 没有这个开关，共享后成员按各自的办事级别和这个 agent 的受众叫它，席位排班和话题目标仍不选它（ADR-038 第 10 条，`workflow/staff/roles.py:local_subscription`）；频道里被叫到的 Claude Code 与 ACP 引擎（opencode / gemini-cli / qwen-code）专员经每次运行开一个的临时本机 MCP（只听 127.0.0.1、随机令牌、跑完即关）拿到团队工具：看分工、读话题、发言、交接、请人拍板，一次最多发 5 条（合同 `agents/team_tools.py`，办事 `web/app_team_tools.py`；Claude Code 走 `--mcp-config`，ACP 走 `session/new` 的 `mcpServers`，只交给声明支持 HTTP 的框架；个人 Codex 走 `-c mcp_servers.vortoone_team=…`，令牌经环境变量、免审批、`enabled_tools` 按角色放行，运行前实测沙箱命令连不上这个端口）；规格书与交接（ADR-038 第 3 步）：产品角色的 agent 用 `draft_spec` 把规格书写进 Wiki「规格书」文件夹（固定五栏，只新增版本，`workflow/specs.py`、`wiki.agent_write_page`），`submit_spec` 在话题里贴批准卡；所有者批准后以所有者身份在目标频道（频道卡「交接到」，批准时可改）发一条带规格全文和验收标准的根消息开出新话题、贴交接卡，并叫该频道角色是「开发」的 agent 开工；退回由所有者在原话题写理由并叫写规格的 agent 改（`web/app_specs.py`、`workflow/members/spec_cards.py`，接口 `channels/{id}/spec-cards/{id}`）；开发在交接话题里发现规格有问题用 `request_spec_change`（只在交接话题里给）贴变更请求卡，所有者转给产品（在规格书原话题里叫写规格书的 agent 改出下一版）或写理由不改；同一页的新版批准后发在原交接话题里、不另开话题，并叫开发按新版继续（接口 `channels/{id}/spec-changes/{id}`）；话题里写代码（ADR-038 第 3 步第三部分）：固定项目的开发 agent 能进团队频道，但在频道里只有所有者能叫；被叫到时照旧在一次性项目副本里改、不执行命令不联网，框架跑项目测试、落 `vorto/team-*` 本地分支，回答带一张交付卡（分支、提交、改动文件、框架的测试结果，不取 agent 自述）；同一话题再叫它就接着这个话题最新交付的分支改，旧卡作废；所有者在卡上点「推送并开 PR」，推之前核对分支还停在测过的提交上（`web/app_deliveries.py`、`workflow/members/delivery_cards.py`，接口 `channels/{id}/delivery-cards/{id}`）；测试与验收：规格书交接话题里出现交付卡后，框架以所有者身份请这个频道里角色是「测试」的 agent 检查（每次交付只请一次），它用 `read_delivery`（只在所有者发起的运行里给，读 diff 与框架的测试输出）和 `report_verdict`（只给测试角色，必须逐条覆盖交接卡的验收标准）给结论；是否通过由代码算（每条都过且框架测试不是没通过）；所有者只在通过时能验收，验收后规格书原话题收到「已交付」，不通过可退回开发、开发在同一话题接着分支改（`web/app_verdicts.py`，接口 `channels/{id}/verdicts/{id}`）；agent 叫 agent（ADR-038 第 4 步）：agent 发的消息（团队工具发言、交接，或最终回答）里 @ 了别的 agent，按角色卡「交给谁」的两个方向放行（频道牵头人是 agent 时可叫本频道任何 agent，没写卡的不放行，主助理不被 agent 叫），被叫的 agent 仍按这件事最初发起人的身份核对与收窄（任务上记 `channel_mention_agent`，权限仍按 `channel_mention_by`），读到的叫它的话是外部内容；同一话题里最后一次有人说话之后 agent 被 agent 叫起来满 6 次（框架交付后请测试也算一轮，框架以所有者名义代发的不算有人说话）就暂停，话题里发一条请频道牵头人（是人时）/ 发起人 / 所有者看一眼，有人说话就归零（`web/app_agent_calls.py`、`workflow/members/agent_relays.py`）；agent @ 所有者时推到所有者手机（按话题去重、守安静时段、不带原文），成员被 @ 走成员推送巡检，同一轮里同一话题的几次 @ 合成一条；席位与排班（ADR-038 第 5 步第一部分）：事情交给角色时（交接写角色、规格书交接给开发、交付后请测试）不再把这个角色的 agent 全叫起来，而是挑一个席位：不是所有者发起的事跳过所有者个人订阅和写代码的席位，角色卡开了「换一家」（`crossVendor`）的席位和交付方同一家就跳过，本机记账额度用完的跳过；剩下的按「手上没活 → 订阅先于按量付费（原生 agent）→ 最先刷新且有剩余的窗口 → 剩得多」排，挑不到时在话题里说明；点名 @ 不经排班（`web/app_seats.py`，额度读 `harness_quotas.seat_quota`，频道里 harness 专员的用量记到工作区 `usage_root`）；用量与频道上限（第 5 步第二部分）：频道里 agent 的外部 harness 回合也记进每日用量台账（来源是那件事，模型名 `harness:<引擎>` 不在价格表里，只记 token 不算钱），用量条目带上所在频道；所有者可给频道设每周（周一起，UTC）美元上限，默认不设，到了上限这个频道里不再派新的 agent 活（`usage_month.check_channel`，在 `StaffService.assign` 统一检查；只算填了价格的按量付费，主人 2026-12-10 定）；每周用量报告 `GET …/usage/weekly` 按频道、角色、引擎分，列出到点作废时还有剩余的订阅额度窗口（`harness_quotas.expired_windows`，目前只有 Claude Code 的窗口有记录），界面在「设置 › 用量 › 概览」的「本周用量」，频道上限在「人员 › 上限」；每周一 9 点后巡检推给所有者一句上周摘要（`scheduling/weekly_usage.py`，摘要由 Web 登记）；额度用完换席位（第 5 步第三部分）：频道里被叫的 agent 做到一半额度用完（harness 回合返回限流，或开发 agent 的本机 CLI 报额度用完），任务上记 `quota`，框架按它的角色在频道里用同一套排班挑同角色另一个席位接手原来那条消息，话题里留一句「X 的额度用完了，Y 接手接着做」；同角色没有能用的席位就挂起，话题里说预计多久后接着做，到点再挑一次（原席位恢复了就在同一条任务上开新一轮），最初挂起后等满 24 小时停下；接手和接着做都按最初发起人重新核对权限、受频道每周上限约束；额度用完的那件事不再另发「没能完成」（`web/app_seat_handover.py`、`workflow/members/seat_waits.py`、`StaffService.resume_after_quota`）；开发 agent 额度用完时副本里做到一半的改动按话题存成检查点，同一话题里下一位开发 agent 在新副本上先放回去再接着改，交付后清掉（`agents/checkpoints.py`，通用能力）；双 harness「构建 → 校验 → 审查」流水线已拆掉（ADR-038 第 4 节第 7 条：写代码改成话题里开发、测试、审查角色之间的合作，额度挂起与检查点见上），连同 Desktop 的「双引擎协作流」、iPhone 的「协作流」和 6 条接口；旧的运行记录 `dual_pipeline_runs.json` 留在状态目录里不读；个人 Codex 进团队频道（主人 2026-12-10 定）：只有所有者能叫（`initiators.require_personal_codex_channel`，派活和开跑前都核对），频道里不用私聊会话、附件和天气，每次重新开始，只从话题拿上下文；回答在空的临时目录里只读运行并拿团队工具（`staff._execute_codex_in_channel`，能当测试、产品席位），绑了项目的照开发 agent 在一次性副本里改，交付由框架跑测试；隔离靠 Codex 的权限配置并在每次运行前实测；额度用完能被认出，换席位、挂起与检查点照旧 | `agents/harness_registry.py`、`harness_sessions.py`、`harness_review.py`、`harness_quotas.py`、`team_engines.py`；接口在 `web/routers/app_api/workspace.py` 的 `harnesses`、`projects` | H13、ADR-037（P4：研发团队的一类工作，不以它带动路线） |
| 分工表（ADR-038 第 1 步） | 每个人、每个 agent 一张角色卡（负责什么、做完交给谁、请谁拍板；内置产品/开发/测试和只给人的所有者），每个频道一张频道卡（侧重、允许做什么）；全家可读、只有已认证的所有者能改；agent 在频道里被 @ 时把本频道的分工作为可信说明读到。只是展示与分工，不是权限 | `workflow/members/team_cards.py`、`web/app_team_cards.py`；接口 `ORG/team-cards`；界面在团队页「分工」 | ADR-038 |
| 结构化研讨（ADR-038 第 6 步） | 话题里发起：2～3 位作者各自写（回答由 `web/app_discussions.py` 截下，都结束才一起贴出）→ 内置「评审」角色当红队用 `report_critique` 逐条挑刺 →（两轮时作者回应）→ 汇总人用 `submit_memo` 写决策备忘（每份方案都要被引用，存进 Wiki「决策备忘」）→ 所有者或发起的成员拍板，再请产品 agent 写规格书。台账 `workflow/members/discussions.py`，接口 `/api/app/.../channels/{id}/discussion-plan`、`discussions`。一次最多叫 12 次 agent，不计入 6 轮刹车。Desktop：话题「更多」菜单里发起（`components/specs/StartDiscussionDialog.tsx`），消息 `meta.specCard.kind` 为 `discussion` / `memo` 时显示研讨卡和拍板卡（`DiscussionCard.tsx`）。iPhone：消息里有研讨卡、拍板卡时取 `/api/mobile/v2/discussion`，拍板、退回、停止走 `/api/mobile/v2/discussions/*`（内部桥只放读和这三个动作，发起和人选推荐不经手机），卡片在 `mobile/ios/VortoCodeMobile/V2/Messages/DiscussionCardView.swift` |

## 后端结构

```mermaid
flowchart LR
    D[Desktop] -->|/api/app/*、/ws| W[web 层<br/>接口 + 新版 Desktop 的业务装配]
    P[iPhone] -->|/api/mobile/*| M[手机网关进程]
    IM[IM] --> G
    M --> G
    W --> G[gateway<br/>会话装配 · 队列 · 事件流 · 审计]
    G --> A[agents<br/>回合循环 · 工具运行层 · 安全内核]
    W --> F[workflow<br/>成员 · 频道 · Mission · agent · 任务]
    A --> F
    S[scheduling<br/>例行 · 巡检 · 通知] --> G
    A --> X[执行适配<br/>内置 · ACP · 外部 CLI]
```

| 层 | 职责 | 边界 |
| --- | --- | --- |
| `frontend/`、`mobile/` | 界面与输入 | 只声明身份与能力，放行由内核判定 |
| `src/web/` | Desktop 的 `/api/app/*`、手机路由、MCP、制品页 | 下层不得导入 `src.web` |
| `src/gateway/` | 会话装配、回合排队、事件回放、审计 | 新业务模块不往这里放 |
| `src/agents/` | 模型回合、工具运行层、确认门、污点、能力档案、执行适配 | 安全核心七个模块不得导入上层，`tests/unit/test_layering.py` 钉住 |
| `src/workflow/` | 成员、频道、Mission、agent、任务台账 | 外层只用公开名字，`tests/unit/test_workflow_boundary.py` 钉住 |
| `src/scheduling/` | 定时、例行、巡检、通知台账、中转巡检 | 无人值守档 fail-closed、不给出网工具 |
| `src/llm/` | OpenAI 兼容端点、角色路由、备用中转、用量 | 角色端点不借用别家的密钥 |

安全内核（确认门、污点、能力档案、记忆写入策略、沙箱策略）的规则见 `CLAUDE.md` 的「安全内核」一节。执行适配的合同见 [执行合同](EXECUTION_CONTRACT.md)、[Agent 核心控制适配](AGENT_BACKENDS.md)、[工具运行层](TOOL_RUNTIME.md)：`agents/backends/entry.py` 的 `execute_once` 给开发 agent 做一次性执行（交回已有 Codex 会话的 `control_existing` 已随 ADR-035 删除）。

两处现状要知道，它们是历史原因，不是要照着学的样子：

- **新版 Desktop 的业务装配写在 web 层。** `src/web/app_*.py` 约 54 个文件、1.3 万行，加上 `routers/app_api/` 约 1.1 万行。领域状态大多在 `workflow/`，但不少规则直接写在 `app_*.py` 里。
- **手机和 Desktop 是两套接口。** Desktop 走 `/api/app/*`，iPhone 走 `/api/mobile/native` 等路由，并由单独的手机网关进程（固定发布快照，需要单独发版，见 [运维指南](OPS.md)）提供。同一个功能常要在两边各接一次。

## 已退役

| 时间 | 退役内容 | 依据 |
| --- | --- | --- |
| 2026-10-17 | 终端 TUI；浏览器对话台（`/agent`、PWA、`/artifacts` 画廊） | — |
| 2026-10 | 61 条没有任何前端调用的旧接口 | — |
| 2026-11-30 ～ 12-01 | 旧 v0.2 Desktop 及其独用的约 165 条接口（工作台、终端、命令运行、开发计划、目标、旧员工页等）；手机钥匙审批与记忆候选先迁到 0.3.x | ADR-015 W2 |
| 2026-12-01 | 隔离 dev 流水线（`dev_auto` 等）、后台开发任务、派活到常驻电脑项目运行时（8082）、无头 `vc agent` | ADR-015 W3 |
| 2026-11 | `plan / build` 两种模式；各入口的回合前后收到一处 | 框架研判 §5.3、§4.2 |
| 2026-12-04 | 非代码流水线的工序与人批：`vortoone-runtime pipeline`、审批台 `/review`、`/api/pipelines`、IM 的 `/pipe` `/ok` `/no` `/later` `/go`；信号采集、渠道数据与早报保留 | 收敛第二轮 |
| 2026-12-04 | 委派任务上的模型画像、继续/换模型评估与候选成本比较：agent 工具 `task_model_profiles`、`task_model_assess`，评判器角色 `assess`，`workflow/tasks/model_comparison.py`；每轮用量记录（`model_observations`）保留 | 收敛第二轮 |
| 2026-12-04 | 委派任务之间的依赖与显式推进（`depends_on`、`task_release`、`task_reconcile`、`/api/delegations/{id}/release`）、链式累计额度（`chain_limits`）、大台账覆盖扫描与归档/退役（`task_scan`、`vc coverage-*`） | 收敛第二轮 |
| 2026-12-04 | 任务下派服务 `/api/delegations`（7 条路由）、`DispatchService`、主 Agent 工具 `task_answer`；`/api/task-inbox` 保留 | 收敛第二轮 |
| 2026-12-04 | 小件：外部 CLI 的流水线「实现 / 审查」角色（`ExternalWorkerAgent`、角色表、实验开关、冷却、`VORTO_QUESTION` 提问约定）；内核 `kind="cli"` 装配及契约表里那一列；只有测试在引用的 `agents/bounded_check`、`HardBudgetedLLM` 与 `memory/base`；`pyproject.toml` 版本号与正式版 Desktop 对齐（0.3.22，测试核对两处一致） | 收敛第二轮 |
| 2026-12-04 | 开发流水线残留的写入路径：目标提交成开发任务（`goal_submission`）、开发任务恢复（`TaskRecovery`）、开发提问与答复（`DevelopmentQuestions`、`agents/task_questions.py`）；旧开发任务与计划只读保留 | 收敛第二轮 |
| 2026-12-05 | Desktop 前端里没有后端、已定不做的功能：使用统计开关、Jev 钥匙（设置卡片、帮助页、偏好窗口入口）、停下的回复「继续」与跳过的补答「仍然回答」 | 收敛第三轮 |
| 2026-12-05 | 网页推送（Web Push）：浏览器订阅、通知 Service Worker（`sw.js`）、「要不要开通知」提示、通知设置里的「这个浏览器」，以及后端 `/api/app/push/*` 三条路由；Desktop App 的系统通知与 `?open=` 打开通知照常 | 收敛第三轮 |
| 2026-12-05 | 后端一律拒绝、主人已定不做的 Desktop 入口：agent 权限页与新建 agent 里改连接器级别、选仓库、选应用的控件（后端从没接受过这些写入，权限来自岗位，改要让助理提变更；页面改为只读）；「删除这个家」的设置卡片、账号页按钮、首次设置菜单与对话框，以及后端 `ORG/deletion` 三条路由；Postgres 数据库的连接器目录项、连接流程、agent 页数据库卡片，以及后端 `ORG/databases` 与 agent 的 `databases` 共 8 条路由 | 收敛第三轮 |
| 2026-12-05 | 第四批后端一律拒绝、主人已定不做的入口：GitHub App（连接器页卡片与服务器卡片、连接流程里装 App、核对 GitHub 组织、技能安装「从已连接的 GitHub 选」、导入页粘 GitHub 链接、例行工作的事件 webhook 设置、GitHub 通知的「请它回答」）、官方连接器目录的 key 连接与 OAuth（含 Desktop 授权回跳页 `/desktop/connector` 与回跳提示）、Composio 一键连 Gmail/Outlook 与用量行、S3 存储（存储页改为只读显示存放位置）、新建第二个空间、切换同浏览器的其它账号、agent 页「免审批合并」，以及后端对应的 27 条路由；自定义 MCP 连接器、IMAP 邮箱、Wiki 的 GitHub 导入照常 | 收敛第三轮 |
| 2026-12-05 | 例行工作表单里后端从不接受的触发方式：按事件（Sentry / GitHub / 任务 / 部署）、收到邮件、MillionSend 邮件三种选项、对应模板（新邮件、新任务、新 PR）、「需要 webhook」状态与相关文案 | 服务端只认按时间、一次性和 webhook 三种触发（`_routine_schedule` 其余一律 `routine.trigger_unsupported`，校验保留），也从不返回别的触发类型；Desktop 只保留这三种 |
| 2026-12-06 | 「谁来思考」里保存一定失败的写入：模型选择器的思考强度、详细设置里的思考强度与上下文长度（模型选择器和对话框里的「更多设置」）、新建 agent 时的上下文长度；个人 Codex 与按电脑订阅思考的 agent 不再从模型选择器改；主助理只在服务端允许（Desktop 自带的服务）时可改模型，其余显示「在服务器设置里配置」 | 服务端没有 `PUT …/agents/{id}/brain`；能保存的只有 `PATCH …/agents/{id}` 的 `model`（主助理限 Desktop 自带的服务）。换账号、换电脑、订阅那套写入留给连接电脑线 |
| 2026-12-06 | 服务端规则固定、一律回 409 的开关：Mission 转交与 Mission 设置里改模型（改为只读显示 agent 的模型）、频道卡片「存进 Drive」、制品共享对话框里改谁能看（对话框只显示谁能看和复制链接）、频道成员菜单里 agent「怎么回答」、右手代批设置卡；还有早已隐藏的 agent 口吻、agent 页「以后都允许」规则卡、保险库条目「移到团队/个人」；以及后端对应的 11 条路由 | 这些规则是定了的（Mission 只归所有者、卡片跟着话题、制品不另外共享、agent 只在被 @ 时回答、助理不能自己批自己的提议、口吻在 agent 设置里、没有放行规则、保险库没有文件夹），服务端从不接受改动 |
| 2026-12-06 | 早已隐藏、服务端一律拒绝的两项：agent 分组的编辑（侧栏、团队视图、团队列表菜单里的新建/改名/删除/排序/拖动与负责人替补选择，agent 页的分组选择）和审批卡片上的「以后都批准」；以及分组编辑的 4 条后端路由 | 分组就是登记的部门，调整要经提议；服务端从不下发 `directAgentGroupEdits` 和 `approveAlways`。分组仍只读显示；审批接口对 `always: true` 回 400 的校验保留 |
| 2026-12-06 | 点了一定失败的三处 Desktop 入口：团队地图里把 agent 拖到别的频道（拖到上级保留）、反馈对话框的附件、设置「导入和导出」里的导出下载；以及后端只会拒绝的 3 条路由（`team/channel-move`、反馈附件上传与删除） | 频道在 agent 设置里改，反馈只收文字，服务端从来没有导出路由。导入保留：服务端不支持整包导入时文件与粘贴路径已隐藏，「用 MCP 连接」由 AI 应用经远程 MCP 建 agent，可用；设置分区随之改名为「导入」 |
| 2026-12-06 | 从别的应用导入 agent 整块删除：设置「导入」分区、新建 agent 页与新建对话框里的导入入口、团队页与模板库里通往导入的链接、7 个应用的文件解析器与「用 MCP 连接」引导、早已没有页面引用的引导流程团队来源步骤、帮助页「Bring your agents」；以及后端只会拒绝的 3 条 `imports` 路由 | 文件与粘贴路径服务端从未支持（整包导入固定关闭、接口一律 409），VortoOne 卡片依赖的工作空间导出也不存在；「用 MCP 连接」只是一页说明，接上远程 MCP 的 AI 应用照样能建 agent。Wiki 与技能导入不受影响。`auth-config` 仍发 `workspaceBundleImport: false`，因为旧版 Desktop 缺这个字段会当作打开 |
| 2026-12-06 | 服务端只会回 404/409 或空的 18 条路由，连同 Desktop 里调用它们、但服务端从不下发数据所以永远不出现的部分：对话里的反馈提议行、高花费工作提议卡、周报卡、日程提议卡、工作空间操作卡；日历的提醒、日程提议与接受/拒绝邀请；提议卡上的「撤销」；任务与例行工作的「现在接着做」；提前批准的「撤回」；记忆的「退回」客户端方法 | 这些能力服务端都没有（不发反馈提议、高花费提议、周报条目、日程提议与操作卡，日程没有邀请，消息没有操作回执，额度等待不跳过，审批都当场问，记忆不留旧版本）。日历区间仍回空的 `reminders`/`proposals`、日程仍回空的 `rsvp`，给已安装的旧版 Desktop。互动块（`blocks/*`）另走一个 PR |
| 2026-12-06 | 互动块（ADR 0113 的 LiveBlock/SpecBlock）整块删除：Desktop 的互动块卡片与查看、`@vortoone/ui/blocks/spec`/`expr`、块页面工具包、共享状态与随机抽取的客户端方法、`block.state` 实时事件、制品种类 `block`；服务端 `blocks/{id}/state`（GET/PUT）与 `blocks/{id}/draw` 三条只回 404 的路由 | 服务端从不生成 `block` 制品，也没有共享块状态。频道里的投票与选择卡保留（各有自己的接口，回复走 `artifacts/{id}/reply`） |
| 2026-12-06 | 团队模板库整块删除：模板库对话框（首次使用卡「选你的 agent」、没 AI 时右手卡上的按钮）、引导页里已无人引用的业务类型与团队两步、`agents.teamTemplates`/`applyTeamTemplate` 客户端方法；服务端 `team-templates` 列表（只回空）与 `team-templates/{id}/use`（只回 404）两条路由 | 服务端没有现成的团队模板，对话框打开后一直转圈。首次使用卡的「选你的 agent」改为打开新建 agent 对话框（里面有现成的起步角色） |
| 2026-12-06 | 「它替你做了什么」（`agents/{id}/for-you`）：只回空列表的路由与 Desktop 里没有任何界面调用的客户端方法、hook 和类型 | 服务端没有替人整理的清单，Desktop 也早已不显示这一块 |
| 2026-12-23 | ADR-043 Phase 0：12 种非中英界面语言字典与帮助页（`pt-BR/es/fr/de/it/nl/ja/ko/id/tr/pl/ru`，缩回 `en` + `zh-Hans`，旧存档语言读取平滑回退英文）；15 条无客户端调用的旧移动端 v1、旧配对与浏览器 BFF 路由（`/api/mobile/v1/*`、`/api/mobile/pairing*`、`/api/mobile/devices*`、`/api/mobile/account/login`、`/api/mobile/browser/{bootstrap,snapshot,logout}`），保留 `/api/mobile/browser/status`、`/api/mobile/account/callback`、`/api/mobile/native/*`、`/api/mobile/member/*` 与 `/api/mobile/v2/*` | 按 [ADR-043](PERSONAL_TOOL_SPACE_ADR.md) 止血，为企业空间内嵌个人工具聚合空间（[Phase 1 规格](WORKBENCH_PHASE1_SPEC.md)）清理维护负担；日历协作与团队邮箱保留 |

`.vortoone/dev_plans/` 等旧数据只读保留。新增接口前先确认有前端会调用它。

## 冻结与闲置

| 内容 | 现状 |
| --- | --- |
| ADR-008 冻结的任务协作模块（`continuations`、`check_reports`、`dashboard`，约 540 行） | 不加功能，只修安全问题和明确的 bug；仍挂在旧派活与委派路径上 |
| 旧任务台账与临时团队（`workflow/tasks`、teams） | 常驻主机上最后一次写入在 2026-11-04；新的协作走频道、Mission 和 agent |

## 待收敛（需要主人拍板）

按价值排序，每一项单独决定、单独做：

0. **企业底座**：已定 [ADR-037](TEAM_ENTERPRISE_POSITIONING_ADR.md)（2026-12-09）。第 1 步压测已完成（2026-12-09，见 ADR 第 9 节）：200 人现有存储够用，500 人能跑但余量小，瓶颈是读写都走成员登记的全局排它锁并整份解析，不是文件大小；暂不迁存储，要上 500 人时先改读路径（共享锁或按修改时间缓存）。下一步做企业登录、多位管理员（已定 [ADR-039](MULTI_ADMIN_ADR.md)，2026-12-12：一个所有者可转让，管理员是持有管理权限项的成员）、审计导出、备份恢复、离职交接与凭据加密。
1. **手机改用 Desktop 的接口**：iPhone 逐步改走 `/api/app/*`。已定 [ADR-034](IPHONE_APP_API_ADR.md)（2026-12-04）：32 个手机接口只有员工动作一组能直接换，所以先把 Desktop 没有的功能从手机上删掉，只留登录、推送、主要聊天和批准；手机网关保留为公网边界。该方案已被 [ADR-036](MOBILE_PLATFORM_V2_ADR.md)（2026-12-06，统一登录薄平台与移动端 2.0）修订替代：手机经 Mobile Gateway v2 白名单复用 `/api/app/*`，网关仍是不执行的公网边界。
2. **「一件活」的概念收拢**：任务台账、临时团队、agent 派活、Mission、频道任务、看板、目标、流水线并存。流水线已退役（2026-12-04）；ADR-008 冻结功能里从没用过的模型对比、任务依赖、链式额度与覆盖扫描已删（2026-12-04），手机下发与派活台账（含目标自动推进、自动审核、语音记任务）已删（2026-12-05）；临时团队（ADR-014 任务小组：协调人、小组工具、调度器）同日删，开发 agent 仍用原来的一次性副本与外部框架（`agents/team_delivery.py`、`team_engines.py`）；个人目标保留（记录、单次提醒、Desktop 目标页）。
3. **Codex 监管**：已定 [ADR-035](DECISIONS.md)（2026-12-05）整体退役。服务端、Desktop 与 iPhone 上的 Codex 动作界面都已删除（#1268、#1269）；个人 Codex agent 和用 Codex 写代码的开发 agent 不受影响。
4. **小件**：界面文案 14 种语言已按 ADR-043 Phase 0（2026-12-23）收口为中/英两种。其余小件已于 2026-12-04 清掉（见上文退役表）；常驻主机上只剩两个定时任务的项目服务同日停用，那两个任务改由系统定时器运行，失败照旧推送给主人。

web 层业务装配的问题不单独搬家：纯移动不算收敛，等拆具体功能时顺手挪到 `workflow/`。

## 继续阅读

- [技术决策记录](DECISIONS.md)：ADR-010 起与当前产品相关。
- [框架研判](FRAMEWORK_REVIEW_2026-11.md)：持续记录的问题与修复顺序。
- [企业 AI 工作空间内嵌个人工具聚合空间（ADR-043）](PERSONAL_TOOL_SPACE_ADR.md)、[Phase 1 个人工具聚合空间规格](WORKBENCH_PHASE1_SPEC.md)
- [产品定位转向团队，面向企业](TEAM_ENTERPRISE_POSITIONING_ADR.md)、[每人一个私人助理](PER_USER_ASSISTANTS.md)、[成员的手机](MEMBER_PHONE_PUSH.md)、[家的位置与成员权限设计](HOME_AND_MEMBERS_DESIGN.md)
- [Desktop 架构](DESKTOP_ARCHITECTURE.md)、[设计规范](DESIGN_SYSTEM.md)、[只用 Desktop 上手](GETTING_STARTED_DESKTOP.md)
- [专员设计](STAFF_DESIGN.md)、[执行合同](EXECUTION_CONTRACT.md)、[Agent 核心控制适配](AGENT_BACKENDS.md)、[工具运行层](TOOL_RUNTIME.md)
- [记忆系统](MEMORY_SYSTEM.md)、[模型分工](MODEL_ROUTING.md)、[环境变量](ENVIRONMENT.md)、[运维指南](OPS.md)
- [历史架构设计](ARCHITECTURE.md)：早期蓝图，里面很多子系统已删除，别照着写代码。
