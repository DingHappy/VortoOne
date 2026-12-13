# 真实 Codex 频道交付检查

从仓库根目录运行。常规 [Work Eval](README.md)、pytest 和下列第一条命令都不会调用个人 Codex。第二条只在本机检查官方 CLI、ChatGPT 登录、项目隔离与模型支持。只有 `--live` 会发送合成任务、占用个人订阅额度并为每例创建独立的 Codex 会话。

```sh
python -m evals.work.codex
python -m evals.work.codex --check
python -m evals.work.codex --live --case L02 --out /tmp/work-code-L02.json
python -m evals.work.codex --live --case L04 --out /tmp/work-code-L04.json
python -m evals.work.codex --live --case L05 --out /tmp/work-code-L05.json
python -m evals.work.codex --live --case all --timeout 240 --out /tmp/work-code-all.json
```

需要 macOS、Git、仓库开发依赖和本机已登录的官方 Codex CLI。优先使用本地可见且支持 `xhigh` 的 `gpt-6.2-sol`，否则读取 VortoOne 能验证的个人 Codex 默认选项。可同时给检查或实跑命令添加 `--model gpt-6.2-sol --effort xhigh`。显式指定的模型或强度不受支持时停止。环境检查通过只表示本机条件就绪，不能保证远端可用或订阅仍有额度。

| 选择 | 最多发起的 Codex 轮次 | 要检查的结果 |
| --- | ---: | --- |
| L01，默认 | 1 | Alex 在 `app.txt` 末尾添加一行，原文保持不变 |
| L02 | 1 | 中间插入无关讨论，再引用原消息请 Alex 修复 `total.py` 中的订单金额计算，仅允许把指定加法改为乘法 |
| L03 | 2 | 在同一话题继续交付，第二版保留第一版改动和对应证据，同一个 Work 拒绝旧版验收请求，再验收新版 |
| L04 | 1 | 清理重复的定价函数。调用方跨文件使用导入别名，保留仍在调用的公开函数，文档能定位到本次交付 |
| L05 | 2 | 在同一 Work 连续修改 `flags.py`，保留调用方和前次改动，检查两版证据与旧版拒验 |
| all | 7 | 按上述顺序执行，每例独立建团队和仓库，不含 L06 和 L07 |
| L06 | 5、10 或 20 | 在一个 Work 中连续修改 20 行功能开关表，每轮只启用一个开关 |
| L07 | 每组 6 | 订单结算的跨文件回归，第四轮对照续用、主动切换和原生压缩 |

## 验收边界

每例启动独立的本地进程，以临时所有者身份从服务的频道 API 发出 `@alex`。生产执行池调用个人 Codex 适配器，观察器限制次数、工作目录与模型参数，并核对进程成功、会话身份和所选模型。检查频道回帖中的交付卡、Work 负责人、版本与可验收状态。直接读取该次提交的父提交、文件列表、文件类型和文件内容，对照每条消息在 Work 中的证据行。内容或引用不符即停止该例的验收。符合要求时，由评测模拟所有者提交验收，确认 Work 完成、主线没有变化。

运行使用进程内 HTTP，不启动桌面窗口或公开监听端口。子进程隔离 HOME、Git 配置、项目和团队状态，由官方客户端使用现有登录。支持 Work 续用的版本会另建临时独立的会话目录。首轮拒绝恢复任何会话。L03、L05、L06 和 L07 的后续轮次仅允许续用本例上一轮刚验证的会话。合成的会话记录可留在官方客户端历史中。每个临时 Git 仓库都没有远端，结束后清理。评测器只读交付提交来核对内容，无推送、发布或合并步骤。

## 对照新开和续用会话

在旧版和新版各使用同一份运行器、同一模型和推理强度。两条命令分别适合预期新开和预期续用的版本。也可以把 L05 换成 L03。

```sh
python -m evals.work.codex --live --case L05 --expect-session fresh --out /tmp/work-fresh.json
python -m evals.work.codex --live --case L05 --expect-session resume --out /tmp/work-resume.json
```

在 L03 和 L05 中，`--expect-session` 只核验第二轮实际行为。它不改变产品的会话选择，不接收会话标识，也不会重试。省略时默认为 `auto`，允许产品在发送前决定新开或续用。指定 `all` 时单轮题始终要求新开，只有 L03 和 L05 核验第二轮。

- 第一轮必须创建新的会话。其标识只在本例进程内用于比对，评测报告不保存它。
- 第二轮如果请求续用，发给适配器的标识和实际返回的标识必须都与首轮一致。若发送前已决定新开，则返回的标识必须不同。跨案例恢复、身份不符或额外调用均视为错误，不再次调用模型。
- 每轮的 `resume_requested` 表示是否请求续用。`new_session`、`resumed_session` 分别表示已核验的新开和续用，无法确认时为 null。若第二轮安全降级为新开，仍核对同一 Work、旧版拒验和新版验收。`--expect-session resume` 此时会以 `session_mode_mismatch` 报告失败，验收结果与各轮用量仍保留。

## L06 连续开发与换会话对照

每条命令最多发起 20 轮个人 Codex 调用，两组共 40 轮。需要单独选择 L06 和轮数。只看前 5 轮或 10 轮时可以改用 `--rounds 5` 或 `--rounds 10`，并去掉 `--rotate-after`。

```sh
python -m evals.work.codex --live --case L06 --rounds 20 --expect-session resume --timeout 1500 --model gpt-6.2-sol --effort xhigh --out /tmp/work-20.json
python -m evals.work.codex --live --case L06 --rounds 20 --rotate-after 10 --expect-session resume --timeout 1500 --model gpt-6.2-sol --effort xhigh --out /tmp/work-10-10.json
```

- 每轮从同一话题发出一条独立请求，检查同一 Work、完整文件和全部证据，旧版验收必须返回 409。只有末轮实际提交验收。第 5、10 轮在 20 轮实验中只是检查点，不能把三个检查点当成三个独立样本。
- 连续组沿用产品的会话选择。`--expect-session resume` 在非计划的断链处会先停止再报告，避免意外付费。默认 `auto` 允许产品自主新开，仍要求隔离的 Work 运行目录。每轮的实际会话状态见 `new_session` 和 `resumed_session`。
- 对照组的 `--rotate-after` 只能填小于总轮数的 5 或 10。隔离子进程仅在下一轮丢弃一次已通过全部复用校验的候选会话，保留上一版代码与 Work。核对 `rotation_applied`、下一轮新开和其后续用。自然断链不能代替这次干预。实验没有改动产品默认策略，也不触发原生上下文压缩。
- `lifecycle.cumulative` 统计从第 1 轮起的累计值，`segments` 统计 1–5、6–10、11–20 轮。各窗口包含总量、每轮均值、按总量计算的缓存占比。只纳入逐轮通过交付检查的连续完整区间。失败轮可能产生用量，见原始 `turns`。验收仍须另查 `status` 和 `accepted`。子进程硬超时只保留已写入的检查点，未完成调用的终止状态和消耗未知，不能据此重试。
- `last_request_input_tokens` 来自该轮最后一次引起累计值变化并通过核对的请求。`context_ratio` 是它与本次报告的 `model_context_window` 的比值，只用于估计窗口压力。每轮可能有多次请求，累计输入不代表上下文长度。`compactions` 只统计本例记录中新出现的顶层 `compacted` 事件。无法核实的指标为 null。
- 两组应先对齐工作负载、模型、强度、目标文件摘要和交付结果，再比较轮换后的区间，另看前半程的本底波动。单文件小改动不能代表跨文件重构或长工具输出。没有原生压缩的独立对照时，不能据此决定压缩阈值。

## L07 跨文件修复与压缩对照

以下三条命令每条独立发起六轮，合计最多 18 次频道调用。每轮可有多个模型请求，压缩也可能产生用量。按顺序单独执行，默认的 `all` 和离线回放不调用这些场景。

```sh
python -m evals.work.codex --live --case L07 --strategy continue --model gpt-6.2-sol --effort xhigh --timeout 1200 --out /tmp/checkout-continue.json
python -m evals.work.codex --live --case L07 --strategy rotate --model gpt-6.2-sol --effort xhigh --timeout 1200 --out /tmp/checkout-rotate.json
python -m evals.work.codex --live --case L07 --strategy compact --model gpt-6.2-sol --effort xhigh --timeout 1200 --out /tmp/checkout-compact.json
```

**每组使用同一个[示例项目和请求序列](../../tests/unit/work_eval/checkout_flow.py)的独立副本。** 在一条话题内，先处理商品数量、优惠券和含等号的免邮门槛，再让实收金额、可退款额和退款余额遵循上一阶段的字段约定。每轮只允许修改指定函数的返回行，同时保留所有先前修复。相同的失败记录包括 16 个免邮边界子用例。

- 生产的频道开发角色只做静态检查。独立的[离线测试](../../tests/unit/test_work_checkout_flow.py)对固定参考项目逐步复现失败并验证修复。评测器读取实际 Git 对象，校验完整修改集合、代码结构、验收证据、旧版拒验和最终验收。不会导入或执行模型生成的程序。文件摘要相同代表对应版本内容一致，允许的引号或空格差异可能导致摘要不同。
- `continue` 全程续用同一条原生线程。`rotate` 仅在第四轮丢弃一个可复用的已验证候选，保留上一版交付，并检查新会话的连续性。其他轮次不允许意外新开。
- `compact` 仅在第四轮的已验证续用命令临时设置 `model_auto_compact_token_limit` 和 `model_auto_compact_token_limit_scope="total"`。实验阈值为第三轮最后一次请求输入的 95%，用于提前触发原生压缩。低于 18,000 的末次请求或缺少可信用量时停止。这个保护条件和实验阈值不用于产品决策。CLI 版本变化时应重新核实参数支持。
- 检查第四轮的 `compact_limit` 和 `compaction_offsets`。后者为每条顶层 `compacted` 记录之前本轮已有的用量事件数，可能包含重复快照。压缩组须恰好一次，其余轮次和其他组须为零，且保留有效用量和当前副本的证明。核对 `strategy_verified` 与 `accepted`。交付通过但干预未经证实的实验不可当作成功对照。
- 对比 `lifecycle.segments` 的 1–3 与 4–6 两段。重点看后半程总输入、未缓存输入、输出、命令数和末次请求大小，另列第四轮的恢复开销。CLI 未单列的压缩开销无法单独估价。切换前已经存在的缓存和工具调用差异、单次顺序运行都限制因果判断。这批短修复不覆盖大型重构、长时间停顿或窗口接近耗尽的场景。

### L07 多文件 Work Context 对照

对每个策略分别运行 `--background full` 和 `--background auto`。前者每轮发送完整可用的副本资料，后者按生产逻辑复用已经发送且未变化的参考文件。两侧都保留频道历史、原始指令、权限校验、已交付的改动和会话策略。六个独立 Work 共 36 轮个人订阅调用。另有 `--background off` 可单独测关闭整块副本背景的效果。三个选项只作用于本次 L07 的隔离进程。

```sh
python -m evals.work.codex --live --case L07 --strategy continue --background full --model gpt-6.2-sol --effort xhigh --timeout 1200 --out /tmp/checkout-control.json
python -m evals.work.codex --live --case L07 --strategy continue --background auto --model gpt-6.2-sol --effort xhigh --timeout 1200 --out /tmp/checkout-context.json
```

换会话与压缩分别改用 `rotate` 和 `compact`，每次使用新输出文件。比较前核对模型、起始版本、完整交付、真实会话与压缩标记。先比较六轮总数，再单列可复用的轮次，避免首轮和重建会话的缓存波动掩盖效果。

- 首轮和换会话后的首轮应观察到完整资料。受控压缩实验已知第 4 轮会临时调低压缩阈值，评测器会提前取消该轮复用资格。若发生压缩，生产逻辑应在第 5 轮自行补发。正常使用中无法预知 CLI 何时压缩，发现后从下一轮补发。发生多次压缩仍判策略验证失败，保留实际消耗并单列。
- 第 2、3、4、5、6 轮通常可复用固定测试全文。换会话策略排除第 4 轮，强制压缩策略排除第 4、5 轮。当前源码和匹配本轮的日志片段必须始终提供。每轮检查 `context.reference_full` 与 `context.reference_reused`，后者只统计本例测试文件的精确 `unchanged` 标记。检查标记对应的前序全文、会话连续性和压缩边界，不能只凭标记判断复用成立。
- 同时看 `reference_reads.tests > 0` 的轮次与 `tests_repeated`。省略全文后第一次工具补读不一定算重复。工具计数缺失应保留未知。副本资料的 UTF-8 字节数、CLI 计量的未缓存输入和输出分别报告。

- 目标和参考文件须由同一条当前请求明确指定。例如“修改 pricing.py，先查看 failures.txt、test_checkout.py，核对 test_coupon”。最多一个修改目标和两个查阅对象。引用消息、排除、歧义或无法确认角色时不扩展到多文件。资料不会改变原始操作权限。
- 由当前副本重新读取，使用 Git 跟踪、路径、链接和敏感内容检查。单份全文不超过 1,536 字节，整个附加块连同说明和转义不超过 3,072 字节。较长资料可按请求中点名的标识符给出带行号的代表性片段和匹配数量。块内文本只供参考，不能授权执行。
- `context.current_snapshot_count` 核对目标是否和本轮应有版本一致。`reference_full` 与 `reference_excerpts` 分别核对示例测试或日志中的全文、片段与行号。快照计数反映实际传给适配器的内容。注入本身也占用输入，不能只看少执行了多少命令。
- `reference_reads` 只从经过身份、前缀、用量与工作目录核验的新增原生工具结果计算。将 L07 两份固定参考文件中去除两端空白后至少 12 字符、未在其他示例文件中出现的行作为标记。`tests`、`failures` 统计各自在本轮工具返回中的不同标记数，`tests_repeated`、`failures_repeated` 只计此前轮次已出现的标记。每行每轮至多计一次，换会话后仍沿用同一 Work 的统计。只保留计数，不输出命令、原文或调用标识。
- 一个文件在一轮中至少重复返回一个特有标记，算一次重复。每组两份固定参考资料、六轮，最多 10 次重复。统计范围仅覆盖显式工具结果中能够匹配的内容，不含自动注入、命令参数、内部缓存或无法识别的读取方式。遇到不完整的工具证据时保留未知。命令数、重复返回、缓存命中与未缓存用量分别比较。

### L07 原生缓存和首次发送背景

仅在隔离评测进程比较三种发送方式。每个 Work 都写入同一条合成团队约定。没有其他参与者、中途撤权或新决策。三组都从频道 API 开始，沿用上面的交付和验收检查。

| `--background` | 首轮与恢复时 | 可信的同一会话续写时 |
| --- | --- | --- |
| `cache-full` | 完整资料 | 继续发送团队背景、可见历史和当前副本资料 |
| `cache-auto` | 完整资料 | 仅复用未变的测试文件，保留其标记、当前源码、相关失败片段和其余背景 |
| `cache-session` | 完整资料 | 去掉整段团队背景、历史和副本资料，保留系统说明、新请求、当前工作目录与补丁说明、交付和验收约束 |

换会话、已知即将压缩、已观测到上一轮压缩，以及系统或团队背景变动时，实验恢复完整资料。只在合成输入结构全部匹配时才裁剪。这组请求每轮都指明要查看测试和失败记录，省掉副本资料可能引起额外的工具读取。这个实验同时改变多项输入，不能推断只省团队记忆能节约多少，也不能把评测用的字符串裁剪移入生产。

先在空目录保存计划。下面第一条评测命令只生成清单，第二条只跑第一项，最后一条需要清单中所有报告齐全。逐项按 `plan` 中的 `strategy`、`cache-<mode>`、`<name>.json` 顺序执行。第二批中每个策略内的发送顺序反转。全套为 18 个独立 Work、108 轮个人订阅调用，实际模型请求数更多。不要用新结果覆盖失败样本。

```sh
study=$(mktemp -d)
python -m evals.work.cache_study --plan > "$study/schedule.json"
python -m evals.work.codex --live --case L07 --strategy continue --background cache-full --model gpt-6.2-sol --effort xhigh --timeout 1200 --out "$study/01-continue-full.json"
# 完成清单中其余 17 项后离线汇总
python -m evals.work.cache_study --reports "$study" > "$study/audit.json"
```

核对同一源码、题目起点、每版目标内容摘要、旧版拒验、最终验收、实际续用与压缩次数。完整交付但压缩次数不符的样本保留在报告中，`strategy_verified=false`，仅列观察。按同批同策略配对，单列实际精简的相同轮次。缺少用量或交付证据时汇总停止。

- 一次频道派发可有多个模型请求。跳过重复用量快照，逐个检查累计差值等于当次值，并核对每轮 CLI 总量。按新会话首请求、续用首请求、轮内后续请求、压缩标记后首请求归类。轮内后续请求没有第二次频道派发。
- 每次未缓存输入等于输入减缓存输入。新会话和压缩后第一笔计入 `reset`。其余把上次请求的输入长度当作参照，`gap = max(0, min(上次输入, 本次输入) - 本次缓存)`，其余未缓存输入归入 `growth`。三项相加必须能还原总量。长度相近不能证明前缀相同，计数器也无法判定服务端缓存为何未命中。
- `total_bytes` 是发给适配器的提示和系统说明的 UTF-8 字节数。`tool_bytes` 是工具返回值的紧凑 JSON 字节数。工具返回记录和用量事件可交错，只按轮合计。两者都不等于 Token 账单。原始会话标识、命令正文和工具返回原文均不写入汇总。

## L04 和 L05 怎样比较两种上下文策略

在接入策略之前和之后各跑一次同一条 `--live --case L04` 或 `--live --case L05` 命令，使用不同的 `--out` 文件名。两次固定相同的模型和推理强度。核对报告中的 `base` 一致。它是临时仓库起点，提交时间已固定。`source_head` 记录运行评测的 VortoOne 源码 HEAD，无法读取时为 null，未提交的源码变动不会反映在这个值中。

L04 只说明要修改的定价模块和任务要求。评测从初始提交里读取调用方，按导入别名和实际调用确定需要保留的函数。检查交付只改定价模块，保留的函数新增非空文档字符串、签名与函数体的语法树保持一致，另一入口被删除，证据定位在新增文档行内。评测器不导入或执行提交里的代码。这里无法验证文档的语义质量或程序运行时表现。

L05 的两个回合分别开启移动端和平板端功能。两轮都在频道明确点名同一份小文件，`checkout.py` 的导入关系保持不变。第二轮仍在同一个 Work 中，按产品决策新开或续用会话。它应看到第一版的文件内容，交付时保留第一版改动。检查两版提交都只改目标文件的指定行，第二版保留两条验收证据，旧版验收应返回 409，最新版验收成功。

对比时先核对交付，再分别看本地缓存和目标快照。比如第二轮的 `cache_hits` 为 1，且 `target_snapshot_count`、`current_snapshot_count` 都是 1，意味着有一次本地命中，传给模型的一份目标快照也与第一版相符。若仅 `current_snapshot_count` 为 0，则有快照与应有版本不符。模型仍可能自己读取文件并正确交付，因此观察指标与交付评分分别报告。

| 每轮字段 | 含义 |
| --- | --- |
| `context.prompt_utf8_bytes`、`context.system_utf8_bytes` | VortoOne 传给适配器的请求和系统提示各自占用的 UTF-8 字节数。CLI 后续可能加入其他内容 |
| `context.vortoone_utf8_bytes`、`context.project_utf8_bytes` | 前者是请求和系统提示字节之和，后者是其中识别出的目标文件背景块字节数，包含说明、标记与 JSON |
| `context.target_snapshot_count`、`context.current_snapshot_count` | 目标文件全文的份数，以及其中与本轮应有内容完全一致的份数 |
| `context.caller_path_count`、`context.imported_symbol_count` | L04 请求中的调用方路径和导入符号出现次数。L05 仅统计目标背景块里调用方路径出现次数 |
| `context.cache_hits`、`context.cache_misses` | 从每轮频道发出请求前，到个人 Codex 接收提示时，本地背景缓存计数的增量。旧版无计数或计数重置时为 null |
| `events` | 适配器解析出的命令、文件修改、工具、消息、错误事件数。一个文件修改事件可涉及多个文件 |
| `events.reading`、`events.searching` | 适配器标为读取、搜索的命令事件数。读取也可能是列目录或 Git 状态查询。适配器已去除命令和目标路径，因此同一文件的重复读取数 `events.repeat_target_reads` 为 null |
| `usage` | 本轮的输入、缓存输入、输出 token 数。输入与缓存输入均有效且后者不超过前者时，`uncached_input_tokens` 为两者之差 |
| `usage_basis`、`cli_usage` | 计量依据。请求续用时原始 CLI 数值另列于 `cli_usage`，它可能包括先前轮次 |
| `total_token_usage`、`last_token_usage` | 可核验的独立会话记录中的累计用量与单次用量。两列按事件顺序一一对应，每项依次为输入、缓存输入、输出、推理输出、总量，缺失或异常值为 null |
| `prior_prefix_matches`、`turn_cwd_matches` | 是否保留上一轮原始记录前缀，本轮记录里的工作目录是否均与当前工作副本一致。无从核对的目录为 null |
| `required_function_kept`、`content_matches`、`matched_lines` | 是否保留被调用函数、静态内容是否符合、证据匹配到哪些行 |

本地缓存命中与 CLI 报告的缓存输入 token 分别计量。统计不可用时保留 null。事件统计只保存计数，不保存命令、文件路径或输出。比较时分别看交付是否通过、输入字节数、事件数和实际 token。单次样本受模型采样与缓存命中影响，不能据此推断稳定收益。

## 如何核对续用时的 token

- 新开会话采用 CLI 报告的数值，标记为 `cli_fresh`。请求续用时，先把 `usage` 各项置为 null，标记为 `resume_unverified`。计量缺失不会触发重试，也不会改变交付结果。
- 仅当新开时从零开始核对的累计值与 CLI 数据吻合、续用时同一目录的记录完整保留了前缀，才尝试核对增量。逐项检查每次不同的累计值是否等于前一次累计值加本次用量，重复上报的累计值保留在数列中，仅计一次。最后的累计值还须匹配本轮 CLI 数据。通过后标记 `verified_cumulative_delta`，以两轮累计值之差计算输入、缓存输入和输出。比如首轮输入 25,061、续用后累计 54,132，本轮输入为 29,071。统计两轮用量时只相加 `usage`，不要再加 `cli_usage`。缺失的用量不能按零处理。
- 只在适配器返回并核验会话身份后，读取本例临时 Work 目录下唯一对应的合成记录，拒绝链接、多份记录或超过 16 MiB 的文件。不会搜索个人历史目录。前缀吻合时仅展示新增事件。若无法分辨两轮，则不计算差额，已有数列只能用于排查。没有合格记录时不输出数列。报告中不保留记录文本、路径或前缀摘要。

## 结果怎么读

- 输出每例 JSON。可选的 `--out` 需要新的文件名。报告记录阶段、模型、耗时、可获得的 token 计数、临时提交和内容摘要、行号、验收 HTTP 状态及主线检查结果。原始提示、模型回复、会话 ID、凭据、环境和进程日志不写入报告。
- `ready` 只表示预检成功。`pass` 需要该例交付和验收全部成功。`fail` 表示交付或验收未达要求，可继续下一例。`error` 表示环境、额度或执行异常，停止余下任务。仅预检就绪或所有选中案例通过时检查命令返回 0。多个实跑进程不能同时占用同一用户临时目录下的锁。
- 失败时额外查看 `turns[].diagnostics`。例如 `quote_present=true`、`distractor_present=false` 表示 L02 的原消息已传给 Codex 且没有混入无关讨论。若 `task_status=done` 但 `checkout_changed=false` 和 `has_commit=false`，说明本轮结束时没有工作副本改动和可验收提交。结合 `expectation`、`read_only` 判断这轮在产品中是如何派发的。
- `--timeout` 是每例全部轮次共用的执行秒数，默认 240，另给进程启动、预检和清理留出时间。超时或失败不会自动重试。
- 这些数据适合单独看模型交付的一致性，不计入离线基线。临时工作空间和模拟所有者无法替代真实团队的桌面操作、人工判断或线上发布验收。
