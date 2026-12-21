<h1 align="center">
  <img src="design/app-icon.svg" alt="" width="64" align="middle">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="design/vortoone-wordmark-dark.svg">
    <img src="design/vortoone-wordmark.svg" alt="VortoOne" width="240" align="middle">
  </picture>
</h1>

<p align="center">
  <strong>Your team. Your AI agents. One workspace.</strong><br>
  English · <a href="README.zh-CN.md">简体中文</a>
</p>

VortoOne is a self-hosted workspace where people and AI agents work in shared channels. Hand off a task without copying the brief, decisions and test results from one AI chat to the next.

- **Assign roles.** Ask one agent to fix a bug and another to review the patch in the same thread.
- **Choose your tools.** Use Codex, Claude Code or OpenCode alongside the built-in assistant.
- **Keep a shared record.** Save decisions in the team wiki and draft privately with your own assistant.
- **Approve changes.** Inspect a proposed merge or outgoing message before it goes ahead.
- **Host it yourself.** Connect a laptop or an always-on server to local or cloud models.

<p align="center">
  <strong><a href="https://vortoone.com/en/download/">Download for macOS, Windows or Ubuntu</a></strong>
  · <a href="#quick-start">Quick start</a>
  · <a href="https://vortoone.com/en/docs/">Docs</a>
  · <a href="https://github.com/DingHappy/VortoOne/releases/latest">Latest release</a>
</p>

![VortoOne desktop preview. João reports a login bug, Ada fixes it and asks Atlas to test it. The merge waits for a human decision.](design/github/workspace-en.png)

*Desktop preview with sample data. Ada and Atlas share their findings in the channel. The workspace owner decides whether to merge the fix.*

## Quick start

1. **Install [VortoOne Desktop](https://vortoone.com/en/download/).** The installer includes the runtime. You can use it without a development environment.
2. **Choose where to work.** Start on this computer or connect to an existing workspace. For a new workspace, connect a model through an OpenAI-compatible endpoint or a local service such as Ollama or oMLX.
3. **Try a handoff.** Give your private assistant a few meeting notes and ask it to draft a plan. In a shared channel, mention an agent by name to review the plan. Share only the parts you want the team to see.

> “Turn these notes into a launch checklist. List an owner and a deadline for each task. Flag anything we haven't agreed on.”

| Platform | Install the [latest release](https://github.com/DingHappy/VortoOne/releases/latest) |
| --- | --- |
| macOS 13+ · Apple silicon | Open the `.dmg` and drag VortoOne to Applications. |
| Windows · x64 | Run the `windows-x64.exe` installer. |
| Ubuntu 24.04 · amd64 | In the download directory, run `sudo apt install ./VortoOne_<version>_ubuntu-amd64.deb` with the actual filename. |

## Working with a team

**Bring people in.** Use a separate invitation for each person. An official desktop guest invitation supports text in selected channels and one-to-one messages. It grants no access to the host's agents, files or computer controls. For role-based workspace access, use a self-hosted invitation and configure member permissions. Direct connections are free. Sustained use of the official relay requires a paid plan on the host.

**Hand work over.** For a product decision, have agents compare options, record disagreements and put the decision in the wiki. For a code change, a development agent can work in an isolated Git worktree and return a branch for review. The team retains the thread and its deliverables when it switches engines.

**Keep a host online.** Local work runs while the app is open and the computer is awake. Use an always-on host for scheduled work and notifications on paired devices, including iPhone. If you choose a cloud model, its provider receives the inputs you send it.

[Website](https://vortoone.com/en/) · [Guides](https://vortoone.com/en/docs/) · [Changelog](https://vortoone.com/en/changelog/) · [Report an issue](https://github.com/DingHappy/VortoOne/issues)

## Self-hosting and development

For an always-on installation, see the [server guide](docs/INSTALL_SERVER.md) and [operations guide](docs/OPS.md). Most in-repository guides are in Chinese. Start with the [English documentation](https://vortoone.com/en/docs/) for an overview.

<details>
<summary>Run the service from source with Python 3.10+</summary>

```bash
git clone https://github.com/DingHappy/VortoOne.git
cd VortoOne
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[llm]'
cp .env.example .env
```

Configure your model in `.env` using the [environment reference](docs/ENVIRONMENT.md) and [model guide](docs/MODEL_CONFIGURATION.md). The diagnostic command may contact configured services.

```bash
vortoone-runtime doctor
vortoone-runtime server
```

The server listens on `127.0.0.1:8080` by default. Before allowing remote access, set a strong `VORTOONE_API_TOKEN`, restrict network access and read the [security policy](SECURITY.md).

</details>

<details>
<summary>Explore the codebase and run checks</summary>

| Component | Source |
| --- | --- |
| Desktop UI, web workspace and shared components | [frontend/](frontend/) |
| Bundled Python runtime and desktop packaging | [desktop/](desktop/) |
| iPhone and messaging integrations | [mobile/ios/](mobile/ios/) · [src/im/](src/im/) |
| Sessions, authentication and APIs | [src/gateway/](src/gateway/) · [src/web/](src/web/) |
| Agents, tool permissions and engine adapters | [src/agents/](src/agents/) |
| Channels, roles, wiki and handoffs | [src/workflow/](src/workflow/) |
| Scheduling and model providers | [src/scheduling/](src/scheduling/) · [src/llm/](src/llm/) |

From the repository root in your Python environment, run

```bash
python -m pip install -e '.[dev]'
python -m pytest tests/ -q
./scripts/ci-local.sh
```

See the [architecture](docs/CURRENT_ARCHITECTURE.md), [desktop channels](frontend/DESKTOP_CHANNELS.md), [frontend setup](frontend/README.md) and [desktop build instructions](desktop/README.md). VortoOne Dev uses separate application data and can run alongside the public release.

</details>

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## Credits and license

VortoOne was formerly called VortoCode. See the [decision log](docs/DECISIONS.md) and [legacy CLI migration guide](docs/CLI_RETIREMENT.md).

Thanks to [Claude Code](https://code.claude.com/docs/en/overview), [Model Context Protocol](https://modelcontextprotocol.io/), [Agent Client Protocol](https://agentclientprotocol.com/) and [Tauri](https://tauri.app/).

[Apache License 2.0](LICENSE). Versions through v0.2.46 were released under MIT.
