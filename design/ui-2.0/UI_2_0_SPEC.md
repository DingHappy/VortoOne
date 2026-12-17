# VortoOne UI 2.0 — 设计规范与实现交接

> **状态**：方向已定，尚未开始实现。2026-12-17 首版随原型生成；同日对照 main（v0.3.47，`de4198c0`）修订，第〇节三项由主人确认。
>
> **优先级**：本规格 > 原型 HTML > `tokens-v2.json`。三者冲突时以本规格为准。原型已按本次修订改过一轮（叫法、5 个工作区、「等你拍板」收口、三档优先级、iPhone 三栏）；原型里第四节列的新功能只作示意，未批准。

## 文件清单

| 文件 | 是什么 | 不是什么 |
| --- | --- | --- |
| [`vortoone-ui-2.0-prototype.html`](./vortoone-ui-2.0-prototype.html) | 单文件可交互原型：桌面 0.4、iPhone、Design Tokens 色卡、架构对照、壳外与刘海岛 5 屏。用来对齐方案和对照截图 | 不是实现代码。它用 Tailwind 工具类、内联样式和 `onclick` 字符串写成，而 `frontend/` 不用 Tailwind；Tailwind 从在线 CDN 加载，断网打开是一张没有样式的裸页 |
| [`tokens-v2.json`](./tokens-v2.json) | 原型用到的颜色、字号、圆角汇总，外加 App 图标预设 | 不是事实来源，不进生成链路，见第一节 |
| `UI_2_0_SPEC.md` | 本文：已定决定、信息架构、新功能清单、待确认项、实施方式 | — |

---

## 〇、已定的决定（2026-12-17 主人确认）

1. **工作事项叫「任务」**。沿用 main 的「任务」页与 issue 接口，不用「主题」：main 里「主题」已经指深浅色外观（`shell.theme`）和邮件主题。原型的「转为工作主题」改为「转为任务」，「单主题讨论区」改为「任务讨论区」。
2. **侧栏一级工作区 5 个**：日历与例行工作合成「日程」，守住「侧栏一级入口不超过 5 个」。
3. **「等你拍板」的完整清单只在总览**：总览的「等你拍板」组件是唯一完整清单；其它位置只放数量、就地的单条确认卡和回到总览的链接（规则见第二节）。

---

## 一、视觉与品牌

### Token 的事实来源不变

- Desktop 与 Web：`frontend/packages/ui/src/styles/tokens.css`，原生窗口经 `frontend/apps/desktop-dev/native-theme.css` 与之对齐。
- iPhone：`design/tokens.json`，改完运行 `python scripts/design_tokens.py` 生成 `DesignTokens.swift`。
- **不新增第三份来源**。`tokens-v2.json` 只作对照：它的颜色与 `design/tokens.json` 逐项相同，只是换了名字（如 `surface-subtle` 即 `fill`、`brand` 即 `slime-coral`、`ok` 即 `done-text`），字号与圆角也取自那里（只多了 14px 正文和 8px 导航圆角；侧栏项圆角沿用 `tokens.css` 现有变量，不为此新增 8px）。颜色唯一的新值是 `brand-soft`（浅 `#FEF0EC` / 深 `#311C18`），等真有组件用到时再同时补进上面两份。
- **字体沿用 main 的 Onest + Martian Mono**，不采用原型的 Inter / PingFang SC / JetBrains Mono：`tokens.css` 里大写字母的位置（`--cap-mid`、`--cap-top`）是按 Onest 量的，换字体要重新量，不是改一个变量。
- 字号、圆角、阴影、控件尺寸（32 / 40 / 48）、同心圆角、焦点环、选中按压效果都沿用 `tokens.css` 现有变量。原型色卡页写的字号「12/13/14/15/18/22/28」、圆角「6/8/10/14/16」与 `tokens-v2.json` 自相矛盾，两者都不作数。

### 颜色规则

- 强调色只有品牌蓝（`--agent`：浅 `#0063D1` / 深 `#5AA8FF`）；主按钮用墨黑。
- 珊瑚色（`slime-coral`）只用于史莱姆形象和 App 图标，不用于按钮、链接、徽标或状态。
- 晴空渐变只用在总览的问候顶区，以及 main 已经在用的地方（欢迎页、浏览器卡等），不往别的页面铺。
- 状态色只表达状态：等你、在忙、完成、失败、无法确认。任务重要度用文字标签加中性底，不占用状态色；只有「卡住了」「失败」用红。

### 保留的品牌资产（main 已有）

- App 图标与图标切换（`AppIconPicker`；预设见 `tokens-v2.json` 的 `appIconPresets`）。
- 4 只像素史莱姆（`general / developer / research / schedule`）与 `PixelSpinner`；真人像素头像（`AvatarBuilder`）。
- 不退化成冷灰 SaaS 模板，也不在浅色侧栏旁硬贴黑底「作战驾驶舱」。

### 叫法

- 规格、文档、注释里写 **agent**；中文界面沿用 i18n 现有的「智能体」。
- 「史莱姆」只指 agent 的形象家族，不当作 agent 的称呼。原型里的「请史莱姆修订」「按页给史莱姆只读授权」「史莱姆排班」等，落地时改成 agent 或「智能体」。
- 周期性的自动工作沿用 main 的「例行工作」，不改叫「定时巡检」。
- 界面词以 `frontend/packages/i18n` 与 `design/copy.json` 为准；新词先放进去，不在组件里写死。

---

## 二、信息架构

左侧栏分 4 层，宽度沿用 main 现值。

### 1. 顶部空间切换器

App 图标 + 空间名（团队空间 ↔ 个人空间）+ 下拉菜单（邀请成员与待审徽标）。

### 2. 5 个工作区

| 工作区 | 内容 | main 现状 |
| --- | --- | --- |
| **总览** | 晴空问候 + 快捷派活 + HomeMural 组件墙。两个固定组件：「等你拍板」（唯一完整清单）和「谁正在工作 · 实时画面」；其余组件可调宽、调序、增删 | `HomePage` + `HomeMural` 已有；团队空间默认落在这里 |
| **工作面板** | 任务的「看板 \| 列表」；居中弹窗新建、编辑、删除；任务可以不绑定频道；点开进入任务讨论区 | `IssuesPage` / `IssueBoard` / `IssuePage` 已有；任务的 `channelId` 可为空，跨频道任务已支持 |
| **日程** | 日历「日 \| 周 \| 月 \| 议程」+ `MiniMonth` + 来源筛选（任务截止日、真人日程、agent 例行工作）+「例行工作」视角：启停、立即试跑、无人值守安全档、近 10 次像素状态带与最近回执 | `CalendarPage`、`components/calendar/*`（含 `RoutineBand`）与 `RoutinesPage` 各自已有，本次合成一个入口 |
| **本机 Codex** | 不经 agent 直接接管本机 Codex 会话：一眼看清谁在控、在哪个目录、能不能写；接管前确认权限；下一轮指令直接发 | 现散在 `CodexSessionsPage`、`CodexAgentInbox`、`ExternalCodexSessions`；依赖 C7 合入 main |
| **知识库** | 嵌套文件树统一放 `.md` 笔记与交付附件；Markdown 编辑、`[[双链]]`、按页给 agent 只读授权、导入 Obsidian Vault 与 GitHub `docs/`、`WikiAsk`（请 agent 修订并留版本） | `WikiPage`、`DrivePage` 两个入口；导入（`WikiImport`、`WikiProjectImportDialog`）与 `WikiAsk` 已有 |

**「等你拍板」规则（决定 3）**

- 总览组件收录全部要你处理的事：main 现有「等你处理」页（`/waiting`）的内容、审批里待处理的部分、话题目标里等你的决定与交付（`MissionWaiting`）、要你确认的高风险动作。
- 工作面板按状态分列，「等你拍板」只是其中一列；卡片上可以就地处理这一件，但不另做汇总条。原型工作面板顶部的「安全确认条」去掉：那条确认回到发起它的会话里，以确认卡出现，并计入总览清单。
- 频道里的确认卡只出现在发起它的那条消息处。
- 侧栏角标、菜单栏浮窗、刘海岛只显示数量和最紧要的一条，点开回到总览；数量口径与总览一致，来源不全时标「+」。

### 3. 协作区（分隔线下方）

- **置顶私人助理**：史莱姆头像 + 在线点。
- **三段名录** `频道 | 智能体 | 成员`：新建频道、新建 agent、邀请成员放在各自列表底部，不加旁置的「+」。
  - **频道**：只做群聊，去掉频道内看板（`ChannelTaskBoard`）；消息可「转为任务」（main 已有）；右侧是成员列表行（超过 5 行折叠，不做 2×2 方块）、「添加成员」和关联任务。
  - **智能体**：点开私聊；新建、编辑 agent；团队视角页（列表、分工、组织图、频道阵型、用量，main 的 `components/team/*` 已有）。
  - **成员**：点开 1 对 1 私聊，底部邀请。
- **个人空间**：隐藏频道与成员，只留私人助理和我的 agent；打开时沿用 main 现行规则，落在最近的对话。

### 4. 底部状态区

- **额度卡**：复用 main 的 `HarnessQuotaIndicator`（Codex、Claude Code、OpenCode 等 harness 的额度），向上弹层看明细。
- **个人头像 + 设置中心**，分 6 组：通用与外观、模型与引擎、团队与权限、工具与连接器、设备与目录、安全与审计。把 Web 设置各区和 Desktop Prefs 各页收进同一套分组；只是挪位置，各项的保存位置和失效状态照旧写清楚。

### main 现有入口的去处

| main 入口 | UI 2.0 去处 |
| --- | --- |
| 首页 | 总览 |
| 等你处理（`/waiting`） | 并入总览「等你拍板」组件 |
| 审批 | 待处理的并入总览「等你拍板」；历史记录 ⚠ 待确认（建议放设置 › 安全与审计） |
| 任务 | 工作面板 |
| 话题 | ⚠ 待确认（第五节第 2 项） |
| Wiki、Drive | 知识库 |
| 日历、例行工作 | 日程 |
| 团队 | 智能体名录里的团队视角页 |
| 仪表盘 | 总览组件 |
| 改进建议、任务管理器 | ⚠ 待确认（第五节第 3 项） |
| Codex 会话相关页 | 本机 Codex |
| 通知 | 沿用现有入口，不算工作区 |
| 侧栏自定义与「更多」面板 | ⚠ 待确认（第五节第 1 项） |

---

## 三、招牌组件（main 已有，落地时保留并换上统一样式）

1. **实时画面与人机接管**（`BrowserCard`、`DesktopView`、`AgentCursor`）：只读观看 → 等待人工接管（SSO、验证码）→ 你正在操控 → 交回 agent 继续。出现在任务讨论区、私人助理对话和总览「谁正在工作」组件里。
2. **macOS 原生窗**：刘海岛（`Notch.tsx`）、菜单栏浮窗（`Popover.tsx`）、首次启动引导（`FirstRun.tsx`），统一用 `tokens.css` 变量。浮窗与刘海岛遵守「等你拍板」规则。
3. **壳外页**：受邀加入（`InvitePage`）、私有化直连登录（`AuthPage`）。
4. **⌘K 全局搜索**（`CommandMenu`）：任务、知识库笔记与附件、频道消息、成员与 agent、快捷指令。
5. **iPhone**：以 main 现有 iOS 2.0 的三栏「消息 / 工作台 / 团队」为准（原型已对齐），手机发起的回合仍受 `owner_device` 档案约束：可以拍板、验收、查资料，不跑命令、不写文件。

---

## 四、新功能（不随 UI 迁移一起做，每项单独批准）

原型里下面这些 main 还没有，有的要动后端或数据。UI 迁移只按 main 现有能力做，这些各自立项：

1. 任务重要度四档 P0 / P1 / P2 / Idea。main 是 `low / normal / high` 三档，改档要动数据与接口；迁移期间按现有三档显示。
2. 日程月视图拖拽改期。
3. 知识库的反链与本地关系图。
4. 额度卡里的按量付费 API 月预算、本机 Ollama、额度耗尽自动切换。
5. 频道头像的成员拼贴与自定义封面图。
6. 连接器目录扩到 60+：以 main 现有 `Connectors` 为准，扩充另议。

---

## 五、仍需主人确认（做到相关批次前先问）

1. **取消侧栏自定义**：main 允许每人调整工具顺序、把工具收进「更多」（`SidebarSetup`、`SidebarOrder`、`sidebar-items.ts`；个人空间的默认布局也靠它）。固定 5 个工作区，意味着去掉这套，或只保留协作区的排序。
2. **话题与话题目标**：main 的话题是从频道、私信里分出来的讨论，话题目标（Mission，ADR-021/022）挂在话题上。原稿要求频道只留单流群聊、任务有专属讨论区，但没说话题和话题目标去哪。建议第一期不动数据：任务讨论区复用话题，话题列表从频道和工作面板进入，不占一级入口；话题目标是否并入任务另议。
3. **改进建议、任务管理器、审批历史**放哪。
4. **知识库的范围**：原稿想把 agent 文件、团队记忆也收进文件树，这会改变数据归属。建议第一期只合并 Wiki 与 Drive。

---

## 六、代码落点

Web 路径相对 `frontend/apps/web/src/`。

| 模块 | main 上的路径 |
| --- | --- |
| Tokens | `frontend/packages/ui/src/styles/tokens.css`、`frontend/apps/desktop-dev/native-theme.css`、`design/tokens.json` |
| 侧栏与外壳 | `components/Sidebar.tsx`、`components/SidebarSetup.tsx`、`components/SidebarOrder.tsx`、`routes/org.$orgId.tsx`、`routes/org.$orgId.index.tsx`、`frontend/packages/client/src/lib/sidebar-items.ts` |
| 总览 | `pages/HomePage.tsx`、`components/widgets/HomeMural.tsx`、`routes/org.$orgId.waiting.tsx`、`components/missions/MissionWaiting.tsx`、`pages/ApprovalsPage.tsx` |
| 工作面板 | `pages/IssuesPage.tsx`、`pages/IssueBoard.tsx`、`pages/IssuePage.tsx`、`pages/NewIssueDialog.tsx` |
| 频道 | `pages/ChannelPage.tsx`、`components/ChannelTaskBoard.tsx`、`components/MessageMore.tsx` |
| 日程 | `pages/CalendarPage.tsx`、`components/calendar/*`、`pages/RoutinesPage.tsx` |
| 本机 Codex | `pages/CodexSessionsPage.tsx`、`pages/CodexAgentInbox.tsx`、`pages/ExternalCodexSessions.tsx` |
| 知识库 | `pages/WikiPage.tsx`、`pages/DrivePage.tsx`、`components/wiki/*` |
| 实时画面 | `components/browser/BrowserCard.tsx`、`components/desktop/DesktopView.tsx` |
| 额度卡 | `components/HarnessHubCard.tsx`（`HarnessQuotaIndicator`） |
| 设置 | `pages/SettingsPage.tsx`、`components/Connectors.tsx`、`components/AppIconPicker.tsx`、`components/AvatarBuilder.tsx`、`frontend/apps/desktop/src/windows/Prefs.tsx`、`frontend/apps/desktop/src/windows/prefs/*` |
| 团队视角 | `pages/TeamPage.tsx`、`components/team/*` |
| 原生窗 | `frontend/apps/desktop/src/windows/Notch.tsx`、`Popover.tsx`、`FirstRun.tsx` |
| 搜索 | `components/CommandMenu.tsx` |

---

## 七、实施方式

1. **分支**：从最新 main 开自己的分支（Claude 用 `vorto/*`，Codex 用 `codex/*`），需要时另开 worktree。不在 `codex/codex-external-sessions` 上做：它落后 main 三百多个提交，还有未提交的 C7 改动。不动别人未提交的工作区。
2. **不搬原型代码**：用 `@vortoone/ui` 现有组件和 `tokens.css` 变量实现，不引入 Tailwind，不写死颜色、字号、圆角。原型只用来对照截图。
3. **一批一个 PR**，装好后截图对照原型；迁移不改接口和数据。建议顺序（标 ⚠ 的批次先等第五节对应项确认）：
   1. 总览「等你拍板」成为唯一完整清单：`/waiting`、审批待处理、话题目标待办并进来；其它位置改成数量加链接。
   2. 日程：日历与例行工作合成一个入口。
   3. 知识库：Wiki 与 Drive 合成一个文件树入口。
   4. 本机 Codex 一级入口（C7 合入 main 之后）。
   5. 频道只留群聊，工作面板接住任务。⚠ 依赖第五节第 2 项。
   6. 侧栏收口为 5 个工作区加三段名录。⚠ 依赖第五节第 1、3 项。
   7. 设置中心 6 组，合并 Web 设置与 Desktop Prefs。
4. **门禁**：每批跑 `./scripts/ci-local.sh`（含 frontend 段）。删掉的页面连同路由与 i18n 键一并清理。
5. **iPhone** 不在本轮，按第三节第 5 条另议。

---

## 八、继续改原型时

- 原型是零构建单文件：样式变量在 `<style>` 顶部（作用域 `.vorto-stage`），状态与渲染函数在 `<script>` 里。改完可用 `node -e` 解析脚本，检查语法和漏绑定的事件函数。
- 原型已按第〇节、第一节「叫法」与第二节改过一轮；再改时保持：每屏只有一个墨黑主按钮、珊瑚色不进按钮与状态、正文不小于 12px、可点击的卡片能用键盘聚焦和触发。
- 原型的日程页在窗口宽度不足 1280 时不自动打开右侧议程，不足 1200 时隐藏迷你月历，避免月视图被挤窄。
- 打开原型需要联网（Tailwind CDN）；要离线看，先把 CDN 换成本地文件。
