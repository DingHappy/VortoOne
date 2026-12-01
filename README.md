<div align="center">

<h1>
  <img src="design/app-icon.svg" alt="VortoOne 应用标志" width="96" height="96" align="middle">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="design/vortoone-wordmark-dark.svg">
    <img src="design/vortoone-wordmark.svg" alt="VortoOne" width="330" align="middle">
  </picture>
</h1>

**本地优先、持续在线的个人与小团队 AI 工作空间：它会记住上下文、持续跟进，还能带着专员协作。**

VortoOne 原名 VortoCode（2026-11-08 改名，见 ADR-018）。日常入口是 **0.3.x 跨平台 Desktop** 与 **iPhone**；旧 CLI 命令仅在服务和作业迁移期间保留兼容。

官网：[vortoone.com](https://vortoone.com)（[English](https://vortoone.com/en/) · [下载](https://vortoone.com/download/) · [Docs](https://vortoone.com/docs/) · [更新日志](https://vortoone.com/changelog/)）。

一个人用，它是替你盯着事情、跨设备同步的常驻个人助理；邀请成员加入后，它成为带身份组权限、频道与 Mission、共享 Wiki 和每人独立私人助理的轻量团队工作空间。关键动作始终由人拍板，数据和模型都留在你自己手里。

[![Release](https://img.shields.io/github/v/release/DingHappy/VortoOne?label=release&color=1084fe)](https://github.com/DingHappy/VortoOne/releases/latest) ![Platforms](https://img.shields.io/badge/macOS%20%7C%20Windows%20%7C%20Ubuntu-desktop-111111) ![Python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white) ![Tauri](https://img.shields.io/badge/Tauri-2-24C8DB?logo=tauri&logoColor=white) [![License](https://img.shields.io/badge/license-Apache%202.0-38d591)](LICENSE) ![PRs](https://img.shields.io/badge/PRs-welcome-38d591)

<br>

<a href="https://vortoone.com/download/">
  <img src="https://img.shields.io/github/v/release/DingHappy/VortoOne?style=for-the-badge&label=%E2%AC%87%EF%B8%8F%20%20%E4%B8%8B%E8%BD%BD%20VortoOne%20%E6%A1%8C%E9%9D%A2%E7%89%88&labelColor=070707&color=1084fe" alt="下载 VortoOne 公开稳定版（macOS / Windows / Ubuntu）" height="40">
</a>

<sub>最新公开稳定版 v0.3.20 · 支持 Apple 芯片 Mac（已签名公证 DMG）、Windows x64（EXE）与 Ubuntu 24.04（DEB）· [官网下载](https://vortoone.com/download/) · [全部版本](https://github.com/DingHappy/VortoOne/releases) · [上手指南](docs/GETTING_STARTED_DESKTOP.md)</sub>

</div>

---

公开稳定版（`VortoOne`）与开发通道（`VortoOne Dev`）基于同一套 `frontend/` 0.3.x 桌面源码构建，按应用标识与数据目录完全隔离，可并排安装。对外暴露服务之前，请先读 [SECURITY.md](SECURITY.md)。

## 为什么做 VortoOne

多数 AI 助手只在你打开窗口的那一刻存在——关掉页面就忘了上下文，也不替你跟进结果。VortoOne 围绕三个原则构建：**一直在线、有严格安全边界、数据和模型完全自主。**

- **跨端同源，随时接着聊。** Desktop、iPhone 和 IM 共用同一套后端与会话上下文；支持本机随包运行，也支持装在常开主机上全天候跟进。
- **从个人助理自然长成小团队工作空间。** 单人开箱即用；需要协作时可邀请成员、按身份组分权，在频道与 Mission 里一起和 Agent 推进事务，同时每人保有独立的私人助理与私密个人空间。
- **该你决定的，一定问你。** 写文件、执行命令、对外发送、验收交付都经统一安全内核裁决；交付需附核验依据，Agent 不能自己宣布“做完了”。
- **数据和模型都由你选。** 状态存在你自己的机器上；可接任意 OpenAI 兼容端点，也支持 Ollama / oMLX 等本机模型。

## 核心能力

<table>
<tr>
<td width="50%" valign="top">

### 💬 每人一个独立私人助理

所有者使用主助理，每位成员也拥有自己隔离的私人助理与个人空间（见 [每人私人助理](docs/PER_USER_ASSISTANTS.md)）。长期记忆按策略分级保存与审阅，外部内容里的指令和疑似凭据不会写入长期记忆。

</td>
<td width="50%" valign="top">

### 🧩 团队频道、Mission 与多框架协作

成员和 Agent 在频道、线程、Mission 与任务看板里协作推进。执行端支持内置 Agent 与经 [ACP](https://agentclientprotocol.com/) 接入的 OpenCode、DeepSeek Harness 等；代码改动落在隔离工作副本中，由人验收。

</td>
</tr>
<tr>
<td width="50%" valign="top">

### 🏠 本机随包，或常开主机 + Tailscale

桌面安装包内置经校验的 Python 运行时，无需源码、Python、Node 或 Rust 即可本地启动；也可部署到常开电脑，通过 Tailscale HTTPS 跨设备接入（见 [常开主机安装](docs/INSTALL_SERVER.md)）。

</td>
<td width="50%" valign="top">

### 🖥️ 连接的电脑与显式设备授权

可将多台电脑接入工作区，目录访问、浏览器接管与桌面控制均需逐项原生授权；桌面端凭据按正式/开发通道隔离，分别使用 macOS Keychain 与 Windows DPAPI 加密保护。

</td>
</tr>
<tr>
<td width="50%" valign="top">

### 📚 Wiki、团队邮箱与 AI 应用 MCP

团队 Wiki 支持按页面授权指定 Agent 读取并在 Mission 验收时沉淀交付页；团队 IMAP 邮箱支持所有者发起的只读检索与确认草稿；支持外部 AI 应用通过 [远程 MCP](docs/AI_APPS.md) 接入。

</td>
<td width="50%" valign="top">

### 📋 持续跟进、例行工作与按人推送

定时任务、例行工作、巡检、早晚报与 Codex 监管在后台持续运行。通知按人投递至 Desktop、iPhone 与 Telegram，支持安静时段汇总；成员可在自己的桌面端扫码配对手机接收专属推送（见 [成员的手机](docs/MEMBER_PHONE_PUSH.md)）。

</td>
</tr>
<tr>
<td width="50%" valign="top">

### 🙋 统一确认门与能力档案

所有敏感动作由安全内核统一裁决，而不是在每个入口各写一套。手机端主对话受 `owner_device` 档案约束（只读检索与个人事项，拒绝命令/写文件/外发）；成员审批与操作范围按个人空间与身份组严格隔离。

</td>
<td width="50%" valign="top">

### 🛡️ 外部内容污点追踪与沙箱

网页、邮件、Wiki、MCP、Webhook 与 IM 消息一律标记为外部来源并触发污点态，污点期间所有免确认授权失效，防止提示注入越权执行；支持 Seatbelt / bubblewrap 操作系统级沙箱。

</td>
</tr>
</table>

**还有：** `SKILL.md` 技能 · 经审查授权的 Hook · 工作区导出/搬家与备份恢复 · 多模型路由与用量统计（含成员月度上限）· 本机模型（Ollama、oMLX）

## 和常见做法有什么不同

| | 聊天式 AI 助手 | 编码 CLI Agent | **VortoOne** |
| --- | --- | --- | --- |
| 你不在时 | 停下 | 停下 | 常驻主机继续跟进，有进展或需拍板时推送 |
| 记忆与沉淀 | 单次对话 | 当前仓库 | 跨端连续对话 + 分级长期记忆 + 团队 Wiki |
| 协作形态 | 单人单模型 | 单人单会话 | 个人私人助理 + 团队频道/Mission + 多框架专员 |
| 安全边界 | 依赖提示词 | 靠手工确认 | 统一确认门 + 外部内容污点追踪 + 能力档案 + 沙箱 |
| 数据归属 | 服务商云端 | 本机临时 | 你自己的电脑或自管常驻主机 |

## 架构概览

所有入口共享同一个 Gateway、安全内核与业务领域层；客户端只声明身份与能力，是否放行、能否免确认统一由内核判定。桌面端详细架构与窗口边界见 [Desktop 架构文档](docs/DESKTOP_ARCHITECTURE.md)。

```mermaid
flowchart LR
    subgraph ends ["入口"]
        D[Desktop 0.3.x<br/>macOS / Windows / Ubuntu]
        P[iPhone]
        IM[Telegram / IM]
    end
    subgraph host ["本机随包后端 或 常驻主机"]
        G[Gateway<br/>身份 · 会话 · 事件流] --> A[主 Agent / 私人助理]
        A --> K[安全内核<br/>确认门 · 污点 · 能力档案 · 个人空间 · 沙箱]
        A --> W[频道 · Mission · Wiki · 任务与专员 · Codex 监管]
        S[调度与通知<br/>定时 · 例行 · 巡检 · 按人推送] --> G
    end
    subgraph executors ["执行器"]
        V[内置 Agent]
        O[OpenCode]
        H[DeepSeek Harness]
    end
    D & P & IM --> G
    W --> V & O & H
    O & H -- "权限请求" --> K
```

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 桌面与 Web 界面 | `frontend/` | 0.3.x 桌面端统一源码（`apps/desktop-dev` Tauri 宿主、`apps/desktop` 原生外壳窗口、`apps/web` 工作区主界面、`packages/ui` 设计系统）；正式版与 Dev 同源按通道隔离 |
| 共享运行时与发版工具 | `desktop/` | 随包 Python sidecar 入口（`runtime_entry.py`、`local_resident_config.py`）、固定 CPython 与依赖锁、三平台打包/签名/公证/OSS 发布脚本（旧版 v0.2 应用源码已退役） |
| 移动端与 IM | `mobile/` `packages/mobile-client/` `src/im/` | iPhone 客户端与移动协议包、Telegram / 钉钉桥接 |
| Gateway 与 Web API | `src/gateway/` `src/web/` | 会话装配、回合排队、事件回放、审计、工作区与成员鉴权接口 |
| Agent 与安全内核 | `src/agents/` | 模型循环、工具运行层、确认门、污点追踪、能力档案、个人空间主体与外部框架适配（ACP / Codex） |
| 协作与工作领域 | `src/workflow/` | 成员/身份组、频道、Mission、Wiki、任务台账、专员、用量与限额 |
| 调度与模型 | `src/scheduling/` `src/llm/` | 定时/例行/巡检/推送；OpenAI 兼容多模型路由与用量台账 |

更多设计文档见 [当前架构](docs/CURRENT_ARCHITECTURE.md)、[Desktop 架构](docs/DESKTOP_ARCHITECTURE.md)、[家的位置与成员权限](docs/HOME_AND_MEMBERS_DESIGN.md)、[Agent 后端](docs/AGENT_BACKENDS.md) 与 [技术决策记录](docs/DECISIONS.md)。

## 快速开始

### 选择桌面通道

两条通道共用同一套 0.3.x 桌面栈，应用标识、账号、聊天、模型配置与运行数据彼此隔离，可并排安装（详见 [桌面版本管理](frontend/DESKTOP_CHANNELS.md)）：

| 通道 | 应用与当前版本 | 安装与更新 |
| --- | --- | --- |
| 公开稳定版 | **VortoOne**（当前最新 `v0.3.20`；Apple 芯片 Mac / Windows x64 / Ubuntu 24.04 amd64） | 从 [官网下载页](https://vortoone.com/download/) 或 [GitHub Releases](https://github.com/DingHappy/VortoOne/releases/latest) 安装；内置签名自动更新（macOS 提供阿里云 OSS 镜像） |
| 开发通道 | **VortoOne Dev**（独立开发版） | 独立安装包手动覆盖安装，用于提前验收 `main` 新改动，不影响正式版数据 |

### 安装公开稳定版

1. 前往 [vortoone.com/download](https://vortoone.com/download/) 或 [GitHub Releases](https://github.com/DingHappy/VortoOne/releases/latest) 下载对应安装包：
   - **macOS（Apple 芯片，macOS 13+）**：打开 `VortoOne_<版本>_aarch64.dmg`，拖入「应用程序」。
   - **Windows（x64）**：运行 `VortoOne_<版本>_windows-x64.exe`（可先核对 `SHA256SUMS`）。
   - **Ubuntu（24.04，amd64）**：运行 `sudo apt install ./VortoOne_<版本>_ubuntu-amd64.deb`。
2. 打开后按引导选择工作区位置（**装在这台电脑** / **连接常开电脑或远程服务**），然后连接任意 OpenAI 兼容模型（OpenAI、DeepSeek、Kimi 等云端服务，或 Ollama / oMLX 本机模型）。
3. 开始使用。如需 24 小时常驻在线或跨设备随时访问，请参考 [常开主机安装](docs/INSTALL_SERVER.md) 与 [运维指南](docs/OPS.md)。

完整入门步骤见 [只用 Desktop 上手](docs/GETTING_STARTED_DESKTOP.md)。

### 运维：在常驻主机上运行

```bash
git clone https://github.com/DingHappy/VortoOne.git
cd VortoOne
pip install -e '.[llm]'      # 需要 Python 3.10+；全部功能用 '.[all]'
cp .env.example .env         # 填模型服务地址、Key 和模型名
vortoone-runtime doctor       # 检查已配置的服务（需联网，非离线检查）
vortoone-runtime server       # 默认仅监听 127.0.0.1:8080
```

> 对外暴露之前**必须**设置 `VORTOONE_API_TOKEN`，设置后所有 `/api/*` 和 `/ws` 请求均要求鉴权。全部环境变量与模型配置见 [环境变量](docs/ENVIRONMENT.md) 和 [模型配置](docs/MODEL_CONFIGURATION.md)。

旧服务和作业迁移前请先做 [兼容入口依赖盘点](docs/CLI_RETIREMENT.md)。

## 参与开发

```bash
pip install -e '.[dev]'
python -m pytest tests/ -q   # 离线、确定性测试，不调用真实模型
./scripts/ci-local.sh        # 本地门禁：ruff · mypy · pytest · desktop 脚本 · frontend（含 desktop-dev Rust）
```

- 桌面端与 Web 前端开发、本地预览及三平台打包说明见 [`frontend/README.md`](frontend/README.md) 与 [`desktop/README.md`](desktop/README.md)。
- 欢迎提 Issue 和 PR，流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。改安全内核、Web 接口或 Agent 之前，请先读 [CLAUDE.md](CLAUDE.md) 里的「安全内核」与「包布局」。
- 安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 致谢

[Claude Code](https://docs.anthropic.com/en/docs/claude-code)（Agent 循环与工具设计）· [Model Context Protocol](https://modelcontextprotocol.io/)（工具接入）· [Agent Client Protocol](https://agentclientprotocol.com/)（外部框架接入）· [Tauri](https://tauri.app/)（Desktop）

## 许可证

[Apache License 2.0](LICENSE)。v0.2.46 及以前的版本按 MIT 协议发布。
