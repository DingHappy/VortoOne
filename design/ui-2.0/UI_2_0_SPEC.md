# VortoOne UI 2.0 — 设计规范与实现交接

> **状态**：方向和入口都已定，尚未开始实现。2026-12-17 首版随原型生成；同日对照 main（v0.3.47，`de4198c0`）修订，又逐节拿 main 的代码核对；第〇节十项都由主人确认，没有待确认项了。
>
> **优先级**：本规格 > 原型 HTML > `tokens-v2.json`。三者冲突时以本规格为准。原型已按本规格改过；原型里第四节列的新功能只作示意，未批准。
>
> **叫法**：本文的 main 指现在已发布的版本（v0.3.47）的界面与代码，UI 2.0 指这次的新设计。

## 文件清单

| 文件 | 是什么 | 不是什么 |
| --- | --- | --- |
| [`vortoone-ui-2.0-prototype.html`](./vortoone-ui-2.0-prototype.html) | 单文件可交互原型：桌面 0.4、iPhone、Design Tokens 色卡、入口去处对照、壳外与刘海岛 5 屏。用来对齐方案和对照截图 | 不是实现代码。它用 Tailwind 工具类、内联样式和 `onclick` 字符串写成，而 `frontend/` 不用 Tailwind；Tailwind 从在线 CDN 加载，断网打开是一张没有样式的裸页 |
| [`tokens-v2.json`](./tokens-v2.json) | 原型用到的颜色、字号、圆角汇总，外加 App 图标预设 | 不是事实来源，不进生成链路，见第一节 |
| `UI_2_0_SPEC.md` | 本文：已定决定、信息架构、新功能清单、待确认项、实施方式 | — |

**原则**：UI 2.0 是在 main 现有界面上调整入口和样式，不是照原型重做。main 已有的能力一律保留，只按第〇节挪位置。

---

## 〇、已定的决定（2026-12-17 主人确认）

1. **工作事项叫「任务」**。沿用 main 的「任务」页与 issue 接口，不用「主题」：main 里「主题」已经指深浅色外观（`shell.theme`）和邮件主题。原型的「转为工作主题」改为「转为任务」，「单主题讨论区」改为「任务讨论区」。
2. **侧栏一级工作区 5 个**：日历与例行工作合成「日程」，守住「侧栏一级入口不超过 5 个」。
3. **等你处理的完整清单只在总览**：总览里的清单是唯一完整清单；其它位置只放数量、就地处理和回到总览的链接（规则见第二节）。
4. **工作区固定，协作区改成三个标签**：5 个工作区固定，不能隐藏或排序；协作区改成「频道 | 智能体 | 成员」三个标签，一次看一类，没选中的标签有新动静时亮小点（主人当天看过上下分段和标签两种后选了标签）；主助理固定在标签上方；去掉工具自定义（`SidebarSetup`）、分段排序（`SidebarOrder`）和「更多」面板，个人空间也显示这 5 个工作区。
5. **任务讨论复用话题**：不动数据，任务讨论区就是话题；话题列表从频道和工作面板进入，不占一级入口；话题目标（Mission）照旧挂在话题上。
6. **三个页面各归其位**：任务管理器从「现在」打开；待审的改进建议进总览清单，全部改进建议从总览的一个组件进入；审批历史放设置 › 你的账号 › 审批。
7. **知识库只合并 Wiki 与 Drive**：一个文件树入口，数据不动；agent 文件和团队记忆不收进来。
8. **频道群聊为主，工作收进侧面板**：频道正中只放消息流；任务看板、项目与运行进度、工作评审、Codex 交付与检查、约定、负责人推荐合进右侧一个「频道工作」面板，功能一个不删。
9. **共享仪表盘从总览的组件进入**：总览放一个「仪表盘」组件，列出共享仪表盘，点开是现有页面；每人自己的总览组件墙照旧。**2026-12-17 补充：仪表盘后端还是空壳，主人定为先收起全部入口**（侧栏工具、搜索、总览组件墙的「查看全部」「+」「整理」、聊天图表的「固定到仪表盘」），页面保留、旧链接照样能开；等后端做实再按本条放回总览组件。
10. **清单统一叫「等你处理」**：Desktop 不变，iPhone 工作台的「等你拍板」跟着改。

---

## 一、视觉与品牌

### Token 的事实来源不变

- Desktop 与 Web：`frontend/packages/ui/src/styles/tokens.css`，原生窗口经 `frontend/apps/desktop-dev/native-theme.css` 与之对齐。
- iPhone：`design/tokens.json`，改完运行 `python scripts/design_tokens.py` 生成 `DesignTokens.swift`。
- **不新增第三份来源**。`tokens-v2.json` 只作对照：它的颜色与 `design/tokens.json` 逐项相同，只是换了名字（如 `surface-subtle` 即 `fill`、`brand` 即 `slime-coral`、`ok` 即 `done-text`），字号与圆角也取自那里（只多了 14px 正文和 8px 导航圆角；侧栏项圆角沿用 `tokens.css` 现有变量，不为此新增 8px）。颜色唯一的新值是 `brand-soft`（浅 `#FEF0EC` / 深 `#311C18`），等真有组件用到时再同时补进上面两份。
- **字体沿用 main 的 Onest + Martian Mono**，不采用原型的 Inter / PingFang SC / JetBrains Mono：`tokens.css` 里大写字母的位置（`--cap-mid`、`--cap-top`）是按 Onest 量的，换字体要重新量，不是改一个变量。
- 字号、圆角、阴影、控件尺寸（32 / 40 / 48）、同心圆角、焦点环、选中按压效果都沿用 `tokens.css` 现有变量。

### 颜色规则

- 强调色只有品牌蓝（`--agent`：浅 `#0063D1` / 深 `#5AA8FF`）；主按钮用墨黑，每屏一个。
- 珊瑚色（`slime-coral`）只用于史莱姆形象和 App 图标，不用于按钮、链接、徽标或状态。
- 晴空渐变只用在 main 已经在用的地方（侧栏顶部的 `WorkspaceSky`、总览问候区、欢迎页、浏览器卡等），不往别的页面铺。
- 状态色只表达状态：等你、在忙、完成、失败、无法确认。任务优先级用文字标签加中性底，不占用状态色；只有「卡住了」「失败」用红。

### 保留的品牌资产（main 已有）

- App 图标与图标切换（`AppIconPicker`；预设见 `tokens-v2.json` 的 `appIconPresets`）。
- 4 只像素史莱姆（`general / developer / research / schedule`）与 `PixelSpinner`；真人像素头像（`AvatarBuilder`）。
- 不退化成冷灰 SaaS 模板，也不在浅色侧栏旁硬贴黑底「作战驾驶舱」。

### 叫法

- 规格、文档、注释里写 **agent**；中文界面沿用 i18n 现有的「智能体」。
- 「史莱姆」只指 agent 的形象家族，不当作 agent 的称呼。
- 两个助理沿用 main 的叫法：侧栏顶部的「**主助理**」（团队统筹进展与待办），和每人一个的「**你的得力助手**」（ADR-032）。不另起「私人助理」这个名字。
- 协作区的三个标签叫「**频道 | 智能体 | 成员**」，用 i18n 现有的词；第三个按人分类，叫「成员」，不叫「私信」，也不叫「团队成员」（标签太窄）。
- 周期性的自动工作沿用 main 的「例行工作」，不改叫「定时巡检」。
- 界面词以 `frontend/packages/i18n` 与 `design/copy.json` 为准；新词先放进去，不在组件里写死。

---

## 二、信息架构

左侧栏从上到下：顶部、5 个工作区、协作区、底部。宽度、收窄成图标条（rail）、手机抽屉的行为都沿用 main。

### 1. 顶部（main 已有，沿用）

- 团队空间：晴空背景 + 工作空间菜单（空间名、「N 位成员 · N 个智能体」、切换空间、邀请）+「前往… ⌘K」+「现在」按钮（`Agora`：几个智能体在工作、几件事等你处理、打开任务管理器）+ 收起侧栏。
- 个人空间：顶部是自己的头像菜单 +「现在」+ 通知铃 + 收起侧栏。
- 顶部单独一组「主助理」。

### 2. 5 个工作区

替换 main 现在的「首页 + 自选工具 + 更多」（决定 4）。

| 工作区 | main 现在有什么 | UI 2.0 要做的 |
| --- | --- | --- |
| **总览** | `HomePage`：等你处理（通知里的待办、失败、话题目标等你决定的事、@我）、正在工作、已完成，下方 `HomeMural` 组件墙；团队空间默认落在这里 | 把审批与改进建议里待处理的并进「等你处理」，成为唯一完整清单；「正在工作」里保留实时画面与接管入口；组件墙加「改进建议」组件（决定 6）；「仪表盘」组件等后端做实再加（决定 9 的补充） |
| **工作面板** | `IssuesPage` / `IssueBoard` / `IssuePage`：项目（带颜色）、阶段「待办 / 进行中 / 审核中 / 已完成 / 已取消」、阶段内自定义列、按阶段 / 负责人 / 优先级分组、标签、负责人、可见范围、验收标准、PR、卡住标记、后台进度；任务可以不绑频道 | 改名「工作面板」并升为一级入口。沿用按项目筛选和现有阶段，不另造「按频道筛选」，也不新增「等你拍板」阶段：审核中且由你验收的任务计入总览清单。页头有「话题」入口，打开话题列表（决定 5） |
| **日程** | 日历 `CalendarPage`：日 / 周 / 月 / 议程，侧栏（`MiniMonth`、智能体和成员、即将到来、4 个来源：真人、智能体、例行工作、任务截止日），日 / 周视图拖拽新建、移动、改时长，重复事件，时区。例行工作 `RoutinesPage`：定时与 webhook 两种、暂停 / 恢复、立即运行、最近一次结果、投递到哪个对话、复制、接管、改进提议审核、按成员查看，`RoutineBand` | 合成一个入口，页头切换「日历 \| 例行工作」，两边功能照旧 |
| **本机 Codex** | `CodexSessionsPage`、`CodexAgentInbox`、`ExternalCodexSessions`；不经 agent 继续本机 Codex 会话已在 main（C6），现在从「更多」进 | 升为一级入口：谁在控、在哪个目录、能不能写，接管前确认权限。从 Codex Desktop 交接（C7）合入 main 后再接上 |
| **知识库** | `WikiPage`：文件夹、标签、置顶、`[[双链]]`、大纲、反链、关系图、回收站、按页可见范围、Obsidian 与项目文档导入、`WikiAsk`；`DrivePage` 是另一个入口 | 合并 Wiki 与 Drive 成一个文件树入口，数据不动；agent 文件和团队记忆不收进来（决定 7） |

**等你处理的规则（决定 3）**

- 总览清单收录：main 首页现有的「等你处理」（通知里的待办、失败、话题目标等你决定的事、@我），加上审批里待处理的部分、待审的改进建议、要你确认的高风险动作。
- 工作面板按阶段分列，不另做汇总条；审核中的任务可以就地验收。
- 频道和对话里的确认卡只出现在发起它的那条消息处。
- 侧栏角标、「现在」按钮、刘海岛：只显示数量和最紧要的一条，点开回到总览。
- 菜单栏浮窗：保留 main 的就地处理（本机文件夹请求的「允许 / 以后再说」、浏览器里「需要你」、暂停智能体）；「N 项等你处理」那一行只给数量和「查看全部」，回到总览。
- 各处数量口径与总览一致，来源不全时标「+」。

### 3. 协作区（改成三个标签，决定 4）

- main 是上下排列、可折叠、可调顺序的三段；UI 2.0 改成主助理下面一排「**频道 | 智能体 | 成员**」标签，一次只列一类，记住上次选的标签；从别处打开某个频道、智能体或成员时自动切到对应标签。没选中的标签有新动静时亮小点：频道有任务等你验收（等待色）、智能体在工作（强调色）、有人申请加入（等待色）。三段里的内容和功能都保留：
  - **频道**：可分组、可归档；末行「新建频道」，分组在行菜单里。
  - **智能体**：可分组、可置顶；第一行是「你的得力助手」，末行是「新建智能体」。点开私聊；智能体详情与记忆页、团队视角页（`TeamPage`：列表、分工、组织图、频道阵型、部门、汇报关系、用量）从这里进。
  - **成员**：真人，点开就是 1 对 1 私信（main 的「私信」段）；末行「邀请成员加入」，有加入申请时标「待审」。
- 个人空间：只有自己一个人，不显示标签，直接列智能体。main 的个人空间把工具默认收进「更多」，UI 2.0 改为同样显示 5 个工作区（决定 4）。
- **频道（决定 8）**：main 的频道除了群聊，还有任务看板（侧面板）、项目进度、运行进度、工作评审、Codex 交付与检查、约定、置顶、负责人推荐；消息可「转为任务」。UI 2.0 频道正中只放消息流，置顶和「转为任务」留在消息上；其余合进右侧一个「频道工作」面板，按标签分「任务 / 进度 / 评审与交付 / 约定」，负责人推荐跟着任务走，话题列表也从这里进。面板沿用 main 频道已有的右侧窗格（`ChannelPage` 里看板、搜索、资料共用的那一格），不新增面板种类；功能一个不删。

### 4. 底部（main 已有，沿用）

- 额度卡（`HarnessQuotaIndicator`：Codex、Claude Code、OpenCode 等 harness 的额度），向上弹层看明细。
- 反馈入口（测试期）。
- 在工作的智能体条（`SidebarHorizon`）。
- 头像菜单（账号、设置、切换空间）+ 通知铃。设置从头像菜单进，不单独放齿轮。
- 个人空间没有底部这一栏，头像和铃在顶部。

### 5. 设置（main 已有，只换样式）

- **Web 设置**沿用 main 的「6 个入口 + 高级」（`settings-sections.ts`、`settings-nav.ts`），共 19 个分区，按权限显示，普通成员只看到自己的部分：
  1. 你的账号：通知、审批（谁替我审批）、AI 应用；深浅色外观也在这里
  2. 常规：GIF 和贴纸、语音（仅私有化部署）
  3. 成员：邀请
  4. 角色
  5. AI 和用量：执行器、套餐和账单
  6. 连接器和 MCP：技能、Vault
  - 高级：设备（云端版提到主入口）、存储、审计日志、关于
  - 个人空间另有一套短清单（「关于你」等）；「得力助手」有自己的设置页。
- **Desktop 偏好设置**保持独立窗口（⌘,），管的是这台电脑：通用、服务器；「这台电脑」组（文件夹、工具、动态、高级，只在智能体用这台电脑时出现）；更新。另有 5 个原生小窗：连接的电脑、设备登记、配置模型、启动中、更新进度。
- 不重新分组，不把偏好设置并进 Web 设置：两边管的东西不同（这台电脑 vs 工作空间），Web 和 iPhone 也打不开偏好设置。原型早先的「设置中心 6 组」作废。

### main 现有入口的去处

| main 入口 | UI 2.0 去处 |
| --- | --- |
| 首页 | 总览 |
| 等你处理（`/waiting`） | 并入总览清单 |
| 审批 | 待处理的并入总览清单；历史记录放设置 › 你的账号 › 审批 |
| 任务 | 工作面板 |
| 话题 | 任务讨论区复用话题；话题列表从频道工作面板和工作面板页头进 |
| Wiki、Drive | 知识库 |
| 日历、例行工作 | 日程 |
| 团队 | 智能体段的团队视角页 |
| 仪表盘 | 暂时收起，没有入口（决定 9 的补充）；后端做实后从总览的「仪表盘」组件进 |
| 改进建议 | 待审的进总览清单；全部从总览的「改进建议」组件进 |
| 任务管理器 | 从「现在」打开 |
| Codex 会话相关页 | 本机 Codex |
| 通知（`/notifications`） | 沿用通知铃 |
| 搜索（`/search`） | 沿用，从「前往…」进 |
| 成员目录（`/members`） | 沿用，从团队视角页和设置 › 成员进 |
| 智能体详情与记忆、新建智能体 | 沿用，从智能体段进 |
| 引导页（`/onboarding`） | 沿用 |
| 「打开后先到哪一页」 | 沿用；默认团队空间进总览，个人空间进最近的对话或得力助手 |
| 侧栏自定义与「更多」面板 | 去掉；协作区改成「频道 \| 智能体 \| 成员」三个标签 |

---

## 三、招牌组件（main 已有，落地时保留并换上统一样式）

1. **实时画面与人机接管**（`BrowserCard`、`DesktopView`、`AgentCursor`）：只读观看 → 等待人工接管（SSO、验证码）→ 你正在操控 → 交回 agent 继续。出现在任务讨论区、对话和总览「正在工作」里。
2. **macOS 原生窗**，统一用 `tokens.css` 变量，内容照 main：
   - 刘海岛（`Notch.tsx`）：某个智能体需要你、在浏览器中、已完成；暂停时显示「恢复」。
   - 菜单栏浮窗（`Popover.tsx`）：当前在做什么、等你处理的数量、本机文件夹请求（允许范围：仅这个智能体 / 所有智能体；允许 / 以后再说）、浏览器、暂停智能体（1 小时 / 到明天 9 点 / 直到我恢复）、离线与更新提示、打开 VortoOne / 偏好设置 / 退出。
   - 首次启动（`FirstRun.tsx`）：登录已有的工作区（粘贴链接或地址，自动查找局域网与 Tailscale 里的服务器）、用邀请链接加入、在这台电脑上新建（名字、邮箱，可选让手机和成员经 Tailscale 连进来）。原型早先画的「个人 / 团队 → 选引擎 → 领养智能体」和浮窗里的额度、快问不是 main 的流程，已按 main 改。
3. **壳外页**：受邀加入（`InvitePage`）、私有化直连登录（`AuthPage`）。
4. **「前往…」与搜索**（`CommandMenu`、`SearchPage`）：任务、知识库、频道消息、成员与 agent、快捷指令。
5. **iPhone**：以 main 现有 iOS 2.0 的三栏「消息 / 工作台 / 团队」为准（原型已对齐），手机发起的回合仍受 `owner_device` 档案约束：可以拍板、验收、查资料，不跑命令、不写文件。工作台的清单标题改叫「等你处理」（决定 10，`ActivityTabView.swift`；`design/copy.json` 的 `waiting` 已经是「等你处理」）。

---

## 四、新功能（不随 UI 迁移一起做，每项单独批准）

原型里下面这些 main 还没有。UI 迁移只按 main 现有能力做，这些各自立项：

1. 任务优先级四档 P0 / P1 / P2 / Idea。main 是 `low / normal / high` 三档（原型已按三档显示），改档要动数据与接口。
2. 日程月视图拖拽改期。main 的日、周视图已能拖拽新建与移动，月视图不能。
3. 额度卡里集中显示 API 月预算与本机模型，额度用完自动切换。main 已有每月预算与预算用完自动暂停、接 Ollama 等兼容端点、没有自己的套餐时改用工作区密钥；新的是在额度卡里集中显示，以及用完自动切换。
4. 频道头像的成员拼贴与自定义封面图。
5. 连接器目录扩到 60+：以 main 现有 `Connectors` 为准，扩充另议。
6. 例行工作卡片上显示无人值守安全档。main 有这个档案（后端），界面上没有显示。

（早先列的「知识库反链与本地关系图」main 已有，已从本节删去。）

---

## 五、待确认

无。原先列的七项已于 2026-12-17 全部定下，见第〇节第 4～10 条。落地时再遇到这里没写到的取舍，先问主人，再补进第〇节。

---

## 六、代码落点

Web 路径相对 `frontend/apps/web/src/`。

| 模块 | main 上的路径 |
| --- | --- |
| Tokens | `frontend/packages/ui/src/styles/tokens.css`、`frontend/apps/desktop-dev/native-theme.css`、`design/tokens.json` |
| 侧栏与外壳 | `components/Sidebar.tsx`、`components/Sky.tsx`、`components/Agora.tsx`、`components/DesktopTitleBar.tsx`、`components/SidebarSetup.tsx`、`components/SidebarOrder.tsx`、`routes/org.$orgId.tsx`、`routes/org.$orgId.index.tsx`、`frontend/packages/client/src/lib/sidebar-items.ts` |
| 总览 | `pages/HomePage.tsx`、`components/widgets/HomeMural.tsx`、`routes/org.$orgId.waiting.tsx`、`pages/NotificationsPage.tsx`、`components/missions/MissionWaiting.tsx`、`pages/ApprovalsPage.tsx` |
| iPhone 清单叫法 | `mobile/ios/VortoCodeMobile/V2/Activity/ActivityTabView.swift`、`design/copy.json` |
| 工作面板 | `pages/IssuesPage.tsx`、`pages/IssueBoard.tsx`、`pages/IssuePage.tsx`、`pages/IssuesToolbar.tsx`、`pages/IssueProjects.tsx`、`pages/NewIssueDialog.tsx` |
| 频道与频道工作面板 | `pages/ChannelPage.tsx`、`components/ChannelTaskBoard.tsx`、`components/Channel*.tsx`、`components/MessageMore.tsx` |
| 日程 | `pages/CalendarPage.tsx`、`components/calendar/*`、`pages/RoutinesPage.tsx` |
| 本机 Codex | `pages/CodexSessionsPage.tsx`、`pages/CodexAgentInbox.tsx`、`pages/ExternalCodexSessions.tsx` |
| 知识库 | `pages/WikiPage.tsx`、`pages/DrivePage.tsx`、`components/wiki/*`、`components/WikiGraph.tsx` |
| 仪表盘 | `pages/DashboardsPage.tsx`、`pages/DashboardPage.tsx`、`components/widgets/PinToDashboard.tsx` |
| 实时画面 | `components/browser/BrowserCard.tsx`、`components/desktop/DesktopView.tsx` |
| 额度卡 | `components/HarnessHubCard.tsx`（`HarnessQuotaIndicator`） |
| 设置 | `pages/SettingsPage.tsx`、`pages/settings-sections.ts`、`frontend/packages/client/src/lib/settings-nav.ts`、`components/Connectors.tsx`、`components/AppIconPicker.tsx`、`components/AvatarBuilder.tsx` |
| 偏好设置与原生小窗 | `frontend/apps/desktop/src/windows/Prefs.tsx`、`frontend/apps/desktop/src/windows/prefs/*`、`frontend/apps/desktop-dev/*.html` |
| 团队视角与成员 | `pages/TeamPage.tsx`、`components/team/*`、`pages/MembersPage.tsx` |
| 原生窗 | `frontend/apps/desktop/src/windows/Notch.tsx`、`Popover.tsx`、`FirstRun.tsx` |
| 搜索 | `components/CommandMenu.tsx`、`pages/SearchPage.tsx` |

---

## 七、实施方式

1. **分支**：从最新 main 开自己的分支（Claude 用 `vorto/*`，Codex 用 `codex/*`），需要时另开 worktree。不在 `codex/codex-external-sessions` 上做：它落后 main 三百多个提交，主仓库目录里还有未提交的 C7 改动。不动别人未提交的工作区。
2. **不搬原型代码**：用 `@vortoone/ui` 现有组件和 `tokens.css` 变量实现，不引入 Tailwind，不写死颜色、字号、圆角。原型只用来对照截图。
3. **一批一个 PR**，装好后截图对照原型；迁移不改接口和数据。建议顺序：
   1. 总览清单补齐：审批与改进建议里待处理的并进 main 首页已有的「等你处理」；侧栏角标、「现在」、刘海岛改成数量加链接，浮窗保留就地处理；组件墙加「仪表盘」「改进建议」两个组件。
      - 落地时查到：审批本来就在「等你处理」里，缺的是改进建议；概览接口给侧栏的两个待批数量一直写死为 0。**仪表盘**在 main 后端只是空壳（列表接口返回空、首页版面写死、不能加组件），所以第 1 批不做「仪表盘」组件；主人定为先收起入口，第 1 批用一个开关 `DASHBOARDS_SHOWN`（`packages/client/src/dashboards/shown.ts`）把所有入口一起收起，后端做实时连同服务端路由一起打开。单独的「等你处理」页还能就地批准、推迟，首页的行只能点开，所以那一页留到第 5 批随侧栏一起并进总览。
   2. 日程：日历与例行工作合成一个入口。
      - 落地时：照「审批 | 改进建议」的做法，两页同一个标题「日程」，标题下是「日历 | 例行工作」标签，各自仍是原来的页面和路由。侧栏只留一行「日程」（沿用日历这一行，在例行工作标签上也亮着）；例行工作不再单独成行，以前把例行工作放在侧栏常显的人，日程继承这个位置，直到他们自己给日程挑位置。搜索里「日历」「例行工作」都能用「日程」搜到。中文日历的「议程」视图原来也叫「日程」，改回「议程」以免和入口重名。管理例行工作的人点按钮看到的「团队的例行工作」保留自己的标题。
   3. 知识库：Wiki 与 Drive 合成一个文件树入口。
   4. 本机 Codex 一级入口（现在就能做；C7 合入后补交接）。
   5. 侧栏：5 个工作区替换「首页 + 自选工具 + 更多」，去掉工具自定义和分段排序；协作区改成「频道 | 智能体 | 成员」三个标签；任务管理器挂到「现在」，审批历史挪到设置 › 你的账号 › 审批，工作面板页头加「话题」入口。
   6. 频道：正中只留消息流，其余收进右侧「频道工作」面板，功能不删。
   7. 设置与偏好设置换上统一样式，不重新分组。
4. **门禁**：每批跑 `./scripts/ci-local.sh`（含 frontend 段）。删掉的页面连同路由与 i18n 键一并清理。
5. **iPhone** 不在本轮迁移；只把工作台的清单标题改叫「等你处理」，可以随第 1 批一起提。
6. **工程约束（每批都遵守，2026-12-17 主人提出）**：迁移顺手不再加新债，已有的债不在迁移里大改。
   - **不往超大文件里堆**：`ChannelPage.tsx`（约 6000 行）、`RoutinesPage.tsx`、`Sidebar.tsx` 这类两千行以上的文件只做接线，新内容放独立的小组件文件。
   - **样式**：不新增内联 `style={{}}`，不写死颜色、字号、圆角，一律用 `tokens.css` 变量；字号不小于 12px，不用 `12.5px` 这类半像素。改到的地方顺手把同一处的写死值换成变量，不为此单独大扫除。
   - **文字**：新文字走 i18n，不在组件里写死中文；先复用已有的键，新增的键至少补 `en`、`zh-Hans`、`pt-BR`（其余语言回落英文），不能只改中文。
   - **死链与残留**：碰到的死链、上游遗留路由和命名记下来；在本批范围内的顺手修，不在范围内的另开任务。
   - **后端结构债**（路由数量、`app_*.py` 循环导入、宽泛的 `except`、散落的环境变量、mypy 覆盖面）不在 UI 迁移里处理，另行排期。
   - 已核实的两条：侧栏额度卡点开跳到不存在的设置分区 `executors`（第 1 批已修，改成「用量」分区的执行器）；`design/tokens.json` 实际只生成 iPhone 的 `DesignTokens.swift`，Desktop 直接用 `tokens.css`，两份要手工对齐（见第一节，`CLAUDE.md` 里「由 tokens.json 生成 Desktop tokens.css」的说法已过时）。其余数字来自外部审查，未逐项核实。

---

## 八、继续改原型时

- 原型是零构建单文件：样式变量在 `<style>` 顶部（作用域 `.vorto-stage`），状态与渲染函数在 `<script>` 里。改完可用 `node --check` 检查抽出的脚本，并核对事件里调用的函数都有定义。
- 先看 main 现在怎么做，再画：本规格第二、三节写了 main 的现状，原型不得画出与之相反、又没列进第〇节或第四节的东西。
- 保持：每屏只有一个墨黑主按钮、珊瑚色不进按钮与状态、正文不小于 12px、可点击的卡片能用键盘聚焦和触发。
- 原型的日程页在窗口宽度不足 1280 时不自动打开右侧议程，不足 1200 时隐藏迷你月历，避免月视图被挤窄。
- 打开原型需要联网（Tailwind CDN）；要离线看，先把 CDN 换成本地文件。
