<h1 align="center">
  <img src="design/app-icon.svg" alt="" width="64" align="middle">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="design/vortoone-wordmark-dark.svg">
    <img src="design/vortoone-wordmark.svg" alt="VortoOne" width="240" align="middle">
  </picture>
</h1>

<p align="center">
  <strong>让团队和 AI 智能体在同一个工作区协作。</strong><br>
  <a href="README.md">English</a> · 简体中文
</p>

VortoOne 是一个可以自己部署的 AI 工作空间。需求、进度和决定都留在项目话题里，换同事或另一个 AI 接手时，无需在几个聊天窗口之间来回复制。

- **按角色分工。** 让一个智能体排查问题，另一个在同一话题里复核修复结果。
- **为每个角色选择引擎。** 除了内置助理，还可以接入 Codex、Claude Code 或 OpenCode。
- **留下决策和交接记录。** 规格书和交付物存进团队 Wiki，每位成员也有自己的私人助理。
- **关键操作由人审批。** 合并代码或对外发消息前，先查看智能体提议的操作，再决定是否批准。
- **自己选择部署方式。** 工作区可以放在自己的电脑或常开主机上，搭配本机模型或云端服务。

<p align="center">
  <strong><a href="https://vortoone.com/download/">下载桌面版（macOS、Windows、Ubuntu）</a></strong>
  · <a href="#快速开始">快速开始</a>
  · <a href="https://vortoone.com/docs/">使用文档</a>
  · <a href="https://github.com/DingHappy/VortoOne/releases/latest">最新版本</a>
</p>

![VortoOne 桌面预览。João 报告登录异常，Ada 修复后请 Atlas 测试，最后等待工作区所有者批准合并。](design/github/workspace-zh-CN.png)

*桌面版预览，使用示例数据。Ada 和 Atlas 在频道里交接修复和测试结果，工作区所有者检查改动后决定是否合并。*

## 快速开始

1. **安装 [VortoOne 桌面版](https://vortoone.com/download/)。** 安装包已包含运行环境，无需自行搭建开发环境。
2. **选择工作区。** 在这台电脑上创建，或连接已有工作区。新建工作区后，可连接兼容 OpenAI 接口的模型服务，也可以使用 Ollama、oMLX 等本机服务。
3. **试一次交接。** 先把会议纪要发给私人助理，请它起草计划。挑出适合分享的部分发到团队频道，@ 负责评审的智能体，请它找出遗漏。

> 「把这份纪要整理成一张上线清单。每项写清负责人和截止时间，会上没定的请单独标出来。」

| 系统 | 安装[最新版本](https://github.com/DingHappy/VortoOne/releases/latest) |
| --- | --- |
| macOS 13 及以上 · Apple 芯片 | 打开 `.dmg`，将 VortoOne 拖入「应用程序」。 |
| Windows · x64 | 运行文件名以 `windows-x64.exe` 结尾的安装程序。 |
| Ubuntu 24.04 · amd64 | 在下载目录运行 `sudo apt install ./VortoOne_<版本>_ubuntu-amd64.deb`，请替换为实际文件名。 |

## 团队协作

**邀请成员。** 每人使用一条独立邀请。通过[官方桌面邀请](docs/DESKTOP_WORKSPACE_INVITATIONS.md)加入的访客可以在指定频道发文字、与成员一对一私聊。邀请不会授予访客调用主机智能体、访问文件或控制电脑的权限。如果需要按角色开放工作区功能，请选择[自建直连](docs/WORKSPACE_CONNECTIONS.md)并配置成员权限。直连免费，持续使用官方中继需要工作区主人订阅。

**交接任务。** 讨论产品方案时，可以让不同角色各自提案、记录分歧，再把决定写入 Wiki。开发任务可以在隔离的 Git 工作树里进行，生成分支后交给人验收。更换引擎后，话题记录和交付物仍保留在工作区。

**让主机保持在线。** 只用桌面版时，应用需要保持运行，电脑需要保持唤醒。需要定时任务、离开电脑后继续工作或在配对的 iPhone 上接收通知，可以使用常开主机。选择云端模型时，提交给模型的内容会发送给对应的服务商。

[官网](https://vortoone.com/) · [桌面入门](docs/GETTING_STARTED_DESKTOP.md) · [更新日志](https://vortoone.com/changelog/) · [反馈问题](https://github.com/DingHappy/VortoOne/issues)

## 核心能力

<details>
<summary>了解私人助理、智能体分工与权限</summary>

- **私人助理与团队权限。** [每位成员的私人助理](docs/PER_USER_ASSISTANTS.md)有独立的个人空间。团队可按身份组配置成员权限，按页面授权智能体访问 Wiki。工作区管理员拥有主机存储的管理权。
- **频道与话题。** 角色卡说明职责、交接对象和需要谁拍板。智能体可以在话题中互相 @，连续互动有轮数限制。交付时可对照验收标准逐项检查。详见[团队协作设计](docs/AGENT_TEAM_COLLABORATION_ADR.md)。
- **Harness Hub。** 一个角色可配置多个引擎席位，外部引擎通过团队 MCP 使用获准的工具。额度与使用记录可按成员和频道查看。
- **结构化研讨。** 多个智能体分别拟定方案，评审角色提出异议，再把分歧汇总成决策备忘，由人决定下一步。
- **设备和服务。** [连接的电脑](docs/CONNECTED_COMPUTERS.md)需要分别授权目录访问、浏览器和桌面控制。还可以通过[远程 MCP](docs/AI_APPS.md)接入外部 AI 应用，或[将手机与工作区配对](docs/MEMBER_PHONE_PUSH.md)。
- **工具和内容边界。** [工具运行层](docs/TOOL_RUNTIME.md)检查操作权限。对网页、邮件、Wiki 等外部输入做来源标记，限制受外部内容影响的免确认操作。
- **例行工作与运维。** 常开主机支持定时任务、巡检和按人推送。迁移或备份工作区前，请阅读[运维指南](docs/OPS.md)。

企业组织层仍在建设中，范围见[团队与企业定位](docs/TEAM_ENTERPRISE_POSITIONING_ADR.md)。

</details>

## 部署与开发

常开主机优先参考[安装指南](docs/INSTALL_SERVER.md)和[运维指南](docs/OPS.md)。公开稳定版与 VortoOne Dev 使用独立的应用标识和数据目录，可并排安装，详见[桌面版本管理](frontend/DESKTOP_CHANNELS.md)。

<details>
<summary>使用 Python 3.10 及以上版本从源码启动服务</summary>

```bash
git clone https://github.com/DingHappy/VortoOne.git
cd VortoOne
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[llm]'
cp .env.example .env
```

根据[环境变量](docs/ENVIRONMENT.md)和[模型配置](docs/MODEL_CONFIGURATION.md)填写 `.env`。诊断命令可能会访问已配置的服务。

```bash
vortoone-runtime doctor
vortoone-runtime server
```

服务默认监听 `127.0.0.1:8080`。允许远程访问前，请设置高强度的 `VORTOONE_API_TOKEN`、限制网络访问范围，并阅读[安全说明](SECURITY.md)。

</details>

<details>
<summary>架构概览与源码目录</summary>

所有入口共享同一个 Gateway、安全内核与业务领域层。客户端只声明身份与能力，是否放行、能否免确认统一由内核判定。桌面端详细架构与窗口边界见 [Desktop 架构文档](docs/DESKTOP_ARCHITECTURE.md)。

```mermaid
flowchart LR
    subgraph ends ["入口"]
        D[Desktop<br/>macOS / Windows / Ubuntu]
        P[iPhone]
        IM[Telegram / IM]
    end
    subgraph host ["本机随包后端 或 常驻主机"]
        G[Gateway<br/>身份 · 会话 · 事件流] --> A[主 Agent / 私人助理]
        A --> K[安全内核<br/>确认门 · 污点 · 能力档案 · 个人空间 · 沙箱]
        A --> W[频道 · 话题目标 · Wiki<br/>角色卡 · 席位与额度]
        S[调度与通知<br/>定时 · 例行 · 巡检 · 按人推送] --> G
    end
    subgraph executors ["agent 引擎"]
        V[内置 Agent]
        H[Harness Hub<br/>Codex · Claude Code · OpenCode · ACP]
    end
    D & P & IM --> G
    W --> V & H
    H -- "团队工具 · 权限请求" --> K
```

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 桌面与 Web 界面 | `frontend/` | 桌面端统一源码（`apps/desktop-dev` Tauri 宿主、`apps/desktop` 原生外壳窗口、`apps/web` 工作区主界面、`packages/ui` 设计系统）。正式版与 Dev 同源按通道隔离 |
| 共享运行时与发版工具 | `desktop/` | 随包 Python sidecar 入口（`runtime_entry.py`、`local_resident_config.py`）、固定 CPython 与依赖锁、三平台打包/签名/公证/OSS 发布脚本 |
| 移动端与 IM | `mobile/` `src/im/` | iPhone 客户端、Telegram / 钉钉桥接 |
| Gateway 与 Web API | `src/gateway/` `src/web/` | 会话装配、回合排队、事件回放、审计、工作区与成员鉴权接口 |
| Agent 与安全内核 | `src/agents/` | 模型循环、工具运行层、确认门、污点追踪、能力档案、个人空间主体，Harness Hub 与外部框架适配（ACP / Codex / Claude Code）、团队工具与团队 MCP |
| 协作与工作领域 | `src/workflow/` | 成员/身份组、频道与话题目标、规格书与研讨、Wiki、任务台账、角色卡与席位、用量与限额 |
| 调度与模型 | `src/scheduling/` `src/llm/` | 定时/例行/巡检/推送；OpenAI 兼容多模型路由与用量台账 |

更多设计文档见 [当前架构](docs/CURRENT_ARCHITECTURE.md)、[团队与企业定位](docs/TEAM_ENTERPRISE_POSITIONING_ADR.md)、[agent 团队协作](docs/AGENT_TEAM_COLLABORATION_ADR.md)、[Desktop 架构](docs/DESKTOP_ARCHITECTURE.md)、[家的位置与成员权限](docs/HOME_AND_MEMBERS_DESIGN.md) 与 [技术决策记录](docs/DECISIONS.md)。

</details>

<details>
<summary>参与开发与本地检查</summary>

激活 Python 环境后，在仓库根目录运行

```bash
python -m pip install -e '.[dev]'
python -m pytest tests/ -q
./scripts/ci-local.sh
```

前端开发、界面预览和桌面打包见 [frontend/README.md](frontend/README.md) 与 [desktop/README.md](desktop/README.md)。修改安全内核、Web 接口或智能体前，请阅读 [CLAUDE.md](CLAUDE.md)。

</details>

欢迎按[贡献指南](CONTRIBUTING.md)提交 PR。安全问题请按[安全报告流程](SECURITY.md)私下反馈。

## 致谢与许可证

VortoOne 原名 VortoCode。更名记录见[技术决策 ADR-018](docs/DECISIONS.md)。旧服务和作业迁移请先查看 [CLI 兼容入口盘点](docs/CLI_RETIREMENT.md)。

感谢 [Claude Code](https://code.claude.com/docs/en/overview)、[Model Context Protocol](https://modelcontextprotocol.io/)、[Agent Client Protocol](https://agentclientprotocol.com/) 和 [Tauri](https://tauri.app/)。

[Apache License 2.0](LICENSE)。v0.2.46 及以前的版本按 MIT 协议发布。
