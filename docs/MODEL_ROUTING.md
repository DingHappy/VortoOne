# 主与子 Agent 的多渠道模型分工

可以让主 Agent 使用高能力模型处理规划、分发和结果核对，再让研究或实现子 Agent 使用另一模型。它们复用原运行时、任务台账、隔离工作区、确认门和验收流程；不建立另一套任务池。

## Desktop 配置

1. 在「设置 → 模型」配置默认服务与主模型。需要固定主 Agent 时，在聊天输入框选定模型；「自动」仍按原快速/强力档选择当前回合模型，与子 Agent 分工独立。
2. 需要跨渠道时，先在「其他模型供应商」登记各自的 OpenAI 兼容服务、凭据和模型。默认服务也可以通过一个中转同时提供多个模型。
3. 在「高级模型选项 → 主与子 Agent 模型分工」分别选择研究、实现和审查模型。`default:模型ID` 表示默认服务，`供应商ID:模型ID` 表示已登记渠道；模型 ID 的冒号标签保留。
4. 与上方主模型一起保存。原生确认框会列出分工，保存后按既有流程重启当前引擎；其它后台项目下次启动采用新配置。本轮开发没有修改用户的实际配置，也没有重启运行服务。

| 环节 | 配置位置 | 生效路径 |
|---|---|---|
| 主 Agent | 默认主模型、聊天输入框选择 | 原主会话规划、分发和汇总 |
| 研究子 Agent | `research` | 默认只读委派；未明确指定模型的自定义 read/deliver 角色 |
| 实现子 Agent | `implement` | 隔离实现子 Agent；未明确指定模型的自定义 dev 角色 |
| 审查子 Agent | `review` | 原隔离代码审查路径 |

留空使用默认服务模型，不保证跟随本回合在聊天框临时选择的渠道。角色文件明确的 `model` 优先；没有模型或写 `inherit` 时使用角色分工。高级调用方显式注入的测试/预算客户端保留原有优先规则，不能为了路由绕开其控制。General 仍不直接获得项目或编程工具；对登记项目的任务在目标实例执行，目标实例须配置自己的模型渠道。

这是操作者指定的分工，不按标价自动判断任务难度或自动升级模型。更便宜的单次请求可能增加返工；应按同题任务结果、重试次数和累计用量核对总成本。目前没有新增真实模型的节省比例结论。

## 常驻服务与 CLI

沿用原 `VORTOONE_MODEL_ROLES` 配置。下例全部为虚构标识，需替换为自己的服务和真实模型 ID；不要把凭据写进角色文件、对话或公开仓库。

```dotenv
DEFAULT_MODEL=planner-model
VORTOONE_PROVIDER_WORKER_BASE=https://worker.example.test/v1
VORTOONE_PROVIDER_WORKER_KEY=replace-with-private-credential
VORTOONE_MODEL_ROLES=research=worker:reader-model,implement=worker:coder-model,review=default:review-model
```

每个渠道只使用自身凭据，不拿默认服务的 Key 补另一端点。Desktop 对未登记渠道、缺凭据和包含分隔注入的角色目标拒绝保存。已知的默认服务冒号模型名会规范化为 `default:模型ID`，避免当成另一个渠道。旧配置没有角色字段时保持兼容；Desktop 未配置分工时注入显式空表，避免继承父进程中无关的角色配置。

CLI 的既有环境变量配置在渠道无效时仍会记录警告并回落默认；运行前可用 `describe_roles()` 核对是否生效。请求发出后发生服务异常，不新增自动转昂贵模型、跨渠道重放或绕过权限的策略。

## 执行记录与边界

普通委派任务在原台账记录当前轮次选择的渠道和请求模型，任务卡只展示与当前轮次匹配的记录。这里记录的是 `selected_request_target`，不证明供应商已经响应、模型内部权重或工具任务已经通过验收；旧记录不推断为本轮模型。供应商可能返回不同的模型标记，不能用配置名称证明实际权重。

子 Agent 明确切换普通模型名时，对传入的标准客户端复制配置，避免修改父 Agent 或其它并行子 Agent 的模型。新建副本的本地连接由委派/流水线调用方清理；其它调用方仍按其自身生命周期管理。显式注入的包装客户端不会被剥离来绕过预算。

子 Agent 的执行结果仍交给原父任务验收流程。选择了审查模型、写入模型目标或执行结束，都不能替代实际审查与验收。角色分工本身不增加文件、执行、联网、发送或发布权限。

## 每轮用量记录

每轮原委派在任务里留一条用量记录（`model_observations`，最多保留 3 轮）：渠道/请求模型、
任务经过时间、按模型的已记账响应 token、精确/估算来源、本轮状态和发起 Agent 的审查结论。
`task` 可带 `task_type`（analysis、coding、review、documentation、translation、extraction，
默认 analysis），这是调用方标签，不是系统验证过的分类。等待用户答复前已花掉的用量也记在原轮次。
任务经过时间包含工具执行和确认等待，不是供应商的纯推理延迟。

运行方可用 `VORTOONE_MODEL_PRICES` 给出明确的渠道单价（每百万输入/输出 token），记录里会附
费用估算。以下数字仅为演示，**不是任何模型报价**：

```dotenv
VORTOONE_MODEL_PRICES={"default:reader-model":{"input_per_million":1,"output_per_million":2,"currency":"CNY"}}
```

支持 USD/CNY/EUR，不换汇、不混加不同币种；缺价格、缺用量时费用保持 null。缓存优惠、阶梯价、
工具费不在估算内，也不能当账单（`billing_verified` 恒为 false）。

> 2026-12-04 起，建立在这些记录上的模型画像、继续/换模型评估（`task_model_profiles`、
> `task_model_assess`、评判器角色 `assess`）和候选模型成本比较已删除：没有前端在用，
> 生产台账里也没有这类记录。记录本身保留，专员恢复和任务视图仍在读它。

固定公开题的角色隔离、请求归属、离线 token 预估和静态题型路由回测在原标准评测里，
见 [模型配对与离线路由回测](./MODEL_POLICY_REPLAY.md)。

## 外部执行者（Codex / Claude Code CLI）

> **实验功能，默认关闭。** 主线由 VortoOne 自己的子 Agent 完成。只有同时设了 `VORTOONE_EXPERIMENTAL_EXTERNAL_WORKERS=1`，下面的角色表才生效；Desktop 在「设置 → 高级模型选项」里有对应开关（打开时弹原生确认，开关后重启当前引擎）。关着时 `cli:*` 选项不提供，已选的标注「不生效」，`vc doctor` / `vc workers status` 也会说明实验功能未开启。

### 两种模式，别混

| | 本机模式 | 常驻模式 |
|---|---|---|
| 场景 | 你自己电脑上的 Desktop / 终端 | 常驻电脑（服务器）上的 VortoOne 服务 |
| 判定 | 没设 `VORTOONE_WORKER_HOME` | 服务环境里设了 `VORTOONE_WORKER_HOME` |
| CLI 登录与配置 | 你的个人登录；透传个人配置里的模型选择 | 只用 `$VORTOONE_WORKER_HOME/codex`、`/claude` 两个专用目录（0700），不碰服务账号 home 下任何个人配置 |
| 在哪配置 | Desktop「设置 → 高级模型选项」 | 服务的 env 文件 / systemd drop-in |
| 登录 | 平时怎么登就怎么登 | `vc workers login codex`（设备码）/ `vc workers login claude` |
| 查看状态 | `vc workers status`、设置页 | 服务器上 `vc workers status`；本机 Desktop 通过 `/api/delegations/capabilities` 的 `external_workers` 只读查看 |

Desktop 只改本机引擎，不远程改常驻电脑的配置。

隔离 dev 流水线的「实现」和「审查」两个角色可以交给本机已安装、已登录的 Codex CLI 或 Claude Code CLI。拆解、worktree 隔离、自测重试、逐件和集成验证、确认门、开 PR 仍由 VortoOne 负责，外部执行者只负责在给定目录里写代码或给出审查结论。

```dotenv
VORTOONE_EXTERNAL_WORKERS=implement=codex,review=claude
VORTOONE_EXTERNAL_WORKER_TIMEOUT=1800      # 单次运行秒数，超时终止整个进程组
# VORTOONE_CODEX_BIN=/path/to/codex        # 可选，缺省从 PATH 查找
# VORTOONE_CLAUDE_BIN=/path/to/claude
```

- 配置只从主进程环境变量读取，不读仓库文件。只认 `implement`、`review` 两个角色和 `codex`、`claude` 两个执行者，其他值会被忽略并记警告。
- 某个角色配置了外部执行者后，它的 `VORTOONE_MODEL_ROLES` 分工不再生效。调用方显式注入的审查模型（测试、预算客户端）仍然优先。
- 实现角色只在流水线创建的一次性 worktree 里写。Codex 使用 `-s workspace-write`；Claude 使用 `--permission-mode dontAsk` 加工具白名单（读、查找、编辑、`pytest`）。审查角色一律只读：Codex 用 `-s read-only`，Claude 不给编辑工具。
- Claude 的文件工具在白名单里一律带路径（`Read(./**)`、`Edit(./**)` 这种），只限工作目录。不带路径的 `Read` 等于允许读任何路径：2026-11-16 本机实测，放行 `Read` 时它读到了工作目录以外的文件，带上路径后同一个文件被拒。
- **Codex 的读取范围限不住**：同日实测，它的 read-only 和 workspace-write 沙箱都能读到工作目录以外的文件，包括主目录里的。流水线里的 Codex 执行者（实验功能）仍有这个问题：它网络是关的，但读到的内容可能出现在它写的代码或审查结论里。
- 不使用任何 `--dangerously-*`、`danger-full-access`、`bypassPermissions` 参数。两者都不接入外部 MCP。
- **个人配置只透传「用哪个模型、哪家服务」**，hooks、插件、记忆、通知、MCP、权限放宽都不继承：
  - Codex 以 `--ignore-user-config` 运行（登录凭据照常从 `CODEX_HOME` 读），再从 `config.toml` 回填 `model`、`model_reasoning_effort`、`model_provider`、`service_tier`，以及所选 `model_providers.<id>` 的定义。所以在 config.toml 里配的第三方供应商可以用；这个供应商 `env_key` 指向的环境变量，必须在 VortoOne 引擎的环境里也存在（从 Dock 启动的 Desktop 读不到 shell 配置文件里的变量）。
  - Claude 只加载 `local` 级 settings，再从 `~/.claude/settings.json`（或 `CLAUDE_CONFIG_DIR`）回填 `model`（转成 `--model`）、`env`（作为子进程环境变量传入，不进命令行参数）和 `apiKeyHelper`。用 `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` 接第三方模型时，配在 settings.json 的 `env` 里即可，Desktop 启动时也能生效。`env` 里的 `GITHUB_TOKEN` 和 VortoOne 自己的密钥照样会被剥离。
  - 如果环境里设了 `ANTHROPIC_API_KEY`，Claude 会按 API 计费，而不是走订阅额度。
- 不保存会话：Codex 用 `--ephemeral`，Claude 用 `--no-session-persistence`。每次实现或审查都是新会话，不会出现在你自己的 `resume` 列表里。订阅额度与你平时使用这两个 CLI 共享。
- `vc doctor` 的 `workers` 一项会检查配置的执行者：命令有没有找到、有没有登录（`codex login status` / `claude auth status`），以及实际使用的模型和服务。
- 子进程环境沿用 `sandbox/policy.child_env()` 的密钥剥离，并额外去掉 `GITHUB_TOKEN`、`GH_TOKEN`：push 和开 PR 只由 VortoOne 通过确认门完成。
- 无人值守档位（cron/heartbeat）拒绝启动外部执行者。事件流里出现联网动作时，本回合会被标为污点。
- **确认未启动才自动接手**：未找到 CLI 等确认进程尚未启动的不可用情况，才可由已授权的内置 Agent 在同一 worktree 接手，并设置 `VORTOONE_EXTERNAL_WORKER_COOLDOWN_MIN` 冷却（默认 30，`0` = 不冷却）。备用工厂不能再返回外部 CLI 适配器。进度会说明接手原因。
- 已启动的 CLI 遇限流、登录/鉴权失败、非零退出等，不能只凭错误文本认定没有副作用：标为需人工核对，不自动切换，也停止当前开发/对应审查视角的自动重试。隔离工作区保留供核对，不自动覆盖同一工作区 ID。原执行报告和已确认的问题保留，执行者也不进入自动改用内置 Agent 的冷却路径。详细合同见[执行恢复](EXECUTION_RECOVERY.md)。
- 开发任务里的实现执行者可以提问：缺少必要事实时，它会在最后一条回复里输出一行 `VORTO_QUESTION {"question": …, "options": […], "context": …}`，VortoOne 识别后调用同一个 `ask_task_question`，问题进入任务台账、推送给你、任务进入等待。回答之后，和内部子 Agent 一样在干净的 worktree 里带着问答上下文重做当前块，不续用外部 CLI 的会话。只有存在提问通道时（有所属会话的开发任务、未超过提问次数），才会把这条约定告诉执行者；没有通道时输出了这一行，按失败处理，不会当成结论。审查执行者不能提问。

### 登记的开发 agent 也可以用它们

登记普通开发 agent 时，开发岗位可以选 `claude-code`，和 OpenCode 并列。Codex 使用下方的个人接入入口，运行时按项目副本隔离。

- 和 OpenCode 开发成员同一份合同：只在这一轮的一次性项目副本里读写（读写规则都带路径，见上一节），副本里没有 `.env` 这类私密文件；交付分支和测试由 VortoOne 在它结束后做。
- **不执行命令**：Claude Code 不给任何 `Bash`（连 `pytest` 也不给）。流水线里的 Codex 加了 `sandbox_workspace_write.network_access=false`，显式关网。
- 登记在 agent 上的模型名会覆盖个人配置里的模型；名字只收字母数字开头的短名，以 `-` 开头的值不会进命令行。
- **不可用就直说**：没装、没登录、订阅额度用完，这件事以失败结束并写明原因，不改用 API 模型，也不自动重试。
- **默认只回应所有者**（主人 2026-11-16 定，参照 agentes-chat）：Claude Code 可以沿用所有者的个人登录，成员发起的任务默认不执行，除非所有者对这个 agent 打开「也回应别人」（`MemberRegistry.share_plan`，只有所有者能开关）。开关的界面入口还没有。
- 任务小组不提供这两个框架，小组的开发成员仍只能是 OpenCode。

### 使用 Mac 上已登录的个人 Codex

在 Mac 本机运行的工作区中，先用官方 Codex CLI（0.172 或更新版）登录自己的 ChatGPT 账号。在 VortoOne 的「新智能体」选择「使用已登录的 Codex」。纯对话在空目录里执行。已登记的 Git 项目可选为固定项目，Codex 只在一次性副本中工作，改动保存在本地交付分支供所有者检查。测试由所有者检查交付后运行。

- 只有当前工作区所有者可以从它的私聊发起任务。登记绑定家的身份、所有者和当前系统用户。每轮重新核对授权和本机 Codex 状态。
- Codex 直接管理原有登录态。VortoOne 用官方 Codex 识别 ChatGPT 登录。未登录、额度耗尽或隔离检查失败时，原对话会给出原因。
- 固定项目交付要求 Git 环境未配置会执行外部程序的过滤器或合并驱动。全局启用 Git LFS 也会触发这项检查，仍可建立纯聊天的个人 Codex 智能体。
- Codex 进程在工作区服务所在的 Mac 上运行。Ubuntu 后端通过已配对电脑调用 Mac 上的 Codex，需要另接设备执行链路。

### 通用 agent 用 Claude Code（简单版）

不看私人资料、不碰项目、只读的岗位，也可以选 `claude-code`：内置的研究员、审查员，以及同样条件的自定义岗位（`roles.cli_general_allowed`：没有私人来源、没有项目、操作只有读、工具最多是 `web_search`、`web_fetch`、`read_delivery`）。

- CLI 在一个空目录里跑。内置工具用 `--tools` 限定：岗位允许联网时只开 `WebSearch`、`WebFetch`，否则一样不开。没有读写文件、没有命令、不接 MCP。2026-11-16 用真实 CLI 跑过两次：不开工具和只开联网工具时，都读不到工作目录以外的探测文件；联网搜索正常、带来源。
- **接着上次的会话聊**（2026-11-17，参照 agentes-chat ADR 0032，`workflow/staff/cli_sessions.py`）：按「agent + 发起的人」各存一个 Claude Code 会话（`--session-id` 开新的、`--resume` 接着用），所有者和每位成员互不相通。上次用过不到 1 小时、且上一轮读进去不到 15 万 token 才接着用；否则开新会话，把这个人和这个 agent 最近 6 件事（最多 6000 字）作为开头带进去。同一个会话同一时刻只跑一轮，正忙时这一轮一轮一清。Claude Code 那边找不到会话记录时（它回 `No conversation found`），换新会话重做一次。
- 每个会话固定一个空目录（Claude Code 按工作目录存会话），放在工作区外面（`VORTOONE_WORKER_HOME/agent-sessions`，没设时在系统临时目录）：放在工作区里，它会沿上级目录读到 CLAUDE.md 之类的资料。
- **上下文上限 200K**：经 `CLAUDE_CODE_AUTO_COMPACT_WINDOW` 交给 Claude Code 自己压缩，盖过个人配置里的同名设置。
- 结果按读过外部内容处理（和其它 agent 的交付一样标污点）。用的是订阅，用量记为「不完整」，也不受部门额度约束。
- 不交给 CLI 的：例行工作（无人值守时不用所有者的个人订阅）、任务小组的活、带交付材料的任务（CLI 读不到那些材料），都写明原因拒绝。
- 要用记忆、事项、邮箱、日历这类工具的岗位，得等 MCP 桥（设计文档 `HOME_AND_MEMBERS_DESIGN.md` 落地顺序第 9 步）。
- 成员发起的任务同样受「默认只回应所有者」约束。

### 私聊里接着之前的对话（自己的引擎）

每件事在台账里是独立的任务。私聊里直接交给 agent 的事（不是小组的活、不是例行工作、不是返工轮），执行时带上**这个人**和**这个 agent** 最近的几件：一天以内，最多 6 件、8000 字，老的在前（`workflow/staff/conversation_context.py`）。所有者和每位成员互不相通。之后照常交给现有的历史压缩。

外部内容照规矩标：

- 每件事跑完时记下这一轮有没有真读过外部内容（`collaboration.external`，取内核的污点状态）。交付结果本身一律按读过外部内容存档，那是保守的展示规则；这个字段记的是真实情况。
- 读过外部内容的、经 AI 应用发来的、没有这条记录的老任务，整件装进 `<vortocode_untrusted_memory>`。内核看到它就把这一轮当作带外部内容，自动放行一律失效。没读过的，按这个人自己的话和 agent 自己的回复原样带上，不连累这一轮。
- 内容里出现的标记名一律改写，别人写的文字不能提前关上这个标记。

Claude Code 引擎开新会话时用同一段开头（见上一节）；接着会话聊时不重复带。

### 开发 agent 接着上一件的分支改

登记在项目上的开发 agent（OpenCode、Claude Code）在私聊里连着交代几件事时（主人 2026-11-17 定）：

- 开头同样带上之前几件（上一节的规则）。
- 代码上，新的一件开副本时，看这个人上一件交回的分支：**还在、还没合进项目**，就先把它的改动放进副本，在它的基础上接着改；交回的新分支同时包含两件的改动，交付说明里写明接着哪个分支，合最新这一个就够了。
- 上一件的分支**已经合进项目**，或者**被删掉了**（表示不要那次改动），就从项目当前的代码开始，不再往前找。
- 只认我们自己交付的 `vorto/team-*` 分支。同一件事的返工轮照旧接本任务自己的上一轮分支。
