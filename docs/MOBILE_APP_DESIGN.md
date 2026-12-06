# iPhone 端设计（VortoOne 2.0 / ADR-036）

日期：2026-12-06。依据 [ADR-036](MOBILE_PLATFORM_V2_ADR.md)（替代 ADR-034 B 与 ADR-033 M2 的旧单聊/只读限制）。

## 一句话

VortoOne iOS 2.0 不再是单聊遥控器，而是基于 **统一登录薄平台 + Mobile Gateway v2（白名单代理 `/api/app/*` 与 `/api/ws`）** 的**全员即时协作与 AI 助理移动端**：所有者和团队成员共用同一套极简登录与 3-Tab 消息优先界面，权限由后端 `MemberAPIRouter` 与安全内核统一兜底，高风险审批继续由 Secure Enclave + Face ID 硬件签名保护。

## 信息架构（3-Tab 全员统一）

| 入口 | 内容与交互 | 对应后端契约 |
| --- | --- | --- |
| **极简登录（`AuthFlowView`）** | 一屏式邮箱登录 + Apple 登录占位 + 扫码加入 + 像素天空地平线，底部淡字「连接到自建服务器」作为高级自托管入口 | `POST /api/mobile/v2/session/(exchange\|email\|owner-token)` |
| **Tab 1 · 消息（默认屏）** | 顶栏空间下拉切换器 + `+` 发起对话；条件显示的「等你批准 / AI 工作中」灵动条；`全部/未读/私聊/频道/AI` 筛选；置顶天空底「私人助理」锚点；扁平原生 IM 会话流（频道 `#/🔒` + `@你` 红标、同事圆形头像 + 绿点、专员切角方形头像 + `AI` 徽标），支持左滑静音/右滑已读 | `GET /api/mobile/v2/conversations`、`POST /api/mobile/v2/dms/open`、`channels/*` |
| **统一对话页（`ConversationDetailView`）** | 频道、真人私聊、私人助理与团队专员共用同一引擎：WebSocket 实时推送、连续消息分组、AI Markdown/代码块复制、引用回复、长按 Emoji 回应、线程回复、`@` 同事与 AI 自动联想、内嵌 Face ID 审批卡 | `GET /api/mobile/v2/messages`、`POST /api/mobile/v2/messages/send`、`reaction`、`WS /api/mobile/v2/ws` |
| **Tab 2 · 动态（`ActivityTabView`）** | `等你处理` / `全部动态` 分段切换：待你拍板的 Face ID 审批卡、高风险「需电脑批准」只读卡、以及 `@你`/私信/AI 交付提醒（点击直达对应会话） | `GET /api/mobile/v2/approvals`、`POST /api/mobile/v2/approvals/decide`、`notifications` |
| **Tab 3 · 我的（`MeTabView`）** | 个人名片、多空间切换、团队成员与 AI 名录（一键发消息）、邀请链接生成、Face ID 审批钥匙状态、已登录设备管理、浅/深/系统外观切换、折叠式连接诊断与退出确认 | `GET /api/mobile/v2/bootstrap`、`devices`、`keys`、`invitations/create` |

## 设计语言两端共用

1. **视觉令牌**：`design/tokens.json` 对齐 Desktop 0.3.x 2026-10 体系（纸面 `#FBFBFA` / 深色 `#0F0F0E`、品牌蓝 `#0063D1` / `#5AA8FF`、Slime 珊瑚 `#FF6E54`、切角方形 AI 头像 `AgentCutShape`），由 `python3 scripts/design_tokens.py` 统一生成 `DesignTokens.swift` 与 `Copy.swift`。
2. **人与 AI 一眼区分**：真人同事统一使用正圆头像 + 在线绿点；AI 私人助理使用活体 `SlimeAvatar`；团队 AI 专员使用切角方形头像 + `AI` 徽标；频道使用 `#` / `🔒` 圆角方标。
3. **iOS 原生体验**：遵循 Dynamic Type、iOS 27 Liquid Glass 导航与悬浮底栏规范（标题置 `.principal` 避免胶囊裁切）、触感反馈与左/右滑快捷手势。
