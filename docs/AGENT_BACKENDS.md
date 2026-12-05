# Agent 核心控制适配

> **已退役（2026-12-05，ADR-035）**：Codex 监管整体删除，本文描述的会话控制合同（`backends/control.py`、`backends/codex.py`、`entry.control_existing`）已不在仓库里，保留作历史记录。

方向是让助理、监督和交付逻辑复用有限的控制合同，各核心继续维护自己的上下文、工具与审批。当前只适配**已有会话**，不创建新的核心进程、任务库或执行池。

```text
常驻助理 → 人工批准 → Mac 观察员
                         │
               entry.control_existing
                         │
                  control_session
                         │
               SessionControlBackend
                         │
                   CodexBackend → 已有本机 App Server
```

## 当前实现

自有 Agent、CLI、ACP、已有 Codex 会话四类执行来源现已提供 [可扩展执行合同 v1](EXECUTION_CONTRACT.md) 的只读报告。会话控制合同继续独立存在；SessionState 可携带共同快照，控制器核对来源与状态一致性。ControlReceipt 可关联执行引用，仍只代表受理。

- `SessionState`：backend/session/turn 精确身份，running/idle/unknown 状态。
- `SessionControlBackend`：read_state、start_turn、steer_turn、interrupt_turn，以及明确声明的可用操作。
- `control_session`：宿主批准后的单次控制入口。重新读状态，核对会话/轮次和支持的操作，再选择启动、补充或停止；无法确认时拒绝。不自动重试、不切备用核心、不自动创建新会话。
- `CodexBackend`：通过观察员已有 RPC 连接实现合同；状态读取只取最近一轮的身份与状态，不拉完整对话。不更改模型、工作目录、沙箱或审批策略。
- Codex 观察员的 `run_action` 经 `entry.control_existing` 调用原控制器：不可变 SessionRequest 固定来源、会话、原动作和预期轮次，宿主显式提供已有 RPC 的适配对象，来源不匹配时在读取或写入前拒绝。入口不另写一份状态判定、不新建进程，不增加发送后重试或把受理改成完成。自动监管建议绑定产生建议的轮次；停止始终绑定原轮次。用户在自己的对话中明确要求发消息，仍可发到该会话的最新轮次。
- 只有主人交接过的会话才能拟动作（ADR-010）：其余会话只汇报、只提醒。目标按会话 id 定位，同名时拒绝。交接后主人自己在 Codex 里发起的那一轮，监管不拟下一步。

- `backends/acp.py`（ADR-014 S2 第一步）：Agent Client Protocol 通用客户端，一个适配器覆盖 DeepSeek Harness（`dsh --profile acp`）、OpenCode（`opencode acp`）等。一次会话只发一条提示：框架的每个权限请求交给宿主注入的判定函数，放行只选 `allow_once`、判定出错按拒绝；文件读写只在宿主给的根目录内，写入另需判定；不声明终端能力；出现非本地类别的工具调用即记为可能联网（宿主据此标污点）；超时先发 `session/cancel` 再结束进程组。子进程环境剥离操作密钥与 GitHub 令牌，常驻模式下 HOME / XDG 指到 `VORTOONE_WORKER_HOME/<框架>`。接入在 `agents/team_engines.py`（原为任务小组成员，小组已于 2026-12-05 按 ADR-034 第 3 批删除，现由登记的开发 agent 使用）：权限按角色判定（研究员只允许读、搜索、联网抓取，审查员只允许读；开发成员只允许在本轮一次性 worktree 内读写，命令和联网一律不放，测试由 VortoOne 用 `worktree.run_tests` 在沙箱里跑，改动落成项目仓库的本地分支，见 `agents/team_delivery.py`）。DeepSeek Harness 的审批不覆盖联网和只读命令，另用 `--patch` 按角色关掉工具；OpenCode 以 `OPENCODE_CONFIG_CONTENT` 注入全部 ask 的配置。

`ControlReceipt` 只代表核心接受请求。`turn/interrupt` 返回成功不等于进程已停止，`turn/start` 返回成功不等于任务已完成；后续状态和证据需要另行核对。

## 失败与并发边界

- 同一运行端的 Codex 巡视持有非阻塞跨进程锁，竞争者跳过，不重复认领；取消或进程退出释放锁。设置与进展写入另用短事务锁，判断等待期间仍可更新设置，结果返回继续复核授权。
- 监管记录只有不存在才按首次运行处理；读取失败、JSON 损坏或关键字段结构无效均保留原文件并报错，不清空认领、不恢复默认主动判断。写入复用原持久化工具；异常不能当作保存成功。开放问题及故障证据见 [框架可靠性检查](FRAMEWORK_RELIABILITY_REVIEW.md)。
- Codex 推进判断在调用模型前持久认领，同一轮最多尝试一次。结果分别记录为判断中、成功、失败或已过期；超时、格式错误或认领后进程中断会明确提醒「推进判断未完成」，不会静默当作已完成。
- 判断失败不自动重试模型。提醒未受理时可在后续巡视补报，受理后不重复提醒；`codex_supervision` 状态查询仍能看到待核对事项。用户先核对原 Codex 会话，确需继续时通过原会话发起下一轮；交接和批准规则保持有效。该状态不等于任务验收，也不新增后台模型请求。
- 模型等待期间收回交接或由主人重新驾驶会话，会使旧判断失效。判断已经完成、但下一步建议保存失败时单独说明「尚未发送」，不把失败记作成功，也不自动重新起草。

- 先拒绝错误核心/会话状态、未知状态、缺失轮次和不支持的操作。
- Codex 补充指令携带 expectedTurnId，停止携带 turnId；不会因为旧建议错停新轮次。
- 写请求超时、发出后连接中断、回执缺失或身份不匹配，抛 `ControlOutcomeUnknown`，动作记为结果无法确认（unknown），不能自动重放。只有 Codex 明确回错误或执行前核对不过，才记为没发出去（failed）。
- 还没收到过第一句话的 Codex 会话不接受外部发话；拟动作时就拒绝，提示主人先在 Codex 里说第一句。
- 取消向上传播，不能转换成成功回执。
- idle→start 之前虽有状态核对，协议没有通用的“上一轮必须等于 X”原子条件；不能声称完全消除了并发启动竞态。后续事件接入应继续依据核心的权威轮次身份对账。
- 此层不负责 actions.json 的持久恢复，也不把“发送未确认”自动解释成确定未送达。崩溃后的 sending 对账在 `scheduling/codex_watch.py`：认领后超过 10 分钟没有回执的动作标成 `unknown`（结果无法确认），不当成功或失败，不重发；观察员断网期间留着回执、恢复后补报，迟到的回执仍以实际结果为准。
- 宿主负责授权、后端选择和连接身份。模型输出不能选择任意宿主、修改权限或直接构造适配器。

## 与工具兼容的关系

[ToolRuntime](TOOL_RUNTIME.md) 管 VortoOne 工具的执行。Backend 管外部核心原生会话的控制。两层均已用于现有生产代码路径，但尚未连成一个可以在 Desktop 随意切换核心的产品功能。

MainAgent 仍是 Gateway 当前默认核心；Codex 自带的工具继续走 Codex 原有权限。若后续接自有核心或其它厂商核心，只实现其实际支持的控制能力，不假定跨核心上下文或审批可以直接迁移。

## 协议与验证

Codex 方法和回执语义依据 [官方 App Server 文档](https://learn.chatgpt.com/docs/app-server)：thread/read、thread/turns/list、turn/start、turn/steer、turn/interrupt。适配器采用严格回执检查，版本不支持时明确失败。

测试使用注入的假 RPC 与另一种不含 Codex 方法名的假核心，验证共用控制器、身份边界、状态重读、回执与取消行为。测试没有向用户真实会话发指令，不代表真实核心、当前安装版本或完整 Gateway 会话切换已验收。
