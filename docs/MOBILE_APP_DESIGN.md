# iPhone 端设计（0.3.25 重构版）

日期：2026-12-06。本版取代 2026-11-07 的 v0.2 草案（无底栏 + 左侧抽屉 + 五段助理详情）与旧版浏览器只读页（已于 2026-12-06 退役）。

## 一句话定位

VortoOne iOS 是 Desktop 0.3.x 工作空间在移动端的原生搭档，共用 Desktop 0.3.x 的 2026-10 视觉体系（天空纸面、品牌蓝、切角 Slime 活体形象与同心圆角），保留公网手机网关与硬件安全芯片边界（ADR-009 / 011 / 012 / 033 / 034 / 035）。

## 信息架构（双身份）

首次打开自动区分两种入口，单台手机同时只保留一种身份（ADR-033）：

### 1. 所有者模式（三栏原生 Tab）

彻底废除 ADR-034 裁撤后只剩一项的空抽屉和含两个死标签页的五段助理详情弹窗：

| 标签页 | 内容 | 对应能力 |
| --- | --- | --- |
| **对话**（默认首屏） | 顶部活体 Slime 头像 + 状态行；有待批时浮出灵动待处理条（类 Desktop `NoticeIsland`）；支持 Markdown 与带一键复制的代码块、日期时间分组、长按复制、底部折叠队列条与胶囊输入框 | `/api/mobile/native/chat*` |
| **审批**（带待批角标） | 分「等你处理」「审批记录」两段：收拢对话待确认卡与专员动作审批，提供快捷拒绝理由标签、结构化参数折叠、Face ID 加强确认，以及历史记录与权限边界 | `/api/mobile/native/chat/card`、`staff/actions`、`staff/action`、`access` |
| **我的** | 活体形象卡、常驻电脑连接状态、安全芯片签名与加密推送状态、核对码展示；二级页「连接与来源核对」保留来源新鲜度诊断；账号退出与远端撤销重试 | `/api/mobile/native/bootstrap`、`snapshot`、`keys`、`push`、`logout` |

### 2. 团队成员模式（ADR-033 第 4 步，两栏原生 Tab）

- **扫码配对**：原生相机扫描 Desktop「设置 → 通知 → 手机 → 添加手机」的二维码（模拟器/无相机环境支持手动粘贴配对码），手机本地生成 `vcm_` 凭据与核对码，电脑端批准后自动进入。
- **收件箱**（带未读角标）：全部 / 未读筛选、一键全部标已读、通知详情页与电脑端处理引导。
- **我的**：加密推送登记（复用 `VortoCodeNotification` 共享解密钥匙）、已登记设备列表与退出撤销。

## 视觉与工程结构

- **设计令牌对齐 Desktop 0.3.x**：`design/tokens.json` 同步 `frontend/packages/ui/src/styles/tokens.css` 的浅/深色板（`#fbfbfa`/`#0f0f0e` 画布、`#f6f9fd`/`#0b0d11` 天空衬底、`#0063d1`/`#5aa8ff` 品牌蓝、`#ff6e54` Slime 珊瑚色、同心圆角），由 `python scripts/design_tokens.py` 生成 `MobileCore/DesignTokens.swift` 与 `Copy.swift`。
- **模块拆分**：`VortoCodeMobile/` 拆分为 `DesignSystem/`、`Onboarding/`、`Owner/`、`Member/` 与底层 `Session` / `DeviceKeys`，由 `mobile/ios/project.yml` 经 XcodeGen 生成工程。
- **已退役**：旧版浏览器只读手机页（`mobile/src/`、`/mobile`、`/mobile/manage`、`/static/mobile/*`）、`packages/mobile-client/`、`prototypes/mobile-assistant/` 及 CI `mobile-client` 任务已于 2026-12-06 退役删除。
