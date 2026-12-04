# 任务下派服务接口

状态：本地实现 v1，未部署。Gateway 的一个服务入口，复用任务台账、角色执行器与后台并发池。
调用方可以是现有 Desktop/CLI 的适配层、内部业务系统或一个新的服务入口；不需要先建立 WebSocket 对话。

## 服务范围

- 下派默认只读研究任务，或 `.vortoone/agents/*.md` 中 `tools: read` 的角色。
- 查询持久结果与任务消息，验收、请求返工、补充要求、取消。
- 后台开发任务沿用 `POST /api/tasks`；该接口运行既有隔离 dev 流水线。
- 本接口不接受 cwd、模型、权限、工具清单、回调 URL 或任意对外发送目标。
- 服务面运行在 Gateway 当前 Scratch/Project 范围内；General 返回 workspace_required。

鉴权沿用 Gateway 的 `Authorization: Bearer <VORTOONE_API_TOKEN>`。
本地无 token 的兼容模式保持不变，非本机监听仍受已有启动限制。
目前是同一个 runtime 的受信控制方入口：session 用于归属和路由，不是用户身份认证。
持有同一管理员 token 的调用方可以选择任意合法 session；不可把此接口直接当成多租户隔离服务。

## 接口清单

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | `/api/delegations/capabilities` | 支持的角色、执行限制与开发入口 |
| POST | `/api/delegations` | 异步下派只读任务，返回 202 |
| GET | `/api/delegations?session=...` | 当前所属会话最近的下派任务，最多 100 项 |
| GET | `/api/delegations/{id}?session=...` | 查询任务合同、状态、结果、错误和消息 |
| POST | `/api/delegations/{id}/review` | 接受或请求返工 |
| POST | `/api/delegations/{id}/followup` | 增加同任务下一轮并异步执行，返回 202 |
| POST | `/api/delegations/{id}/cancel` | 取消当前轮次，包括尚未启动的排队项 |
| POST | `/api/delegations/{id}/answer` | 回答精确问题，使用下一轮预算继续原任务 |
| GET | `/api/task-inbox?session=...&limit=20` | 所属会话未处理的开发/服务研究终态结果 |
| POST | `/api/task-inbox/{id}/acknowledge` | 为精确结果版本记录手动处理回执 |
| POST | `/api/tasks/{id}/pause` | 等待开发任务停止并保存 paused 状态 |
| POST | `/api/tasks/{id}/resume` | 为停止的开发任务创建一次恢复，重试返回原恢复任务 |

接口提供 FastAPI OpenAPI 类型化请求模型；兼容默认启用的 `/openapi.json`。
`capabilities.version=1` 表示这个服务合同版本，不改变 WebSocket 的协议版本。
`capabilities.automatic_check` 提供严格检查能力报告：available、missing、reason、limits 和
integration。当前 available=false，integration=qualified_provider_required；默认通用
LLMClient 缺少可靠输入计量与严格适配声明，不会因普通下派完成而启动自动模型回合。
此字段不授权调用，也不新增 HTTP 检查启动接口；普通研究下派仍按原 max_steps/timeout 执行。

## 下派任务

```json
{
  "session": "service-a",
  "request_id": "order-20261003-001",
  "prompt": "分析当前项目的认证流程，给出风险与修复建议",
  "agent": "",
  "acceptance": ["定位认证入口", "给出文件证据", "列出未验证内容"],
  "max_steps": 8,
  "timeout_seconds": 300
}
```

| 字段 | 要求 |
| --- | --- |
| session | 必填，1–120 位字母、数字、点、下划线或连字符；也接受带 `sid-` 的规范身份 |
| request_id | 必填，同样的字符限制；业务请求重试时使用相同 ID |
| prompt | 必填，非空，最多 4000 字符 |
| agent | 可选，缺省是只读研究员；指定角色必须存在且为 read 类型 |
| acceptance | 可选，最多 20 条，每条为 1–500 字符的非空文本 |
| max_steps | 整数 1–12，缺省 12；现有 Agent 工具调度步骤上限，不是 token/人民币费用上限 |
| timeout_seconds | 整数 1–600，缺省 300；获得并发槽后开始计时，等待并发槽不计入 |

未知字段被拒绝，布尔值或字符串不能冒充整数。角色配置及环境变量不能扩大请求的 step 上限。
任务没有递归委派、裸 Shell、写文件或外向发送工具；使用 unattended capability profile，
继承项目 permissions，输入与结果按不可信内容处理。

返回包含 `id`、`status`、`session`、`round`、`review`、`result`、`error`、`messages`、
`limits` 和可直接轮询的 `result_url`。提交额外返回 `replayed`。
正常首次提交为 queued / round=1 / review=not_submitted。

`request_id` 在所属会话内幂等：

- 同一 ID、相同任务合同返回原任务及 `replayed=true`，不再次启动模型。
- 同一 ID、更改 prompt/角色/验收要求/限制返回 409。
- 不同会话使用相同请求 ID 产生不同任务。
- 幂等标记与任务合同在第一次落盘时一起保存；写盘失败返回 503，不执行。
- 客户端网络超时后应以同一 ID 重试；不要用新 ID 猜测原请求是否已被接收。

```bash
curl -X POST "$GATEWAY_URL/api/delegations" \
  -H "Authorization: Bearer $VORTOONE_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"session":"service-a","request_id":"analysis-001","prompt":"分析认证流程","acceptance":["说明入口与证据"]}'
```

调用方建议按 2 秒或更长间隔轮询 result_url；不需要持续占住 HTTP 请求。
已有 `task_update` / `task_handoff` WebSocket 通知也会发布，但任务台账是结果恢复依据。
本版没有 webhook；避免由任务输出或调用参数选择外传地址。

## 查询与完成后交互

执行状态为 queued / running / done / failed / cancelled / interrupted。
`done` 表示有非空提交，`review=pending` 表示待检查，不宣称质量通过或 Goal 已达成。

审查：

```json
{"session":"service-a","round":1,"verdict":"rework","note":"缺少登录失败路径的文件证据"}
```

`verdict` 为 accept 或 rework，note 必填。同轮重复相同审查幂等，改变已记录的结论返回 409。
accepted 不得扩展工作；新工作使用新的 request_id 创建新任务。

返工或补充要求：

```json
{"session":"service-a","round":1,"message":"补充登录失败和 token 过期的处理路径"}
```

任务保持原 ID，变成 queued / round=2；从原始目标、验收要求和持久消息重建上下文。
成功结果重新进入 pending。执行中不接受补充；最多三轮。旧轮次请求返回 409，不启动重复执行。
返工请求不提供自动重试幂等 ID：调用超时后先查询当前轮次，不能盲目使用新轮次重发。

取消：

```json
{"session":"service-a","round":2}
```

当前轮次取消后可查询取消状态；重复取消同轮幂等，过期轮次不影响新执行者。
等待并发槽时取消也会落盘，不留下永久 queued。

## 恢复与并发

开发任务和下派任务共用 TaskRunner 的 semaphore，默认并发数取既有 `VORTOONE_BG_TASKS`。
下派入口在后台活跃/排队任务达到 100 项时返回 429。
不另建任务数据库、角色队列或第二个模型执行框架。

服务启动恢复：running，以及来自本 API 的残留 queued，变为 interrupted。
已接收请求的幂等重试只返回原状态，不在重启后自动再付费执行。
调用方查询 interrupted 后，可以明确提交 followup 开始下一轮。
角色在排队期间发生权限变化时，实际执行前重新校验；改为 dev/deliver 的角色不会被放行。

当前存储模式是一个 runtime 单写进程；不支持多个进程/机器并发共享 `.vortoone/tasks`。
任务结果可恢复，不承诺模型调用或外部副作用的跨崩溃 exactly-once。

## 错误约定

| HTTP | 情况 | 调用方操作 |
| --- | --- | --- |
| 400 | 非法 session/request_id、空白合同、未知或非只读角色 | 修正请求或读取 capabilities |
| 401 | Gateway 鉴权失败 | 提供有效 Bearer 凭据 |
| 404 | 查询任务不存在或不属于指定会话 | 核对任务 ID 和 session |
| 409 | 合同幂等冲突、过期轮次、非法状态、需要 workspace | 重读任务或按 workspace_required 切换 |
| 422 | 类型、长度或未知字段不符合请求模型 | 按 OpenAPI 修正字段 |
| 429 | 后台队列满 | 稍后以原请求 ID 重试 |
| 503 | 台账写入失败 | 修复存储，查询原请求，重试不换请求 ID |

模型错误、空提交、执行超时发生在异步执行期，通过 status/error 查询；
不能仅凭 POST 的 202 判断任务成功。没有现有 UI 确认通道的角色不会被静默授权。

## 集成建议与验证

Desktop 任务面板已接入服务入口：任务类型可选择“隔离开发”或“只读研究”，研究任务可填写
角色、验收要求和执行步数。服务创建的任务卡可填写处理说明，直接记录验收、请求返工、
提交下一轮或取消排队/执行中的任务；原有交给主 Agent 的草稿入口仍保留。
同一 runtime/会话中相同研究合同的网络失败重试保留请求 ID；不同合同或范围不共用 ID。
当前重试记录仅保存在本次 Desktop 内存，不宣称跨应用重启恢复请求身份。

提交逻辑位于 `desktop/src/hooks/useTaskDispatch.ts`，表单位于 `TaskDispatchForm`，
卡片动作位于 `DispatchTaskActions`；App 只提供连接、会话和刷新适配。
项目/会话切换后旧提交响应不清空当前草稿，旧项目列表响应不覆盖新项目任务。

外部业务入口只需要存储 request_id、session、task_id：提交 → 查询 → 显示证据 →
选择接受/返工 → 查询下一轮。权限与状态校验留在本服务，不由业务入口根据对话文本推断。

`tests/unit/test_dispatch_service.py` 验证 HTTP 下派链路、幂等、结果查询、返工、
取消、共享并发池、超时、恢复、权限与预算约束；协议路由清单同时更新。
测试使用假 worker/LLM；真实 provider、原生 Desktop 点击和服务部署需要独立验收。

## 完成后的主 Agent 处理

服务研究终态结果与后台开发共用所属会话的持久 task_inbox。结果字段仍作为不可信工具
数据读取，不直接拼入用户授权。主 Agent 可用 task_status/task_review 读取和审查，
向用户汇报后用 task_acknowledge 写处理回执；下一次用户回合会提醒检查未处理结果。
HTTP 查询新增 handling（非终态为 null），任务卡分别显示验收与交接处理状态。

处理回执不把 pending 改成 accepted，验收也不自动标记 handled。返工的新轮次即使文本
相同也有新结果版本；旧确认被拒绝。审查/消息时间变化本身不使已处理交付重新未读。
主 Agent 的 task_followup 不执行服务研究返工；通过原 /followup 入口或 Desktop 服务动作
提交，继续使用原步骤/超时限制和共享执行池。没有新增自动接续或付费调用。

## 手动处理交接

业务入口和 Desktop 可以直接查询并处理完成收件箱，不必启动主 Agent 模型回合。
GET 的 session 必填，可使用 `owner` 或 `sid-owner`，limit 为 1–20，默认 20。
响应 `{ "tasks": [...] }` 中每项包含 task_id、revision、kind、status、prompt、result、error、
plan_id、branch、goal_id、next_action；服务研究另含 round、agent、review、tainted、acceptance。
文本沿用收件箱的截断与脱敏；核对完整证据仍使用原任务查询。revision 必须取自本次交付。

POST 示例（revision 为查询返回的 64 位小写十六进制版本）：

```json
{
  "session": "owner",
  "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "note": "已核对结果，并向用户说明后续安排"
}
```

note 必须非空白，最多 2000 字符；不接受未知字段或类型转换。成功返回 200：
`{ "task_id": "task-...", "revision": "...", "handled": true }`。
同版本重试幂等，保留第一次已保存的说明和时间。另一会话、非终态、已变更结果或未知
任务返回 409；输入格式错误为 400/422，保存失败为 503。失败不广播成功状态。
可以用同一版本重试网络/存储失败；409 需刷新任务，再核对新结果。

回执直接写入原任务台账，成功后只广播 task_update，不重发 task_handoff、不启动模型。
标记处理不会修改执行状态、验收结论或 Goal。GET/POST 继续使用同一 Gateway 鉴权与
Scratch/Project 范围；session 仍是归属字段，不提供多租户认证。

Desktop 在有有效未处理版本的任务卡中提供“记录交接处理”；失败保留说明并提供刷新。
任务/结果/所属会话变化会重建表单；连接变化清空旧表单，迟到响应不能改写新范围。
只有收到精确匹配的已保存回执后才刷新服务端任务；不由客户端推断验收通过。
HTTP 合同与持久化测试见 `tests/unit/test_task_inbox_api.py`。

## 执行中提问与回答

只读服务研究的前两轮会装配 ask_task_question 工具。子 Agent 缺少必要信息时，可以保存
问题、建议选项和调查进展并退出本轮执行。status=blocked 表示等待回答，不占用 TaskRunner
并发槽，不在等待期间调用模型，不进入完成收件箱。普通 followup 不接受 blocked 任务。
capabilities.questions 公布 available=true、max_questions=2、expires_seconds=86400、
answer_uses_next_round=true、answerer=owner。

任务查询返回 questions 列表；每项包含 id、task_id、round、status、question、options、
context、asked_by、answerer、created、expires_at、answer、answered_at。
期限为创建后 24 小时，过期时查询显示 expired；没有额外定时器或模型轮询。
任务卡也能显示问题、已有发现和建议答案，可编辑回答后明确点击“回答并继续”。

POST /api/delegations/{id}/answer 示例：

```json
{
  "session": "owner",
  "round": 1,
  "question_id": "question-0123456789abcdef",
  "answer": "检查测试环境，版本 v2.1"
}
```

round 使用问题创建时的轮次。answer 是 1–2000 字符的非空白文本；不接受额外权限字段。
成功返回 202 和当前任务视图，附带 answered_question_id、replayed；对应问题为 answered，
记录 resumed_round。首次回答先保存再排队，任务 round 加一；原任务 ID、角色、目标、验收
标准及每轮 max_steps/timeout_seconds 保持。总计最多三轮，最多两次问答，第三轮不再提供提问工具。

原始回答文本取摘要用于幂等判定，展示内容脱敏。同一答案（忽略首尾空白）重试返回当前状态，
不重启模型、不改写第一次答复。202 也可能是已完成或已取消任务的幂等重放，不代表再次执行。
不同答案、错误问题/会话/轮次、过期或取消返回 409；队列满为 429，存储失败为 503。
提问执行尚未释放时返回 409，保留原问题，可稍后用同一请求重试。

取消 blocked 任务会关闭未回答问题。服务重启保留 blocked；回答保存后遗留的 queued/running
恢复为 interrupted，重复回答不重跑，继续需要显式 followup 并仍占用剩余轮次。
回答仅补充信息，不授予权限；角色在回答前及实际执行前重新校验，受信控制方/session 边界同上。
任务卡、业务入口和 Web/Desktop 主 Agent 共用同一回答操作。主 Agent 先调用 task_status，
然后调用 task_answer(task_id, round, question_id, answer)；归属来自当前会话，不能指定 session。
首次成功返回 queued 和下一轮，不等待后台结果；相同回答返回实际当前状态与 replayed=true。
工具仅依据用户已明确提供的信息或核实事实回答，未知偏好/授权先询问用户。下一次用户回合
提示检查有效的所属问题，提问或完成事件本身均不自动启动主 Agent。
CLI/IM/TUI 未注入共享服务时不提供该工具。后台开发问答见下文；模型回合内委派暂停尚未开放。
`tests/unit/test_task_questions.py` 覆盖持久合同、真实模型循环（假 LLM）、HTTP 和恢复边界。
`tests/unit/test_task_answer_tool.py` 覆盖主循环的 prompt/native 回灌、动态归属、共享池、
HTTP 幂等重放、通知与终态交接、角色/权限/保存/容量边界。

## 开发暂停与单次恢复

后台开发仍使用原 `POST /api/tasks` 和隔离 dev 流水线。`pause` 等待取消清理，并在
paused 保存成功后返回任务视图；保存失败返回 503，不报告已暂停。开发任务提交、
实际执行和终态也要求保存成功，存储失败不会先执行再假报成功。
已经启动的同步 Git/测试线程须先退出，再释放锁、清理工作树和报告暂停；暂停可能等待
当前测试完成或其原有超时。协程取消不会强杀线程，重复取消也不能提前报告已停止。

`POST /api/tasks/{id}/resume` 不需要请求体，成功返回 200 和 `dev-resume` 任务视图，
包含 `parent_task_id`、`plan_id`、所属会话、目标及 `replayed`：

- 首次恢复 `replayed=false`，先保存一个确定身份的子任务，再使用原 TaskRunner 排队。
- 同一来源重试 `replayed=true`，返回该子任务当前状态，即使已完成/失败/中断也不再次执行。
- 原任务视图返回 `can_resume=false` 和 `resumed_task_id`；Desktop 定位恢复任务。
- 恢复任务再次暂停或失败时，先核对证据，再对这个最新任务显式恢复，创建下一条血缘。

来源必须是 paused/interrupted/failed/cancelled 的 dev/dev-resume，存在未 done 的持久
计划，计划保持原 `vorto/` 隔离分支。同计划有活动任务、队列满、合同不匹配或损坏记录
返回 409；未知来源为 404，写盘失败为 503。沿用管理员 runtime token；没有新增会话
身份认证。此幂等规则仅适用于恢复入口，普通 `POST /api/tasks` 不因此具备提交去重。

恢复合同固定提交时的来源与计划摘要。执行前计划被修改，恢复任务记 failed，保留原因，
开发工具不执行；核对最新计划后从失败子任务显式恢复。计划文件 ID 必须匹配请求及文件名。
服务重启把残留恢复 queued/running 标记 interrupted；旧来源重试只查询，不自动重放。
已 landed 块沿用原 dev_resume 跳过，开发计划检查点失败立即停止后续步骤。

开发完成由持久计划判定：integrated/done、所有块 landed、无审查阻塞。仍有未完成块、
集成失败或审查阻塞时 task=failed，保留工具结果与错误。task=done 不等于 Goal 达成或 PR
已发布。dev-resume 结果进入同一完成收件箱，回执与父任务独立；父任务的历史交接不自动
确认，已建立有效恢复血缘的旧暂停/失败不再重复占用注意事项计数。

状态采用原子文件替换和单进程锁。Git 提交与计划写盘仍是两个操作；在二者之间崩溃时，
恢复前需核对分支与块证据，本切片不保证跨进程或跨 Git/台账的恰好一次执行。
后台开发提问已在下节接入；未增加自动回答或外向权限。

## 后台开发提问与原任务回答

明确所属会话的 `POST /api/tasks` 开发任务及其 dev-resume 已开放结构化问答。查询中的
`development` 包含 version=1、owner_session、plan_id、root_task_id、round、questions、
tainted 和 limits。限制为 max_steps=16、max_attempts=2、max_rounds=3、max_questions=2；
它们约束实现 Agent、每块修复及问答血缘，不表示整个计划的费用硬预算。
问题除通用字段还包括 plan_id、block_id、plan_revision 和 branch。顶层 questions、session、
round 同步投影，供 HTTP 回答记录与任务卡核对。

`blocked` 仅在原隔离执行器完成未提交工作树清理后保存；等待释放原任务槽，无模型请求。
此状态不能走普通恢复；必须回答或显式取消。CLI/IM 的独立开发、模型回合内工具和无稳定
owner 的旧任务不注入该工具。问答路径的块串行执行，避免并行工作树仍活动时接受答复。

`POST /api/tasks/{id}/answer` 使用研究答复同形请求：

```json
{
  "session": "owner",
  "round": 1,
  "question_id": "question-0123456789abcdef",
  "answer": "实现测试环境的配置"
}
```

只接受上述四项严格类型字段，round 为提问时的 1 或 2，answer 为非空白且最多 2000 字符。
成功返回 202 和当前开发任务视图，附带 replayed、answered_question_id；首次任务 queued、
原任务 ID 不变、round 加一，答复先保存再排队。Web/Desktop 主 Agent 的 task_answer 使用
同一服务，所属会话由控制方注入，不接受模型传入 session、预算或权限。

同一答案忽略首尾空白后幂等，即使已 done/cancelled/interrupted 也仅返回现状；不同答案、
错归属/轮次/问题、过期、取消、计划摘要/块/分支变化、权限收紧或清理未完成返回 409。
队列容量满为 429，保存失败为 503，非法字段为 400/422。回答保存后的计划摘要在实际
执行前再次校验；答复和块执行前重载原项目权限。失败不消耗问题或启动模型。

取消 blocked 会关闭未回答问题；同一血缘最多两次问答、三轮，手动恢复继承限制与记录。
重启保留 blocked；已回答的残留 queued/running 转 interrupted，答复重放不能自动执行。
需核对证据后从最新停止任务显式恢复。提问阶段崩溃但未证明清理则关闭问题并 interrupted。
完成继续走原任务收件箱与独立处理回执，回答不构成验收、授权或 Goal 达成。
测试见 `tests/unit/test_dev_questions.py`；当前实现和后续范围见 PRD 第 24 节。

## 已删除：依赖、链式额度与覆盖扫描

2026-12-04 收敛时删除了建立在下派任务上的依赖与覆盖机制：请求里的 `depends_on`、`chain_limits`，
`POST /{id}/release`，主 Agent 工具 `task_release` / `task_reconcile`，依赖失效核对与下游发现，
持久分页覆盖、覆盖资料的归档/导出/释放/退役，以及 `vc coverage-*` 离线核验命令。
没有前端调用它们，常驻主机的任务台账里也没有这类记录。现在每个下派任务都是独立的，
只受单任务的 `max_steps`、`timeout_seconds` 和 3 轮上限约束。旧设计见 git 历史。

## Desktop 工作看板入口（2026-10-07）

Desktop 看板只读复用原 `/api/runtime-inbox` version=1 和原 runtime/会话导航；没有新增
看板写 API、任务副本或调度池。项目/会话/Goal 筛选固定 runtime 身份，done 摘要缺完整
验收与交接证据时仍为待核对。卡片操作回到原项目/owner_session/task_id，由原任务卡
或 Goal 接口执行权限、轮次与版本检查。“设置 Goal”仅打开原目标面板，不能创建即
执行或放宽权限。摘要覆盖范围、失联/版本未知与下一阶段合同见 DESKTOP_TASK_BOARD.md。

### 看板任务 lifecycle 摘要（第 37 节）

`GET /api/runtime-inbox` 的任务条目兼容增加可选 `lifecycle` version=1。execution/kind、
review、handling、validity、round/revision、column/label、recovered_by 分别投影执行、
验收、交接、依赖观察和原恢复血缘。依赖只核对本次 200 条前缀，总额 2048 次内存
来源读取，不补扫；未覆盖/损坏/耗尽 unknown，观测冲突或已固定失效 invalid。
任务注意事项计数改用同一领域投影，包含 done 待验收/待交接，不漏计历史失效。

客户端只消费通过版本、执行状态及完成组合校验的摘要；未知/矛盾回退待核对。已完成
不等于持久交付或 Goal。原 `owner_session` 保持 sid- 身份，Desktop 在导航与筛选边界
去掉单个前缀，不更改请求授权身份。原任务/回执写接口及权限、轮次、版本门不变。
详情见 DESKTOP_TASK_BOARD.md，第 36 节的无 lifecycle 保守路径继续兼容旧服务。


### Desktop 精确 Goal 查看（PRD 第38节）

继续使用既有 `GET /api/goals/{goal_id}`，GatewayClient 增加 `getGoal(id)` 适配。
客户端 ID 按路径段编码；响应 ID 必须与请求完全相同，404/错误保持未核验。
看板导航携带来源 runtime、可选目标 ID；Goal 为项目域，不为查看目标切换来源会话。
无 ID 打开列表；有 ID 只展示该单项目标。请求代次与 client 身份防止迟到结果串项目。
未新增 Goal 关联写入 API，未改 TaskLedger、预算、授权、回执或 achieved 合同。


### 本机角色模型（PRD 第39节）

原 `.vortoone/agents/*.md` 的 `model: local:<完整模型ID>` 使用已登记的
`VORTOONE_PROVIDER_LOCAL_BASE`/`_KEY`，复用原 role 客户端与执行池。
精确回环地址可以空 Key，用固定非秘密占位符；本机要求鉴权时必须使用本机 token。
不增加请求字段或客户端自授模型/provider权限，不把本机供应商视为硬预算 provider。
格式与 Desktop/CLI 配置步骤见 [本机模型接入](./LOCAL_MODELS.md)。


### 原生工具依赖及本机兼容响应（PRD第40节）

原角色文件装配沿用 `VORTOONE_NATIVE_TOOLS`，不扩大角色工具权限。
请求原生tools但缺OpenAI SDK时明确失败，不能静默按普通chat处理。
原SDK响应无usage时返回结果且usage为空对象，不能作为精确provider用量或硬预算证据。
临时真实SDK验证只读角色与流式合同，不新增任务API、模型选择授权或自动推进。


### oMLX配置入口（PRD第41节）

沿用已有OpenAI兼容供应商登记：`VORTOONE_PROVIDER_OMLX_BASE` / `_KEY`与
`model: omlx:<完整模型ID>`；原HTTP任务入口不新增模型选择或自授权字段。
Desktop独立oMLX预设官方默认8000，可按实例实际端口修改；服务鉴权需要自己的Key。
模型清单成功不等于实际推理/工具能力或硬预算，当前实例发现记录见LOCAL_MODELS。

### Desktop会话信息补充（PRD第57节）

`GET /api/agent/sessions`原`context`投影增加`compact_enabled: boolean | null`：
true启用、false关闭；缺失或null为旧runtime未知，客户端不得推断启用。
`will_compact`仅表示下个模型回合开始前的压缩条件，不是压缩完成凭据；百分比与tokens
是最近runtime快照的估算，`max_tokens`为历史管理预算，不是provider窗口/费用硬限制。
原始会话结果、actor执行门与任务生命周期不变。此读取不启动推理/压缩，不扩大授权。
Desktop的`/info`等是本地菜单动作，不是新增HTTP命令或模型工具。effort和手动压缩未接通。

## Desktop执行投影与只读确认核对（第64节，0.1.9）

工作台读取原agent_plan、agent_tool/activity和TaskFeed，按owner_session精确匹配sid；
快照列表不是完整任务图/验收证明。开发任务仍从原任务卡展开依赖图；父任务不等同前置依赖。
`done`、验收、交接处理、持久交付、Goal各自保留。无下派接口或执行池变化。

WS加法合同（原版本10）：
- 入站`agent_confirm_check`必需`id`、`nonce`，各按最多128字符回显。
- 出站`agent_confirm_state`必需`id`、`nonce`、布尔`pending`。
- 仅当原待确认Future未结束且所属会话与当前连接相同才pending=true；未知、结束、跨会话均false。
- 查询不调用set_result、不改变批准/拒绝、不返回审批文字。false不代表操作成功或已批准。
- 原`agent_confirm_response`、归属检查、去重Future及`agent_confirm_closed`不变。
- 客户端发送后等待closed；不确定失败时先手动check，仍pending才重新启用人工答复。
  核对8秒无回执仍保留卡、不开自动重试。id/nonce/client/sid隔离旧响应，跨归属不批准。

第65节导航修正（0.1.10）：原看板/任务/目标/待处理放主区域任务中心；
会话侧栏不再投影TaskFeed下派列表或全局计数。数据/接口/所属身份/审批/验收合同不变。
