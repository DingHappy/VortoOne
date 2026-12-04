# Agent 与任务协作机制

> 当前实现：一个会话主 Agent + 按需委派的角色子 Agent + 隔离开发工具。
> 早期固定五角色批处理流水线已经退役；本文描述当前运行路径。

维护入口：[当前架构与调用地图](CURRENT_ARCHITECTURE.md#当前结构与维护入口) 区分当前路径与已确认的迁移目标。
模型服务、Agent 执行器和工具资源各自有合同；执行器能力声明不授予岗位权限。统一执行报告与薄入口
按该文档第 1～6 步推进；一次执行和已有会话控制在同一薄入口模块保留各自生命周期，现有 Desktop
消费者复用共同报告解码。各步 PR 状态见原表，现有任务、确认门、资料边界和恢复规则保持，不能把源码合并当成已发布产品。

Desktop本地模型交付补充（2026-10-08）：内置Gateway现在包含锁定的OpenAI兼容工具客户端，
原sidecar smoke校验SDK构造与服务健康；CLI仍按原llm可选依赖安装。只读运行包诊断
`vortocode-runtime model-capabilities`不发送推理；模型列表、真实推理与工具验收分别记录。
默认客户端消费启动器的端点/Key对，显式空Key本地角色不借云端凭据。

## 模块边界

| 模块 | 职责 | 不承担的职责 |
| --- | --- | --- |
| `agents/tool_arguments.py` / `Tool.argument_schema` 与 `required_args` | 本机显式类型、必填、枚举、范围和列表合同的有界纯校验；由 ToolRuntime 在授权与执行前调用；[工具合同](TOOL_RUNTIME.md) | 完整外部 JSON Schema、参数修复、默认值注入、权限授予或执行结果验收 |
| `workflow/workbench/skill_learning.py` / 原 PersonalSkills | 原派活证据绑定的手动技能草稿、差异审核与停用保存，沿用原锁和版本启用；[学习审核](SKILL_LEARNING.md) | 模型提炼、自动学习/启用/重试、新任务库、独立账号身份或权限委托 |
| 原 Tool 的 `ToolResource` / `gateway/session_resources.py` | 当前 WS 会话已装配资源的有界只读投影，复用原连接代次；[资源总览](SESSION_RESOURCES.md) | 凭据读取、设备发现/连接、工具执行、批准、资源数据库或新注册表 |
| `agents/confirmation_context.py` / 原网站 BrowserSession | 当前工具链的确认展示与真实回合标识，任务内网站接管及本回合拒绝去重；[接管合同](WEBSITE_HANDOFF.md) | 批准决定、任务库、新执行循环、通用凭据管理或后台自动恢复 |
| `gateway/execution_identity.py` / `workflow/workbench/resident_projects.py` | 原持久实例的启动收据与宿主固定目标，原任务路由/派活核验；[身份合同](RESIDENT_EXECUTION_IDENTITY.md) | 受限授权凭证、跨宿主发现、任务库或新的执行循环 |
| `devices/android.py` / `android_ui.py` / `android_state.py` / `agents/tools/android.py` | Android 已有会话传输、原生 UI 投影、设备独占和待核对占位、原确认门；[Android 插件](ANDROID_SESSION_PLUGIN.md) | 创建设备会话、安装/启动应用、任意 Appium 命令、跨主机凭证同步或另一套任务循环 |
| `browser/backend.py` | 受信任宿主注入的浏览器驱动合同、版本与模式声明，原 CDP 默认实现；[可插拔能力](PLUGGABLE_CAPABILITIES.md) | 权限授予、插件安装/代码发现、原生设备协议、第二套工具注册表或任务循环 |
| `browser/connections.py` / `browser/page_privacy.py` / `agents/tools/website_browser.py` | 本机工作区网站授权、专用目录租约、人工登录接管及原确认门；[网站与设备合同](WEBSITE_CONNECTIONS.md) | Cookie 同步、通用凭证保险箱、原生手机 App、第二套任务循环或自动重试网站提交 |
| `gateway/im_service.py` / `im_registry.py` / `im_host.py` / `im_input.py` / `im_input_store.py` | 原单入口与 Project 的 N 入口只读托管、账号级原生事件记录、原 SessionStore/SessionActors 准入与清理、精确路由及共享 IM 模型槽；[托管合同](IM_MULTI_HOST.md) | 第二套任务库/执行池、General 项目授权、持久排队/公平性、未知回合重放、自动派活或原审批权迁移 |
| `src/llm/providers.py` / `src/llm/client.py` | 原模型端点/角色路由、回环空 Key 占位符与本机代理隔离 | 自动启动/下载本机模型、借用其它供应商密钥或推断 provider 硬预算能力 |
| `src/llm/hard_budget.py` | 严格适配器门、请求前预留、累计 token/请求/工具/时间预算 | 默认 provider 能力推断、持久认领和授权 |
| `src/llm/streaming.py` | 执行中断信号、受检查回调与本地流清理 | 任务台账、失效判定、远端费用停止 |
| `src/agents/bounded_check.py` | 单次只读检查装配与结构化预算结果 | 自动调度、回执或任务验收 |
| `src/workflow/tasks/goal_submission.py` / `workbench/goals.py` | 原 Goal/Task 台账的确认快照、固定提交身份、持久关联与保存失败处理；[提交合同](GOAL_SUBMISSION.md) | 新执行池、自动重放、自动批准或以任务结束推导目标达成 |
| `src/agents/agent_loop.py` | 模型回合、历史、上下文和媒体消息，接入共享工具运行层 | 客户端导航、任务持久化 |
| `workflow/staff` / `agents/staff.py` | 岗位/专员/部门登记、来源隔离、版本笔记、专员组队、完整文件交接、共享池审批与额度、例行工作、批准后的旧作业迁移、常设三专员建议、固定项目开发与旧派活单兼容投影；[设计与实施边界](STAFF_DESIGN.md) | 新数据库、第二执行池、自动审核、统一触发器、项目旧作业迁移、替换主人保留动作 |
| `src/agents/tool.py` / `tool_runtime.py` | Agent 无关的工具定义、声明适配、能力/权限检查、调度、Hook/审计与污点传播；[接入合同](TOOL_RUNTIME.md) | 模型调用、会话存储、外部 Agent 自带工具的执行权限 |
| `src/agents/tool_results.py` | 原模型历史文本的版本化结果编解码、调用顺序核对和旧格式读取 | 工具执行、真实性证明、权限、状态台账或模型请求 |
| `src/agents/tool_calls.py` | 模型调用信封、批次与参数对象的纯解析，坏调用整体拒绝，兼容原解析入口 | 工具执行、权限批准、模型请求或完整业务参数校验 |
| `src/agents/backends/control.py` / `backends/codex.py` | 现有会话的状态与轮次控制合同、Codex 协议适配；[核心控制合同](AGENT_BACKENDS.md) | 启动额外进程、工具执行、审批代决、会话存储或任意核心切换 |
| `src/agents/team_engines.py` / `backends/acp.py` | ACP 框架配置/角色装配与协议进程调用，保留 AcpResult 并提供共同快照；开发成员只用 OpenCode | 新专员权限、测试/分支交付或主会话替换 |
| `src/agents/backends/entry.py` | 显式可信绑定的一次性执行转交与能力核对；首批用于固定项目 OpenCode 开发专员 | 权限判定、新任务库/执行池、重试、接手、恢复或动态程序加载 |
| `src/workflow/staff/executions.py` | 在原专员任务内绑定执行尝试、核对回调并提供只读投影 | 新任务库、调度、恢复、权限、验收或界面状态机 |
| `src/agents/external_workers.py` | 实验性 Codex / Claude CLI 的一次性实现/审查、事件解析和执行报告 | 默认启用、已有会话续聊、任务台账或审批代决 |
| `src/agents/backends/execution.py` | 可扩展的执行身份/状态/进展/结果与证据投影、版本编解码；[执行合同](EXECUTION_CONTRACT.md) | 任务数据库、调度、授权、验收判定或自动插件加载 |
| `src/agents/backends/recovery.py` | 可信执行观察上的失败/备用/人工核对纯决策，以及停止内层自动重试的信号；[恢复合同](EXECUTION_RECOVERY.md) | 进程启动、模型调用、持久调度、权限或跨回合预算授权 |
| `src/agents/backends/observation_order.py` / `scheduling/codex_observer.py` / `codex_watch.py` | 整份快照的前序/代次/序号核对、不可变重传与原状态槽加锁替换；[观测顺序](OBSERVATION_ORDER.md) | 完整事件回放、多主机报告合并、自动抢回上报权或执行指令重试 |
| `src/scheduling/codex_goal.py` / `codex_supervisor.py` | 原私人目标与 Codex 交接关联、当前验收材料、累计判断额度、重复缺口暂停；[跟进合同](CODEX_GOAL_SUPERVISION.md) | 目标验收写入、外部执行、自动批准、供应商金额硬预算或第二套任务库 |
| `desktop/src/components/AssistantWorkday.tsx` / `lib/assistantWorkday.ts` / `assistantWorkdayReads.ts` | 现有目标、任务单、确认和 Codex 报告的今日投影、独立读取与来源失效；[统计合同](ASSISTANT_WORKDAY.md) | 第二套任务库、自动验收、代替用户审批或判定真实部署完成 |
| `desktop/src/lib/personalGoalSnapshot.ts` | 今日工作与目标详情共用的读取结构校验、逐条及整体用户验收依据判断；未知状态保守显示 | 目标持久化、自动修复记录、执行或批准操作 |
| `desktop/src/components/settings/CodexWatchCard.tsx` / `lib/codexObserverHealth.ts` | 本机 General 观察员运行诊断、来源复核、状态时效和刷新隔离；[观测合同](OBSERVATION_ORDER.md) | 启动或重启引擎、自动接管、保存凭据、使用远端状态冒充本机健康 |
| `src/agents/main_agent.py` | 标准主 Agent 工具装配、旧导入兼容 | 开发流水线和角色执行实现 |
| `src/agents/dev_policy.py` | 环境预检、重试策略、测试改动与诚实结果摘要 | 模型执行、客户端通知 |
| `src/agents/dev_tools.py` | 隔离实现、并行/依赖接力、集成验证、审查与 PR 门 | 会话和角色注册 |
| `src/agents/subagents.py` | 角色定义解析与注册表 | 模型实例创建 |
| `src/agents/delegation.py` | 角色工具装配、委派、结果回传和后续轮次 | 自建任务数据库、客户端协议 |
| `src/gateway/session_actor.py` | 前台/检查共用唯一槽位与清理、输入 FIFO/优先项、停止与恢复 | WebSocket、模型、存储格式和事件协议 |
| `src/gateway/session_event_stream.py` | 事件序号、原子补收/订阅、有界回放和广播 | 工作区选择、WebSocket、模型执行 |
| `src/gateway/session_events.py` | 分段事件 journal、容量限制与磁盘恢复 | 实时订阅和模型执行 |
| `src/workflow/tasks/tasks.py` | 精确任务身份校验、共享台账、后台执行与崩溃恢复 | 模型和角色选择 |
| `src/workflow/tasks/task_summary.py` | 原 Inbox 的有界只读验收/交接/依赖观察与看板投影，复用共享锁和原领域合同 | 写入台账、磁盘追加扫描、自动推进、任务验收或 Goal 达成 |
| `src/workflow/tasks/task_recovery.py` | 开发恢复身份、来源/计划版本校验、单次恢复与血缘投影；复用原执行池 | HTTP、模型、第二套台账或调度器 |
| `src/workflow/tasks/collaboration.py` | 委派状态、任务消息、轮次校验与发起 Agent 验收 | LLM、WebSocket、自动启动会话 |
| `src/workflow/tasks/task_questions.py` | 台账内的问题合同、期限、答复幂等与轮次变更校验 | 存储实例、模型、调度器 |
| `src/workflow/tasks/dev_questions.py` | 开发问题绑定任务/块/计划版本，清理后答复恢复与固定轮次合同 | 模型、Git 清理、第二套任务池 |
| `src/agents/task_questions.py` | 绑定当前任务的提问工具与持久暂停信号 | 接受任意任务身份、回答或扩大权限 |
| `src/workflow/tasks/handoffs.py` | 后台完成收件箱、结果版本与持久处理回执 | 模型调度、任务成功判定 |
| `src/workflow/tasks/continuations.py` | 结果版本授权、一次认领、撤销和启动中断对账 | 模型调度、汇报送达、任务验收 |
| `src/workflow/tasks/check_reports.py` | 校验台账结果、原会话持久汇报、尝试身份去重 | 模型调用、扩大授权、用户已读判定 |
| `src/gateway/sessions.py` | 安全容量淘汰、会话生命周期、真实保存结果、先保存再追加展示消息 | 结果验收、自动启动检查 |
| `src/workflow/tasks/dispatch.py` | 请求幂等、下派、查询与有界返工；复用后台并发池 | HTTP、LLM、角色权限装配 |
| `src/agents/dispatch.py` | 只读服务角色装配与执行预算限制 | 路由、第二套调度器 |
| `src/web/task_dispatch.py` | HTTP/主 Agent 共用服务装配、任务事件和当前用户回合提示 | 独立并发池、自动模型回合 |
| `src/web/routers/task_inbox.py` | 完成收件箱的类型化 HTTP 读取与手动回执适配 | 模型调用、验收、重新发布完成事件 |
| `desktop/src/connection/sessionConnection.ts` | 握手、断开代次与事件来源校验；复用唯一 clientRef | 项目注册、通知、面板数据与运行时启动 |
| `desktop/src/components/TaskBoard.tsx` / `desktop/src/lib/taskBoard.ts` | Desktop 有界跨会话看板、作用域筛选和来源导航，复用 runtime Inbox | 第二套任务库、执行/验收状态机、调度或跨会话授权 |
| `desktop/src/hooks/useGoals.ts` / `desktop/src/lib/goals.ts` / `desktop/src/components/GoalsPanel.tsx` | 原目标表单、精确只读定位、请求代次及客户端隔离、失败重试 | 跨会话授权、任务归属改写或按任务状态推导 Goal 达成 |
| `desktop/src/tasks/TasksPanel.tsx` | 任务入口、工作区/计划列表、任务卡与任务定位 | 请求、权限判定和业务状态推导 |
| `desktop/src/components/TaskCard.tsx` | 任务结果、任务消息、验收/返工入口 | 权限判定和任务状态推导 |
| `desktop/src/hooks/useTasks.ts` / `desktop/src/tasks/taskFeed.ts` | 任务/工作区快照、选中任务、请求与实时事件合并、暂停/恢复/取消 | 导航、系统通知、服务端状态推导 |
| `desktop/src/hooks/useTaskDispatch.ts` | 下派表单状态、请求重试身份、作用域与响应校验 | 后端执行和任务验收判定 |
| `desktop/src/components/TaskDispatchForm.tsx` / `DispatchTaskActions.tsx` | 研究/开发入口、服务任务直接交互 | 自建调度、静默授权 |
| `desktop/src/components/TaskHandoffActions.tsx` | 精确交付的手动处理说明、重试与迟到响应隔离 | 任务成功/验收推导、模型调度 |
| `desktop/src/components/TaskQuestionActions.tsx` / `hooks/useTaskAction.ts` | 问题与回答表单；问答/回执共用请求隔离 | 任务状态推导、自动回答、模型调度 |

依赖由装配层指向实现模块。开发和委派通过显式工厂注入创建 Agent，不能反向导入
`main_agent` 形成循环依赖。客户端只消费服务端权威状态，不通过对话文案猜任务成功。
后台收件箱直接依赖 TaskLedger 和静态/动态会话身份，不依赖委派服务的私有方法。
后续产品范围、阶段与验收条件见 [任务协作与架构收敛 PRD](./TASK_COLLABORATION_PRD.md)。
新增 [任务下派服务入口](./TASK_DISPATCH_API.md) 暴露 `/api/delegations`；模型工具和 HTTP
共用角色执行器与协作合同。HTTP 提交可在共享后台池独立执行，默认只读并限制步骤与超时。

## 主 Agent 与角色子 Agent

主 Agent 负责理解用户目标、按需委派、检查结果和向用户汇总交付。角色定义位于
`.vortoone/agents/*.md`；角色必须守住自己的职责，例如审核角色不修改代码。

- 默认研究子 Agent 只拿仓库只读工具。
- `tools: dev` 角色只增加 `dev_isolated` / `dev_parallel`，不拿直接写盘、Shell、PR
  或递归委派工具；每次委派及返工都经过现有确认门。
- 项目权限和会话 capability 边界继续生效；角色不能自授权限。
- 角色可选模型路由仍走现有 provider 配置。

## 委派任务合同

标准主 Agent 工具装配中的 `task` / `research_parallel` 已接入协作服务。任务复用
`.vortoone/tasks/<id>.json`，以 `kind=delegation` 区别于后台 `dev` 任务，不增加第二份任务台账。

任务记录包括发起 Agent 的 `owner_session`、目标，以及 `collaboration` 中的执行角色、
验收标准、执行轮次、验收状态、任务消息和累积污点。General 无目录会话继续不暴露这些仓库工具。
Web/Desktop 发起身份由当前会话提供；没有稳定会话身份的入口使用本次 Agent 实例身份。

执行状态与验收状态分开：

- 执行：`queued → running → done / failed / cancelled`；重启恢复残留 running 为 interrupted。
- 服务研究可由 `running → blocked` 等待回答；有效回答后使用下一轮 `queued → running`。
- 验收：`not_submitted → pending → accepted / rework_requested`。

`done` 只表示子 Agent 提交了非空结果。`accepted` 表示发起 Agent 记录了审查结论，
**不替代测试、Git 提交证据或 Goal 的 achieved 闸门**。模型的文字结论也不是运行验证证据。

## 完成后的交互

常驻助理派活结束后的通知遵循[结果沟通合同](./RESULT_COMMUNICATION.md)：先结论与证据缺口，
再给必要的下一步，完整执行记录按需查看。执行结束、自动验证和人工验收保持分开。

1. `task` 将合同先写入台账，再执行子 Agent；存储失败不得继续执行。
2. 子 Agent 结束后，结构化工具结果带 task ID、轮次、执行状态、验收状态、结果与错误，
   回到主 Agent 的同一回合。主 Agent 可以继续检查、调用工具或向用户解释阻塞。
3. `task_status` 读取自己发起的任务及消息，或列出最近任务。
4. `task_review` 用 task ID、精确轮次、accept/rework 和具体理由记录审查。
5. `task_followup` 向原角色补充要求或请求返工；从持久记录重建子 Agent 上下文，保留任务 ID、
   目标和验收标准，增加轮次。成功的新结果重新进入 pending，旧轮次结果与审查一律拒绝。
6. 已验收任务不能继续追加工作；新的工作创建新任务。每个任务最多执行三轮，超限交给用户决策。
7. Web/Desktop 主 Agent 使用 `task_status` 读取服务研究问题，再用 `task_answer` 提交明确答复。
   工具绑定当前会话，不接受 session 参数；通过注入的公共 DispatchService 回答操作保存并排队，
   不在前台内联重跑子 Agent。原角色、轮次、权限、步骤和超时限制保持生效。

任务消息记录 assigned、started、submitted、accept/rework、followup 和失败/取消事件，
每条具有稳定 ID、发送者、轮次和时间。重复接受不再产生额外消息；重复启动和重复提交被拒绝。
结果与消息有长度/数量上限并沿用审计凭据脱敏。子 Agent 或持久结果的污点必须传播给主 Agent，
不能因新回合、并行或恢复而获得更宽权限。

Desktop 任务卡显示执行角色、轮次、验收状态、交付结果和消息。验收或返工按钮只准备
发起会话中的输入草稿；用户编辑并发送后，由主 Agent 读取最新状态并执行。任务切换不会
直接放行写入、创建 PR 或启动新的模型回合。

## 当前边界与下一阶段

模型工具委派仍在主 Agent 回合内 await 子 Agent；HTTP 下派入口使用共享 TaskRunner 独立后台执行。
服务研究已支持持久提问、显式回答恢复和依赖任务的显式推进；后台完成仍不自动启动主 Agent。
独立后台 dev 与 HTTP 下派研究的 `task_handoff` 保留界面通知；主 Agent 通过 `task_inbox` 读取所属会话未处理的
终态结果，核对证据并汇报后用 `task_acknowledge` 写入处理回执。回执直接保存在原任务台账，
使用结果内容版本防止旧确认吞掉新结果；服务研究版本包括轮次、角色、验收标准和污点，
同文本的新轮次仍需重新处理。审查与消息时间变化不会凭空产生新交付；失败写盘不视为已处理。服务研究可由主 Agent 使用 task_status/task_review 检查和审查，返工通过原下派入口执行，
不借 task_followup 绕过共享并发池或原预算。处理回执不改变任务或 Goal 的
验收状态。结果按不可信工具内容处理，不借交接扩大权限。
HTTP `/api/task-inbox` 和 Desktop 手动处理入口复用同一收件箱，不需要模型回合。
回执保存后只广播任务更新，不把处理动作重新发布为完成事件；界面分别保留验收和处理状态。
Web/Desktop 的下一次用户回合会提示检查未读收件箱，不因后台完成自动启动付费模型回合。
HTTP 服务研究的前两轮可使用 ask_task_question；问题、调查进展和答复保存在原台账。
ToolTurnYield 在工具成功落盘后终止该模型回合，含提问的工具批次顺序执行，后续工具不再运行。
等待不保留挂起 coroutine 或并发槽。问题由原会话通过任务卡/API 回答，期限 24 小时，
回答消费原三轮预算中的下一轮；重复同一回答返回现状，不重跑。权限/角色在恢复前再次校验。
blocked 进入决策队列和运行时收件箱，不进入终态完成收件箱。取消关闭问题，过期问题拒绝恢复。
重启保留 blocked；答复已保存但未执行的 queued 按原规则恢复为 interrupted，不自动重放。
Web/Desktop 主 Agent 已接入 task_answer，回答依据只能是用户已明确提供的信息或核实事实；
未知偏好或授权仍须询问用户。下一次用户回合提示读取所属会话的有效问题，提示不含问题正文，
不因提问自动启动主 Agent。所属会话明确的后台 dev/dev-resume 已接入同一提问协议和主 Agent 答复；模型回合内委派暂停尚未接入。未注入共享下派服务的
CLI/IM/TUI 不提供直接回答工具。普通 followup 不接受 blocked 任务。
TUI 的委派工具已迁移到同一协作服务，终端只保留结果渲染、审计和 delegate 确认适配。

后续按以下顺序推进：

1. 会话 actor、事件层、Desktop 任务数据/面板与握手适配已提取；继续收敛 realtime 连接适配与跨域通知装配。
2. 完成交接、有界执行、持久认领/中断对账、actor 检查桥和原会话持久汇报已实现；支持只补发已完成检查而不重跑模型。严格 provider 适配尚未验证，生产自动检查保持关闭。下一步验证合格 provider、显式授权界面和完成事件装配。
3. 服务研究与后台开发问答已接入；开发问题固定任务/块/计划版本，清理后释放槽位，答复保留原预算。只读研究依赖任务已支持持久 waiting、前置验收、固定结果消费和显式失败传播；仍使用原 TaskRunner。
4. 只读研究任务链已支持累计执行额度、执行检查点、固定依赖失效与停止协调；有界反向发现、服务事件及启动/所属用户回合核对已接入。大台账稳定分页、持久游标、累计覆盖证据、显式保留/释放和有界外部变化观察已有本地实现。后续先设计历史长期迁移合同，再评估自动推进；token/费用硬上限需要独立合格 provider 合同。模型回合内委派暂停仍需独立合同。

## 验证

`tests/unit/test_task_collaboration.py` 覆盖真实主循环回灌与验收、持久返工上下文、所有权、
过期轮次、重复投递、模型失败、取消、存储失败、恢复、重试上限、污点与确认门。
`desktop/src/lib/taskCollaboration.test.ts` 覆盖草稿的所属会话、轮次与可操作性校验。
`tests/unit/test_session_actor.py` 覆盖无传输依赖的多观察端互斥、不同会话并行、持久队列清洗、
恢复幂等与停止保留输入；Web 回归继续覆盖 FIFO、立即执行、会话快照与工作区编辑。
前台与后台检查由同一生命周期包装器释放槽位。前台首时隙前停止会把尚未执行的输入
放回队列并通知原请求；已进入执行的回合不自动重放。清理期间仍占用槽位，迟到收尾
不能清除新回合；队列在这一窗口预留一个恢复位置，总上限仍为 20。
`tests/unit/test_session_capacity.py` 验证运行、检查清理、优先输入、FIFO 和确认中的会话
不被淘汰；稳定 SID 会话必须先保存成功，工厂/恢复失败保留原会话及资源。
容量已满且无安全候选时拒绝新会话，WebSocket 返回 agent_error 并以 1013 关闭，连接
和订阅统一清理。临时 ws-id 会话继续只驻内存；这是单进程状态保护，不是磁盘断电保证。
明确删除空闲会话时，actor 同时清理优先输入与停止标记，防止同 SID 重建执行已删除的
输入；仍在运行或取消清理的会话拒绝删除。
`tests/unit/test_session_event_stream.py` 覆盖快照/订阅竞态、多观察端顺序、进程恢复时过滤
临时事件、断线与存储失败隔离，以及有界回放。事件持久化失败仍记录告警并继续内存广播，
不宣称每条事件均可靠落盘；同会话发送仍串行，慢观察端的背压隔离尚未实现。
`desktop/src/tasks/taskFeed.test.ts` 覆盖实时事件优先于在途旧 HTTP 快照、并发请求乱序、
连接切换、重置代次、工作区快照、重复任务 ID 和 HTTP 失败降级。TaskFeed 由 useTasks
每实例持有，App 保留唯一协议分发入口；任务状态不由客户端计算。
`desktop/src/connection/sessionConnection.test.ts` 验证并发握手、旧连接事件与失败、待连接时
断开以及迟到断开结果；`TasksPanel.test.tsx` 用真实组件渲染验证下派、验收与 PR 闸门。
真实模型和打包 Desktop 的人工点击验收仍按 `DESKTOP_ACCEPTANCE.md` 单独采集。

严格预算合同与实现边界见 [有界只读检查预算](./BOUNDED_CHECK_BUDGET.md)。

交接回执缺说明、缺有效有时区时间或版本不匹配时仍按未处理展示，可由原确认操作补齐。
检查合同缺字段不使用默认预算；带既有尝试/结束标记的授权不允许重新认领。
完成及报告恢复要求用量结清且未超限，失败记录仍保存真实超额消耗与未知预留。
任务 ID、文件名与记录 ID 的一致性在 TaskLedger.load 统一校验，损坏文件不自动改写。
开发恢复通过原 `/api/tasks/{id}/resume` 创建一个持久 `dev-resume` 子任务；同来源请求只返回
该子任务，不重新排队。重启遗留的恢复 queued/running 改为 interrupted；继续从最新停止
任务显式恢复。来源归属和提交时计划摘要必须匹配，损坏记录拒绝重新创建；计划排队后
发生变化时在开发工具执行前拒绝。服务研究的回答和开发恢复沿用同一 TaskRunner。
任务 queued/running/终态及开发计划检查点必须保存成功；失败不启动下一步或广播成功。
`utils/async_ops.await_thread` 在取消时等待同步 Git/测试收尾，期间保留 Git 锁、任务槽和
工作树；创建阶段也纳入 finally 清理。暂停可能等待测试退出或原有超时，不强杀线程。
开发 worker 依据持久计划、所有块 landed 及审查阻塞状态判定 done；失败字符串不能充当
成功证据。dev-resume 终态拥有独立完成回执；旧任务保留历史，有效恢复血缘从待处理
计数中排除。原子文件替换与单进程锁不提供跨进程事务或 Git 提交/计划更新的原子保证。
`test_continuations.py`、`test_completion_inbox.py`、`test_check_reports.py`
和 `test_gateway_tasks.py` 覆盖这些边界以及旧合同兼容。
`test_task_recovery.py` 覆盖恢复重试、重启不执行、版本冲突、存储失败、冷取消/暂停、
权威开发结果与恢复血缘的注意事项投影。
`test_async_ops.py` 覆盖重复取消、晚到异常、Git 锁保留、创建/测试阶段清理顺序和暂停槽位。

## 后台开发问题与恢复边界

仅明确 owner_session 的后台 dev/dev-resume 注入开发提问工具。agents/dev_tools.py 通过
question_factory 接受任务绑定；workflow/tasks/dev_questions.py 校验台账合同，不能反向装配模型。
问题先随 running 保存；ToolTurnYield 退出实现 Agent 和隔离工具，finally 清理未提交工作树。
只有外层 worker 清理返回后，原 TaskRunner 保存 blocked、通知并释放槽位。阶段中崩溃则
标记 interrupted 并关闭未证明清理的问题，不能恢复成已阻塞或自动执行。

HTTP `/api/tasks/{id}/answer` 与主 Agent task_answer 共用同一答复服务。回答固定 owner、
任务、问题、轮次、计划、块、分支和计划摘要；先持久保存再使用原 worker pool。回答后的
计划摘要在模型执行前再检查，项目 permissions 在回答和块执行前重载。普通 dev_resume
不能绕过等待回答的后台任务。独立 CLI/IM 和模型回合内开发没有注入此提问合同。

问答路径的计划块按原依赖顺序串行实现；每个实现 Agent 最多 16 步、关闭自动继续，
每块最多两次修复尝试。同一血缘最多两次提问、三轮执行；手动恢复继承问题历史、污点、
根任务和限制。回答仅补充信息，不能扩大工具、写入、外向授权或重置预算。以上限制不等于
跨整个计划的 token/费用硬上限；生产自动检查仍关闭。

## 已删除：依赖、链式额度与覆盖扫描

2026-12-04 收敛时删除了下派任务之间的依赖（`depends_on`、`task_release`、`task_reconcile`、失效核对与下游发现）、
链式累计额度（`chain_limits`）和大台账覆盖扫描（检查点、归档、导出、退役与 `vc coverage-*`）。
没有前端调用，常驻主机的台账里也没有这类记录；每个委派任务现在独立执行。旧设计见 git 历史。

## 联网派发防循环（第47节）

MainAgent沿用原模型/工具执行循环，对web_search/web_fetch增加单个用户回合的派发额度，
默认12、可显式配置1–64；Build自动续跑不重置，仅新的run_turn重置。达到额度立即截断
调用批次的后缀（包括其中的写操作），保留已执行前缀的工具结果并转原无工具收尾路径。
不继续Build，不借空收尾触发plan→build升级；失败工具也消费准入额度。只限制该Agent
的联网工具派发，不是provider请求/token/费用/时间硬预算，不限制子Agent总和，也不替代
任务验收、交接或Goal。能力恢复指纹包含该额度版本和配置，不包含运行中用量。


## MCP / Skill 执行适配（第48节）

Tool可携带完整input_schema；原生/提示式协议与恢复指纹保留外部参数合同。
ToolManager成功连接必须同时交给原ToolExecutor，失败注册/装配关闭资源；空工具列表仍保留清理所有权。
MCP isError和客户端失败转ok=false，原Agent展示failed。当前HTTP仍是旧REST适配器，不能当标准MCP。
Web显式opt-in及external/unattended无凭据HTTP边界不变，Desktop项目local不加载外部MCP。
主Agent的SkillRegistry检查仓库范围/256KiB限制，返回来源及引用基准；读取资源仍走原权限工具，
保存使用YAML安全序列化并拒绝越界目标。General无仓库Skill；不自动执行脚本或重载外部变化。
General Web/IM 的个人指令技能由独立 personal-skills 目录提供，不复用项目发现。
用户在插件页保存停用版本、审阅正文并批准文件摘要；模型仅能列举/加载，不能保存或批准。
每次加载重新核对版本及审批；不执行 Hook/脚本/相对引用，不扩大工具权限。加载事件不是任务执行验收。
标准传输、多服务器同名身份和Desktop显式连接入口待独立合同，见PRD第48节。


## MCP 多服务身份（第49节）

后续适配补充：tools/call 结果经原 MCPClient/ToolExecutor 保留 structuredContent，
Agent 复杂结果使用 JSON；信封损坏/isError 保持失败，不作 outputSchema 或多模态符合性声明。
内联图片经 mcp_media 有界投影进入原图片队列，已识别二进制字段不进工具文本，音频/blob
明确未加载；适配层不取 URL/路径、不选择模型。附件仍按原消息历史保存，不新增存储或执行器。
项目 use_skill/save_skill 由 Web/CLI/TUI 共用，加载核对原文件摘要，变化后需显式重载；
禁止模型调用声明在目录及加载两处生效，来源/版本随指令提供，加载会标记原回合污点。
TUI 使用原 skill 确认门及工作区围栏；不增加脚本执行、联网权限或第二套任务状态。

DynamicToolRegistry使用mcp__server__tool完整键，metadata保存远端原名，执行器和动态调用只向
该server连接传原名；包装器不重复前缀。旧裸名称只在无歧义时解析，权限规则匹配原名及完整名，
server_names边界不变，频率以完整身份共用。目录先验证再发布，失败保留原目录；HTTP读取错误
不能变成空列表，显式空列表可更新。注销后的迟到刷新拒绝；重复服务器不替换原连接。
当前身份ASCII且无双下划线、整体64字符以内；不支持的身份显式拒绝，未实现通用名称编码。
标准HTTP仍待实现，不能声称本轮标准互操作通过。具体范围见PRD第49节。


## 显式Streamable HTTP子集（第50节）

src/tools/mcp_http.py属于原MCP领域，factory通过http+protocol=streamable_http选择；
旧省略protocol配置仍是legacy_rest。当前仅支持2026-07-28工具列表/调用，单端点POST、JSON/SSE及
请求元数据/参数头镜像；不发送initialize/GET流，不自动协商、降级、重试或跟随重定向。
目录/响应/时间均有界，非法结果上抛，isError保持失败；取消清理本地流，不证明远端停止。
权限及Desktop项目local边界不变。非当前版本/不支持服务输入请求显式拒绝，不扩展clientCapabilities。
这只替代第48/49节“标准HTTP待实现”的工具子集缺口，完整兼容及GUI入口仍待下一阶段。
配置与上限见MCP_HTTP.md，证据见PRD/DESKTOP_ACCEPTANCE第50节。


## 旧HTTP会话与Desktop接入（第51节）

原mcp_http支持显式三种2025版本握手/session/通知/清理，不重放过期调用；旧server声明资源/提示
时追加原权限门内通用读取工具，输出仍不可信。sampling/elicitation/roots/订阅未实现。
原agent通过mcp_session装配连接/观察/重试；原注册表和执行器复用，失败保留旧工具，迟到/忙拒绝发布。
General只允许两条精确MCP会话REST端点，项目扩展检查不放行；profile及无凭据HTTP门继续有效。
Desktop插件页按client/session/connection代次隔离请求，不自动重试/执行模型，目录连接不当作调用验收。
工作区范围/配置大小/服务数量/总体30秒有界，完整合同及未完成能力见MCP_HTTP.md和PRD第51节。


## 资源-only与观察合同（第52节）

旧HTTP初始化未声明tools时不请求tools/list，仅装配已声明资源/提示；现代发现路径不变。
失败重试的attempted_at与成功目录observed_at分开；发布后取消不恢复旧观察。
候选清理有界且finally释放连接中标记，未确认清理单独保留，不声称远端停止。
原目录、执行器、会话/客户端入口及权限继续复用，具体证据见PRD和验收第52节。

## 初始化失败清理合同（第53节）

connect_mcp在manager尚未移交时也限制失败清理5秒，异常/超时保留原错误；取消继续传播。
只用固定异常note传递清理未确认到会话观察，不暴露原服务错误。候选清理期间取消同样
记录未确认并释放连接中标记；不证明远端停止，不自动重试，不新增后台池或权限。

## 简单查询与Desktop关闭（第54节）

简单实时查询优先已知数据源，搜索无关最多建议改写一次后读取来源或说明不足；属于提示指导，
不是硬预算，也不替代原派发额度。macOS主窗口关闭改为最小化，保留原runtime和会话；
Dock重开恢复窗口，明确Quit仍退出清理。启动延迟显示不得自动恢复已最小化窗口。
其它平台不变，原生Dock点击仍待验收，不新增自动任务或provider授权。

## 日常使用与交付收敛（第55节）

当前阶段暂停扩MCP/自动化/provider权限，主链路与固定交付入口见DESKTOP_DAILY_BASELINE.md。
表格使用原消息组件/安全链接，代码与HTML文字不执行；非法围栏不能阻塞段落扫描。
仓库安装必须先核验保存备份、核验暂存，再整体替换/核验，失败回退；回退失败保留资料。
不自动启动/关闭GUI，不以本地签名包当正式稳定发布；旧验收边界及任务生命周期不变。

## Desktop 显式本机只读授权（第61节）

General不再一概要求切项目才能读指定文本：仅Desktop原可信装配显式加入read_local_file，
原gate/READ/档位/审计/deny复用。固定64KiB单文件，敏感原/规范路径拒绝，审批前后和读取后
核对文件版本；不拓宽read_file/写/执行围栏。串行确认，不可信内容撤销本轮预授权。
普通Web/IM/CLI不自动增加该工具；General profile仍external。无需新增用户环境开关。
权限档位按原工作区保存，General独立，客户端隔离旧请求。跨目录写/执行/目录grant未实现。

## Desktop 确认卡与监管（第62节）

原确认卡可保存授权级别，但不代答本次批准。新版Desktop原可信装配把审批上限夹为reads，
保留历史FULL，屏蔽旧auto_approve；普通CLI/Web不改。所有Desktop shell含只读仍归EXECUTE，
写/执行/外发门仍人工，敏感参数在原工具内核硬拒绝，原deny/沙箱/危险命令闸保留。
这不是能识别所有脚本/第三方工具风险的证明，不启用自动监管模型或任务推进。

## 空白会话投影（第63节）

session_store.session_has_content统一判定记录内容，新纯空条目保存是无需写盘的成功no-op，
Dashboard隐藏无内容且无运行/确认/任务的条目；原磁盘文件不删除，自定义名称/历史/活动/
队列仍保留。Desktop复用未使用空页并互斥新建连接；不靠messages=0抹掉失败或任务证据。

## 当前执行与审批回执（第64节）

WorkbenchNav/SessionInfo只投影原plan/当前活动/精确owner的TaskFeed快照，开发图复用原TaskCard。
无计划明确unknown，不通过工具完成推导验收/交接/Goal；父任务不作依赖推论。
ConfirmationReply/controller发送成功仅awaiting、失败保留卡；原closed闭合。只读check按所属会话/
Future返回pending，客户端按id/nonce/client/sid隔离迟到响应；人工核对后才能重试，不自动批准。
更多保留原入口；待处理跳原会话确认卡。无新执行池/provider授权或自动模型检查。

## 全局管理与会话执行分离（第65节，修正第64节导航）

isManagementTab的inbox/tasks/goals/decisions是主区域任务中心，非会话侧栏。
看板及原领域面板/客户端复用；会话侧栏不放下派列表/图或全局计数，只有原计划/当前活动/
确认与折叠详情。后台事件只能提示全局页，不能自动打开它；看板打开会话转对话，
切工作区保持任务中心。原授权、回执、验收、交接与Goal不变。

## 日常会话界面（第66–67节）

TurnTimeline按原活动与同rid非空输出决定自动折叠；无结果或异常保持可见，可手动查看历史。
SessionInfo只展示当前计划和异常，ProjectPicker固定在输入框上方，运行/确认时禁用。
daily.css复用主题tokens，窄窗口当前会话侧栏为覆盖层；管理页保持独立主区域。
导航/样式不更改领域生命周期、授权或执行池，浏览器夹具不代替完整App/原生/provider验收。
