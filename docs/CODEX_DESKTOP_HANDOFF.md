# VortoOne C7 · 从 Codex 桌面端接管原会话并继续开发

2026-12-11 · 工程设计与实施交接 · 待实现、待桌面端实测

**我在 Mac 的 Codex 桌面端直接开了一个会话，做到一半打开 VortoOne，找到它，点「接管并继续开发」，说一句「接着做，跑完测试」。它记得上文，能改我刚才那份代码，我也能回到 Codex 原会话接着做。**

首发范围为同一台 Mac、同一本机所有者、同一个原生 Codex 账号下的本地持久主会话和本地 Git 项目。首次连接和项目写入由本人确认。无需预先从 VortoOne 启动 Codex，无需创建 Agent、Work 或 Channel，无需复制会话 ID、重述任务、配置 socket 或另起终端。远程、云端、临时会话、归档和子线程暂不承诺可接管。

## 1. 新会话从这里开始

基线为 [C6 变更 #1366](https://github.com/DingHappy/VortoOne/pull/1366) 的 `a8b17f73`，包含 [C1–C5 #1365](https://github.com/DingHappy/VortoOne/pull/1365)。先看[已有验收记录](CODEX_SESSION_ACCEPTANCE.md)和[第三阶段设计](CODEX_SESSION_CONTROL.md)。核对所在分支及未提交改动，若已压缩合并则按第 7 节的接口和测试核对等价实现。

```sh
git status --short --branch
git show --stat a8b17f73
git merge-base --is-ancestor a8b17f73 HEAD
```

**第一步先做 C7.4 的桌面端实验。** 直接在桌面应用里新建一条专用测试会话，测清原端在什么时候释放写入权，再选接入路径。先跑通一个真实项目从桌面到 VortoOne 再回桌面的最小流程。若必须手动释放，照实记录并继续完成可行的路径。不要把模拟结果写成桌面验收。不要动用户正在工作的会话。

| 交付项 | 优先级与顺序 | 完成判据 |
| --- | --- | --- |
| C7.4 真实桌面端验证 | P0，最先探测，最后复验 | 建立第 2 节基线，记录持有者、释放动作、上下文、文件和回程证据 |
| C7.1 个人开发权限 | P0 | 在有日常规则、指令和技能的配置下，能核验并使用本人确认的有效权限，保留受管 Agent 的隔离策略 |
| C7.2 原项目续写 | P0 | 在原线程、原目录完成修改、测试、查看差异与交还。另选隔离 worktree 为增量能力 |
| C7.3 原生排队 | P0，独立验收 | 忙碌时本人可明确投递下一条，能区分排队与执行。无可靠能力时关闭，不阻塞空闲接续 |
| C7.5 服务发现和版本适配 | P0 先覆盖本机组合，P1 扩展 | 自动核验当前可用的官方端点和能力。发现失败仍保留独立历史与释放后接续路径 |
| C7.6 双向交接与同轮操作 | P0 交还，P1 实时操作 | 桌面能再打开原线程。仅在原服务确实承载当前轮时开放共享插话、停止 |
| C7.7 交给 Alex | P0 守住个人权限，P1 优化委托 | 本人选择分享范围，Alex 通过独立授权执行。个人会话没有自动接单入口 |

## 2. 首条验收用例要在两款桌面应用之间完成

记原生线程为 `T`，桌面端第一轮为 `R1`，在 VortoOne 发送后的新一轮为 `R2`。同一标题、同一目录、相似回复都不足以证明是同一个 `T`。

### 准备与首次探测

1. 使用专用测试 Git 仓库，初始提交含 `calc.py` 中的 `def add(a, b): return a - b` 和 `test_calc.py` 中断言 `add(2, 3) == 5` 的 unittest。另留三份与修复无关的已暂存、未暂存和未跟踪改动，记录分支、HEAD、索引及文件摘要。使用普通个人配置，不要求清空 `~/.codex`。
2. **直接在已登录的 Codex 桌面端新建本地会话**，选择该项目。仅在对话中给一个随机校验词，请它运行 `python -B -m unittest -v test_calc`，解释失败并等待，先别修复，也别把校验词存到项目。确认真实退出码非零。另建一条相同项目、相近标题的会话，验证不会误接。
3. 对照记录运行中、等待审批、已结束但窗口仍打开、切换到其他会话、关闭测试标签页后各状态。需要时另用独立测试线程。分别记录历史可见性、候选服务是否已加载 `T`、原生状态与当前轮、能否取得写入权及延迟。只读探测不调用 `thread/resume`。写入权实验限本人已确认交接的测试线程，每次实验结束后归还再测下一状态。
4. 找到**最少的必要动作**。优先验证桌面应用保持打开、用户全程只操作 VortoOne 即可继续。若需在桌面端进行某个动作，记录准确步骤与适用版本。不能把切换窗口、关标签、等待若干秒或某端报告空闲当作已经释放。

首次实验先回答一个决定实现路径的问题。**当桌面端已完成一轮、仍停留在这条会话时，VortoOne 能否安全开始下一轮？**

- 若独立进程能获原生写入权，优先沿用 C6 的恢复路径。无需先解决桌面实时订阅。
- 若桌面服务仍持有线程且存在官方接入点，验证该服务是否支持显式移交和冲突仲裁。同一服务接受多个客户端订阅时，仅凭恢复成功不能宣称独占。
- 若两条路径都不通，记录阻塞证据，测试最小手动释放步骤。原生排队单独评估，不用它替代接管。

### 完整验收

| 步骤 | 用户看到和执行的操作 | 必须拿到的证据 |
| --- | --- | --- |
| 找到 | VortoOne 桌面端 → 我的会话 → Codex → 本机历史 → 选择刚才的会话 | 零 Agent。正确项目、最近消息、失败测试可辨认，原生身份匹配 `T`，读历史不启动推理 |
| 接管 | 点「接管并继续开发」，核对原目录、分支、未提交改动、权限范围并确认 | 原账号、原生历史文件、`thread.id`、实际 cwd 与目标一致。没有 `thread/start`、fork、`turn/start` 或自动消费旧队列。成功后显示「由你在 VortoOne 控制 · 原项目可写」，输入框为空 |
| 继续 | 只发「继续刚才的修复，运行测试，回复之前的校验词」 | 仅一次 `turn/start`，`R2 ≠ R1` 且仍在 `T`。不通过提示词补发历史或校验词。收到正确校验词，真实工具在原目录执行，测试退出码变为 0 |
| 验证产物 | 在 VortoOne 查看文件变更、命令、输出和退出码 | 从磁盘独立验证 `calc.py` 的预期变更并复跑测试。三份既有改动及暂存状态保留，无额外提交。只看模型回复不能通过 |
| 交还 | 点「交还 Codex」，从桌面端原列表重新打开同一条会话，再追问一次修复内容 | 交还自身零推理，VortoOne 旧控制令牌失效。桌面能看见 `R2` 和真实文件，在同一 `T` 产生 `R3`。记录是否需刷新或重新打开 |

**结论分开写。** 原端无需额外操作，以上全链路通过，才标记「桌面原会话直接接续通过」。若必须回原端释放，标记「手动释放后接续通过」，保留直接接续缺口。若仅能投递下一条，标记「原生排队」。运行中原轮 `R1` 的共享控制另验，需控制权仲裁的独占接管另验。任何一项都不能用 CLI 互接、模拟端点、复制历史、新建线程或换目录代替。

## 3. 已知事实与待证假设

以下为 2026-12-11 的本机观察和临时实验，供选择实现路径。版本变更后重测。临时实验需补成可重复的测试。

| 证据 | 已观察到 | 仍需验证 |
| --- | --- | --- |
| [C6 实现与验收](CODEX_SESSION_ACCEPTANCE.md) | 可浏览本机历史，在原端释放后用只读项目权限恢复原线程。在显式配置的同一 CLI 服务上可共享当前轮 | 当时桌面应用 `26.1209.21633` 仅核对安装版本。没有完成桌面原会话写代码的验收 |
| 真实桌面会话，只读探测 | ChatGPT for macOS `26.1209.22210`，CLI `0.172.0`，本机托管 App Server `0.177.3`。一条正在使用的桌面会话出现在 `thread/list`，`source=vscode`，目录匹配。该服务报告 `notLoaded`，完整分页的 `thread/loaded/list` 中没有它 | 历史可见与实时控制是两项能力。不能按 `source` 名称断定客户端，也不能凭 daemon 存在推断它持有目标轮。未对这条真实会话排队或写入 |
| 日常个人配置 | 本机有 `rules/`、全局 `AGENTS.md` 和额外 Skills。C6 的 `_safe_config` 返回 `read_only`，即使会话已释放也可能只能浏览 | 分离个人开发与受管执行的配置校验，证明实际生效的权限和指令 |
| 两个官方 CLI 进程、临时账号与仓库、回环模拟模型 | A 释放，B 用实验性可写配置接回同一 `T`，保留首轮标记，真实工具写入文件。`0.172.0 → 0.172.0` 测过原目录与另一临时目录。`0.177.3 → 0.172.0 → 0.177.3` 测过原目录写入和原端重开 | 尚未证明日常个人配置、完整 Git worktree、真实桌面客户端或成品 VortoOne 的写入链路 |
| 同源历史、独立进程队列实验 | A 持有运行中的 `T`，B 投递。两边都看见同一条目，原轮结束后出现新轮，输入被消费一次。空闲样本在 2 秒观察窗内未自行推理 | 真实桌面是否消费、何时消费、是否能可靠核销、空闲时怎样唤起都需另测 |

## 4. 接管决策与用户操作

界面优先回答三件事。**现在谁在执行？我现在可以做什么？下一条消息会在哪个目录、哪一轮执行？** 版本、进程和端点放在诊断详情里。历史、发下一条、同轮插话、原目录写入分别判断。

| 核验结果 | 主操作与提示 | 执行约束 |
| --- | --- | --- |
| 已发现历史，尚未取得写入权 | 「接管并继续开发」先显示范围和需要确认的条件 | 连接、预览、取消不取得写入权。确认后尝试原生仲裁，成功前不显示已接管 |
| 原端正执行，能证明同一服务正在承载同一轮 | 「查看进度」「插话」「停止本轮」，注明「与 Codex 共享，审批在原端」 | 仅显式加入共享后开放已验证动作。两端仍有输入能力，不能声称独占 |
| 原端占用，无法控制当前轮 | 「等待接管」「回到 Codex」。已验证原生队列时加「发到下一轮」 | 等待仅刷新状态和提醒，草稿留在本地。用户重新确认后接续。禁止静默停止或自动发出草稿 |
| 原端空闲但仍占用 | 提示经该版本验证的释放步骤，提供「重新检查」 | 没有验证过的释放步骤就明确显示「原端仍持有会话」。不能按空闲时间强抢 |
| 本人已在 VortoOne 获得原线程写入权 | 显示当前项目、可写范围、输入框、命令、审批、差异和「交还 Codex」 | 仅本人可以发送。新到的 Channel 指令、Alex 工作和其他设备请求都不能进入该线程 |
| 只能按 C6 的项目只读模式继续 | 「只读继续」，明确提示不能改代码 | 本人另行选择。写入失败时不可静默切换到只读模式或新建会话 |
| 账号、目录、权限、队列或回执不确定 | 显示具体原因及「重新核对」或「重新授权」 | 暂停执行。仅在仍有读取权时保留历史，授权丢失时收起私人内容 |

### 4.1 发现与能力核验

- 复用 `ExternalCodexCatalog` 的账号、本人、设备、工作区信任和不透明 `ref`。按当前账号和项目分页。诊断已知测试线程时可给 `thread/list` 设置 `includedThreadIds=[T]`、`currentAccountOnly=true`、`useStateDbOnly=true`、`modelProviders=[]`，保持现有来源过滤。用户无需提供 `T`。
- 分开识别历史查询进程、恢复线程的 CLI、可能持有当前轮的服务。通过 `codex --version`、`codex app-server daemon version` 及官方连接方式核验可用版本。检查本机 Unix socket、父目录、链接实际目标的所有者、权限和文件身份，重新连接时复验。无受信端点则跳过共享路径。禁止扫描私人进程接口、注入桌面应用或操作其内部数据库。
- 按 [Codex App Server 协议](https://learn.chatgpt.com/docs/app-server) 完成 `initialize`、`initialized` 握手，核对 `codexHome`、账号与协议能力。用 `thread/loaded/list` 完整分页并结合 `thread/read`、当前轮和事件判断该服务能否操作目标。`notLoaded` 仅描述被查服务。`idle` 也不能证明其他写入者已退出。
- C6 的执行器与共享握手对 `0.172.0` 有明确限制。对读取、恢复、队列、同轮控制分别维护已测版本组合与失败原因。覆盖当前机器的两个版本及交叉组合。未经验证的写操作保持关闭。不能全局删掉版本判断、替用户升级 CLI 或重启其服务。

### 4.2 原线程接续、恢复与交还

1. 本人确认接管后，在独立于 `ref` 的原生线程范围和实际工作目录范围内串行仲裁。不同组织入口、浏览器页和本机后端进程不能重复拿到同一线程。目录冲突时提示正在操作的范围。本地预约只约束 VortoOne，原端仍以 Codex 自身写入权仲裁为准。
2. 锁内重新核对账号、原生来源、`sourceVersion`、目录、配置、待审批、未决回执和两套队列。先暂停 VortoOne 队列。原生队列有待发项时提示回原端处理。不能证明恢复过程不会自动消费旧输入时禁止接管。预检与恢复之间出现并发入队也要覆盖，不能依赖单次空列表保证安全。
3. 使用原 `CODEX_HOME` 和经核验的可写配置，调用 `thread/resume(threadId=T)`，由官方运行时裁决占用。拒绝或争用就保留草稿，提示等待。核对返回的 `thread.id`、历史文件、账号、实际 cwd、输入能力、权限、指令和轮次。发现不同线程、活动轮或策略偏差就停止并核对，禁止回退到 `thread/start`。不可删除锁、复制会话库、改写 JSONL 或强杀原端。
4. 绑定成功后生成新 `controlEpoch`，仅本人显式发送才允许 `turn/start`。执行中展示原生事件，插话带 `expectedTurnId`，停止带当前 `turnId`，等待匹配的 `turn/completed`。停止不撤销已经落盘的修改。收到旧轮完成事件不得覆盖新轮。
5. 「交还 Codex」先核对没有执行中的轮、待答审批、在途命令和未决队列。仍在执行时提供等待或另行确认停止。撤销本地控制权，清理自己持有的连接、预约与订阅，保留历史、产物和回执。共享模式只退出本连接。按[官方协议](https://learn.chatgpt.com/docs/app-server)，最后一个订阅退出后可能延迟卸载。区分「已从 VortoOne 释放」和「桌面已重新取得控制」。禁止为验证释放再次抢占。
6. 中途崩溃、断线或账号变化时冻结发送。按命令记录、原生历史、队列和实际文件核对。无法确认结果就显示「结果待核对」，不能自动重发、自动重新取得写权限或将旧审批转给新连接。

### 4.3 原生排队与同轮控制独立验收

[官方 CLI 的 `codex queue`](https://learn.chatgpt.com/docs/developer-commands#codex-queue) 提供向已有会话排消息的入口。产品优先使用在目标版本已验证的原生 RPC，避免把正文放进命令行参数或日志。下例为本机实验形状，按该版本 schema 验证后再启用。

```json
{
  "method": "thread/queue/add",
  "id": 11,
  "params": {
    "threadId": "<T>",
    "clientUserMessageId": "<UUID>",
    "input": [{"type": "text", "text": "请在下一轮运行测试", "text_elements": []}]
  }
}
```

- 发送前提示「将在 Codex 原端按原端权限执行」。只接受本人明确投递。持久化 `commandId` 与 `clientUserMessageId` 的一一对应，收到 `queuedSubmission` 后用 `thread/queue/list` 核对。把原生队列与 VortoOne 本地队列分开展示。同一条不能走两条路径。
- 依次展示「已提交」「原端已排队」「原端新轮已开始」「已完成」。必须有可关联的原生回执或新轮事件才能前进。条目消失、超时、CLI 退出码为 0 都不足以确认执行。不能确认时停在待核对，不再补一次 `turn/start`，不自动使用 `--resume` 或删除其他端的条目。
- 共享当前轮沿用 `SharedCodexSession`。本人明确点击加入后才允许在同一服务上订阅，订阅前后核实同一 `T/R1`，只允许绑定此轮的插话、停止。若端点已换、轮次已变、正在审批或回执未知则阻止变更。要承诺运行中独占，还须证明原端在交还之前无法再发冲突命令。

## 5. 本人开发的权限与代码边界

C6 的 `_safe_config` 会拒绝多种日常配置。`_launch_original` 用 `_app_settings(..., False)` 和 `_prove_isolation(..., False)`，`SessionRunConfig.write` 默认关闭。底层 `start_thread` 还检查审批策略、权限标识、指令来源与实际目录。**仅把两个布尔值改成真，既解决不了配置兼容，也无法证明执行范围正确。**

### C7.1 个人开发配置

- 保留 C6 只读接续和 C1–C5 受管模式。新增仅限本机本人的个人开发配置，复用原生账号与历史，不拷贝凭据。授权绑定本人、设备、信任版本、账号、`T`、目标目录和配置指纹。不得转交给其他成员、后台任务或 Agent。
- 启动前核对全局及项目 `AGENTS.md`、rules、Skills、MCP、hooks、插件、环境与组织强制策略。区分指令文本和会执行代码的能力。对本人明确同意且可验证的部分生效，其余在执行前明确禁用并显示差异。若无法在启动前约束副作用或无法遵守强制策略，保留只读并指出原因。不能要求用户删除日常配置或开启无限权限。
- 握手后按该模式校验实际生效的指令来源、写入根、网络与审批政策。增加无害的全局规则、项目指令、技能和启动钩子测试夹具，证明允许项确实生效、未授权项没有执行。配置变化或权限扩大时重新预览确认。
- 项目内限定写入和本地测试是首条用例所需权限。超出授权范围的操作仅在支持原生审批时由本人逐次决定。应答绑定连接实例、`T`、轮次、请求 ID 与 `controlEpoch`，只能响应一次。未知请求拒绝，过期请求作废。共享时保留原端审批。

### C7.2 原项目与工作副本

- **默认选中原工作目录，确认后才写入。** 展示绝对目录、仓库根、当前分支或分离 HEAD、工作树、已暂存/未暂存/未跟踪概况。保留从项目子目录启动的 cwd，不悄悄切到主仓库或默认分支。仓库写入范围若大于原 cwd 须明确展示并授权。
- 接管前记录基线。验证真实路径、目录身份、Git 工作树、索引及已有改动。权限覆盖实际工具进程，保护 `.git` 及其真实元数据目录、原生凭据、VortoOne 私有状态和未授权路径。路径替换、符号链接越界、分支切换或外部并发修改时暂停并提示核对。无法判明归属的差异标为待核对。
- 结果展示本轮改动与接管前已有改动的区别。不得隐式暂存、提交、切分支、清理、重置或覆盖用户已有改动。失败和停止后仍保留现场与差异。
- 可选「新建隔离工作树」须另行确认起点与未提交改动的处理。只有验证同一 `T` 的实际 cwd 已切换、写入仅落在目标且可安全交还时才开放。记录工作树位置及回程目录，不自动合并或删除。原目录测试必须独立通过。

### C7.7 与 Alex 的关系

私人会话继续由本人控制。关联 Work 只建立私人关联。沿用 C6 的预览与确认流程，只将本人选定的摘要或产物交给独立的 Alex 草稿。团队可以看到明确提交给 Work 的内容。不得分享原生会话引用、历史、审批、私人配置、订阅或控制权。取消关联和交还 Codex 均不触发 Alex 执行。

## 6. 建议接口与持久化

以下为新增设计，沿用现有 `…/personal-codex/external/sessions/{ref}`。所有请求继续使用本机所有者认证和 `no-store`。客户端不指定原生 ID、任意文件路径、执行文件、服务地址或原生权限参数。

| 接口 | 契约 |
| --- | --- |
| `GET /history`、`GET /runtime` | 保留 `control` 的四种取值。另报 `writeScope`、`canAttemptResume`、`canQueueNative`、`canSteer`、`canInterrupt`、`reason`。目录项 `capabilities.continue` 只表示可以进一步核验 |
| 新增 `POST /handoff-preview` | 输入 `sourceVersion` 和目标类型。仅预检，返回目标、变更摘要、配置差异、审批归属、阻塞原因及短时有效的 `previewId`。不启动模型或恢复线程 |
| 扩展 `POST /continue` | 保留旧请求的只读语义。个人开发须携带 `commandId`、`sourceVersion`、`mode=personal-development` 和确认过的 `previewId`。服务端绑定真实目标和权限，过期或变更则要求重新确认 |
| 新增 `POST /native-queue` | 独立于已接管的 `/commands`。仅接收本人确认的文本、版本、命令 ID 和目标轮条件。复核原端状态，保证不会意外启动空闲会话。无法保证时禁用 |
| `POST /shared`、`POST /commands`、`POST /return-to-codex` | 复用订阅、控制和交还。校验控制版本和预期轮次。按 `commandId` 可查询所有交接与排队回执，释放后仍可查本人记录 |

在原有命令账本上扩展签名，纳入身份范围、原生目标、动作、来源版本、执行模式、已确认的目录与配置指纹、轮次和内容摘要。同一命令同一参数只返回原回执，重用 ID 改参数返回冲突。重试先验本人权限并查回执，再判断预览是否过期，避免成功请求因版本更新被误重放。首次执行先持久化意图，再触发原生副作用。断线后先对账，迟到事件按连接代次和轮次丢弃。

[现有环境开关](ENVIRONMENT.md)中 `VORTOONE_CODEX_EXTERNAL_READ` 默认开启且仍须首次连接同意，`VORTOONE_CODEX_SESSION_CONTROL` 默认关闭，`VORTOONE_CODEX_SESSION_PROJECTS` 服务于受管副本。建议新增默认关闭的 `VORTOONE_CODEX_EXTERNAL_DEVELOPMENT` 用于分批验证个人写入与投递。`VORTOONE_CODEX_EXTERNAL_SOCKET` 保留显式配置兼容。正式界面由应用提供启用和授权入口。关闭时停止新动作，保留必要的退出、交还与回执核对。

## 7. 代码入口与回归

| 位置 | 实施要点 |
| --- | --- |
| [外部目录](../src/workflow/staff/codex_external_catalog.py) | 保留 `_list_args`、`resolve`、`assert_current`、`native_account_scope`。分离历史可读性和写入能力 |
| [外部接续](../src/workflow/staff/codex_external_control.py) · [原生适配器](../src/agents/codex_app_server.py) | 拆分 `_verify_source`、`_safe_config` 和模式校验。贯通 `_config`、`_launch_original`、`_prove_isolation`、`start_thread` 与 `_receive_request`，不放宽原有默认模式 |
| [共享服务](../src/workflow/staff/codex_external_shared.py) | 复用 `_socket`、`verify_and_subscribe` 与回执。独立封装能力探测和原生排队，不把不同进程当成同一服务 |
| [控制器](../src/workflow/staff/codex_session_control.py) · [持久状态](../src/workflow/staff/codex_session_state.py) | 扩展 `external_operation`、`_open_native`、`_guard_external` 与 `_external_finish`。将作用域、配置和目录纳入连接复用条件及重启核对 |
| [项目检查点](../src/workflow/staff/codex_managed_project.py) · [私人关联](../src/workflow/staff/codex_external_associations.py) | 参考检查点与产物收集逻辑，隔离受管副本和个人原目录。保留现有关联权限 |
| [API](../src/web/routers/app_api/codex_external.py) · [客户端类型](../frontend/packages/client/src/api/types.ts) | 扩展严格请求模型和路由基线。沿用 `_owner_scope`、`_write_authorization` 和 `external_mutation`，每次变更前复验 |
| [历史页](../frontend/apps/web/src/pages/ExternalCodexSessions.tsx) · [控制面板](../frontend/apps/web/src/components/new-agent/CodexSessionPanel.tsx) · [命令](../frontend/apps/web/src/components/new-agent/useCodexCommands.ts) · [事件](../frontend/apps/web/src/components/new-agent/useCodexRuntime.ts) | 复用现有页面。补确认、阻塞原因、审批、项目差异、交还和翻译。待处理命令按本人、会话、模式和目标隔离 |

### 开工基线

以下专项在 `a8b17f73` 上通过，后端与路由 28 项、前端 12 项、官方 CLI 原生集成 4 项。原生用例依赖 macOS、适配的 CLI、`zstandard` 和回环服务。它们只覆盖已有能力。

```sh
python -B -m pytest -q --tb=short -p no:cacheprovider \
  tests/unit/test_codex_external_catalog.py tests/unit/test_codex_external_control.py \
  tests/unit/test_codex_external_sessions.py tests/unit/test_codex_app_server.py \
  tests/unit/test_codex_session_control.py tests/unit/test_codex_session_controller.py \
  tests/unit/test_codex_managed_work.py \
  tests/integration/test_server_smoke.py::test_route_inventory_matches_baseline

(cd frontend && node --import tsx --test tests/codex-session-control.test.ts \
  tests/personal-codex-sessions.test.ts tests/personal-codex-attachments.test.ts)

VORTOONE_TEST_NATIVE_CODEX=1 python -B -m pytest -q --tb=short -p no:cacheprovider \
  tests/integration/test_codex_external_catalog_native.py \
  tests/integration/test_codex_external_handoff.py \
  tests/integration/test_codex_external_shared_native.py
```

### C7 必补测试与交付记录

扩展 [原生接续夹具](../tests/integration/test_codex_external_handoff.py) 的 `native_fixture`，把上面的临时实验固定下来。桌面验收另列，不能由自动化夹具替代。

| 场景 | 最低断言 |
| --- | --- |
| 真实桌面往返 | 第 2 节全部证据。空闲、执行中、待审批分别记录，说明是否需要回原端操作 |
| 两进程与队列 | 同版本和跨版本。持锁拒绝、释放后原线程写入、队列已有内容、并发投递、原端消费一次、空闲未消费、回执丢失不补发 |
| 并发与恢复 | 两窗口或两个组织同时接管、不同线程写同一工作树、同命令重试和改参、接管或交还中断、应用重启、旧轮事件迟到。最多一个有效写入者 |
| 权限与真实文件 | 日常配置、未授权 hooks、路径替换、已有 Git worktree、子目录、脏索引、测试失败、停止、审批拒绝、配置漂移。保留已有修改，拒绝越界 |
| 身份和旧版兼容 | 切换账号、撤销授权、其他成员或 Alex 尝试读写、旧版无模式请求、开关关闭。C6 只读和 C1–C5 受管流程继续通过 |

交付时更新 [验收记录](CODEX_SESSION_ACCEPTANCE.md) 与环境说明，附实际构建版本和逐项结论。记录桌面/CLI/服务版本、最少释放步骤、耗时、线程和轮次的脱敏标识、原目录一致性、推理次数、文件差异摘要、测试退出码、交还后原端再发结果。不要提交原始对话、校验词、账号、令牌或私人路径。无法完成的能力写明卡在哪一步、观察到的原生结果、界面降级与下次复测条件。

## 8. 可直接交给新开发会话

> 请按 `docs/CODEX_DESKTOP_HANDOFF.md` 实施 C7，先核对 C6 基线。先做 C7.4，在 Mac 的 Codex 桌面端新建专用测试会话，验证原端释放条件。优先打通本人从 VortoOne 找到并接管同一原生线程，在原项目修改代码、运行测试、查看差异、交还并从桌面继续。不要操作我的工作会话。分别报告无须回原端的直接接续、手动释放后接续、原生排队和同轮共享控制，附可复核证据。不要用 CLI 互接代替桌面验收。
