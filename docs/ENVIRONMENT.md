# 环境变量参考

VortoOne 读取的全部 `VORTOONE_*` 环境变量。常用项的示例与注释在仓库根目录的 `.env.example`；这里是完整清单，按用途分组。

- **默认**：不设时的行为。「—」表示不设就不启用。
- **读取位置**：相对 `src/` 的模块。改行为前先看那里的注释。
- 布尔开关一般接受 `1/true/yes/on` 与 `0/false/no/off`，具体以读取处为准。
- **改名前的 `VORTOCODE_*` 照样生效**（2026-11-08 改名，ADR-018 批次 B）。进程一启动就把 `VORTOCODE_X` 换成 `VORTOONE_X`，`.env` 加载后再换一次；两个都设了以 `VORTOONE_X` 为准，旧名字不会再传给子进程。Desktop 起引擎、`desktop/scripts` 下的构建脚本、`scripts/` 下不导入 `src` 的运维脚本也按同一规则处理。`vc doctor` 的 env-names 一项会列出还在用的旧名字。见 `src/env_compat.py`。
- 例外：Caddy 模板（`deploy/Caddyfile.*`）里的 `{$VORTOCODE_HTTPS_HOST}`、`{$VORTOCODE_TLS_CERT}`、`{$VORTOCODE_TLS_KEY}` 由 Caddy 自己读，暂不改名；`scripts/mobile-release.sh` 改手机网关环境文件时沿用文件里现有的键名。
- 更早的 `AUTODEV_*` 前缀，少数变量还认，同样见 `src/env_compat.py`。
- `tests/unit/test_environment_reference.py` 会检查代码里读到的每个变量都列在本文件里。新增变量时请一并补上。

## 服务与安全

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_GITHUB_CI_SECRET` | 未设置时关闭 | [一次性 CI 跟进](MISSION_CI.md)使用的 GitHub Webhook 随机签名密钥。至少 32 个字符，不与工作区访问令牌共用。只在服务端配置。 | `web/routers/app_api/ci.py` |
| `VORTOONE_API_TOKEN` | — | 主 API 与 `/ws` 的管理员鉴权。手机读取使用独立授权，账号管理桥仍需此令牌。对外暴露服务前必须设为强随机值。 | `web/auth.py`、`cli.py`、`gateway/doctor.py` 等 |
| `VORTOONE_PERSONAL_VAULT_DIR` | — | 显式启用个人 Vault。指向家与状态目录之外的绝对 `.vortoone-personal-vault` 目录，目录由服务用户持有（权限 `0700`），内置同一用户的 32 字节随机 `master.key` 普通文件（权限 `0600`）。部署需已有 `cryptography`。填写目录路径。 | `web/app_personal_vault.py` |
| `VORTOONE_ALLOW_INSECURE_BIND` | `0` | 没设 API 令牌却绑定非本机地址时，服务默认拒绝启动；设 `1` 显式放行（如前面有已鉴权的反向代理）。 | `web/server.py` |
| `VORTOONE_ENABLE_SHELL` | `0` | 宿主机命令执行的唯一总开关（`sandbox/policy.py:shell_enabled`）。Web 的 `require_shell`、cron 命令作业、终端都只认它。 | `sandbox/policy.py` 等 |
| `VORTOONE_SANDBOX` | `auto` | OS 沙箱（seatbelt / bwrap）策略。`off` 只应在可信环境里显式放开宿主机执行。 | `sandbox/policy.py`、`agents/shell.py` 等 |
| `VORTOONE_ENV_PASSTHROUGH` | — | 逗号分隔的精确变量名，准许穿透到子进程；默认剥离运行端管理员/控制/IM 凭证、`VORTOONE_PROVIDER_<NAME>_KEY` 及可信宿主登记的 bot 秘密变量。只认宿主进程环境、不认项目文件或通配符；关闭 bot 不撤销其变量名保护。它不提供文件/Keychain 隔离，详见 [凭证边界](PERSONAL_AGENT_BOUNDARIES.md)。 | `sandbox/policy.py` |
| `VORTOONE_OPS_TOKEN` | — | 运维报到端点的专用令牌。只在常驻助理（通用范围）开放，不设则端点不存在。 | `web/routers/ops_heartbeat.py` |
| `VORTOONE_VOICE_MCP_TOKEN` | — | 语音 MCP 端点的专用令牌。只在常驻助理开放，不设则端点不存在。 | `web/routers/voice.py` |

## 邀请链接与发信

| 变量 | 默认 | 作用 | 读取位置 |
|------|------|------|----------|
| `VORTOONE_JOIN_EMAIL_CODES` | 关 | 设 `1` 打开凭邀请链接申请时的邮箱验证码（主人 2026-11-23 定：保留这个开关）。还要配好下面两项才算开着；开着时登录配置里的 `passwordReset` 为真，成员也能凭邮件自己找回密码。 | `workflow/members/join_codes.py` |
| `VORTOONE_SMTP_URL` | 无 | 发信服务器：`smtp+starttls://用户名:密码@主机:端口`（也认 `smtps://`、`smtp://`）。只放在服务器的环境文件里，不进日志。 | `workflow/members/join_codes.py` |
| `VORTOONE_MAIL_FROM` | 无 | 发件地址。 | `workflow/members/join_codes.py` |

## 手机账号与独立网关

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_STUN_URL` | `stun:stun.cloudflare.com:3478` | HTTPS 邀请连接中用于发现 WebRTC 直连地址。设为空或 `off` 可停用外部 STUN，仍可尝试局域网直连。 | `gateway/relay_direct.py` |
| `VORTOONE_ACCOUNT_URL` | `https://account.vortotech.com` | 服务端可信账号来源，只接受规范 HTTPS origin 或开发用 HTTP 回环地址。手机身份必须由该来源核验；不按邮箱匹配归属。 | `gateway/account_service.py` |
| `VORTOONE_MOBILE_PUBLIC_ORIGIN` | — | 手机入口的完整 origin，包含实际公开端口，不含路径、查询或账号密码；精确用于来源检查和账号回调。不设时手机账号登录未就绪，独立网关拒绝启动。 | `gateway/mobile_browser.py`、`web/mobile_server.py`、`web/routers/account_access.py` |
| `VORTOONE_MOBILE_STATE_ROOT` | — | 独立手机网关必填的绝对状态根目录，必须与进程当前工作目录一致。读取原助手资料、主聊天登记和目标，不启动执行内核。 | `web/mobile_server.py` |
| `VORTOONE_MOBILE_RELEASE` | `dev` | 独立网关发布标识，限定小写字母、数字、点、下划线与连字符，用于健康检查核对；标识本身不证明源码、部署或验收完成。 | `web/mobile_server.py` |
| `VORTOONE_MOBILE_WRITES` | 关 | 设为 `1` 才开放原生 App 的写入（绑定钥匙、随手记、批准 / 拒绝 Codex 动作、撤销）。每个写请求还要设备签名，批准只认需要生物识别的钥匙。写入走公网 HTTPS 入口时，第一台手机之后的新手机钥匙要在 Desktop 上批准（ADR-011 修订）。 | `web/routers/mobile_owner.py` |
| `VORTOONE_MEMBER_PHONES` | 关 | 设为 `1` 才让成员在自己的 Desktop 上添加手机（开放配对窗口、显示二维码，ADR-033）；还要 `VORTOONE_MOBILE_PUBLIC_ORIGIN` 配好。手机 App 支持成员登录、手机入口放行成员路由之后再打开。没打开时成员仍能看到、移除已登记的手机。 | `web/app_member_devices.py` |
| `VORTOONE_APP_RELAY_TOKEN` | — | 手机 App 对话的本机转发令牌（ADR-012）。常驻助理与手机网关**设同一个值**；助理上的 `/api/assistant/app-relay/*` 只认它、只收回环来源，不收主 API 令牌，它也进不了别的接口。不设 = 手机对话未开通。 | `web/routers/app_relay.py`、`gateway/app_relay_client.py` |
| `VORTOONE_APP_RELAY_URL` | — | 手机网关转发对话到常驻助理的地址，只接受回环 `http://127.0.0.1:<端口>` / `http://localhost:<端口>`（令牌不会被错发到别的机器）。只在手机网关上设。 | `gateway/app_relay_client.py` |
| `VORTOONE_APNS_KEY_FILE` | — | APNs 认证私钥（.p8）的路径。与下面三项都设了才给主人的 App 推送；只从文件读、不缓存私钥、不进日志。 | `gateway/mobile_push.py` |
| `VORTOONE_APNS_KEY_ID` | — | 这把 APNs 私钥的 Key ID。 | `gateway/mobile_push.py` |
| `VORTOONE_APNS_TEAM_ID` | — | Apple 开发者团队 ID。 | `gateway/mobile_push.py` |
| `VORTOONE_APNS_TOPIC` | — | 手机 App 的 bundle id（APNs topic）。 | `gateway/mobile_push.py` |

## 模型与上下文

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_PROVIDER_<NAME>_BASE` / `_KEY` | — | 登记一个 OpenAI 兼容供应商 `<name>`（小写），之后可以用 `供应商:模型` 点名。想登记几家就设几组。 | `llm/providers.py` |
| `VORTOONE_PROVIDER_CRED_<ID>_BASE` / `_KEY` | — | 不用手设：所有者在新版界面「AI 密钥」里加的端点，服务启动和每次改动时写进进程环境（`custom:<密钥>:<模型>` 走它）；子进程照样剥掉 `_KEY`。 | `web/app_credentials.py` |
| `VORTOONE_MODEL_ROLES` | — | 按角色指定模型，如 `review=provider:model`。工作台内置助理可指定 `workbench=company:model`，其中 `company` 需登记为供应商并符合工作台允许列表。未指定角色时使用默认端点（`default`）。强制网关模式禁止无法核实模型来源的外部 CLI。 | `llm/providers.py`、`workflow/workbench_space/builtin.py` |
| `VORTOONE_DECISIONS_MODE` | 关 | 设 `shadow` 打开决策模型的影子运行（还要在 `VORTOONE_MODEL_ROLES` 里登记 `decide` 角色，或在 VortoOne「AI 密钥」里存了 OpenAI Decisions 密钥）：模型照常判断，实际仍按规则，对比写进 `logs/decision_shadow.jsonl`。其余值一律关闭。见 ADR-032。 | `llm/decisions.py` |
| `VORTOONE_DECISIONS_DAILY` | `50` | 影子运行每天最多问决策模型几次，到了就只用规则。 | `scheduling/decision_shadow.py` |
| `VORTOONE_MODEL_CONTEXT_WINDOW` | 按模型目录 | 全局覆盖模型的上下文窗口（token）。 | `llm/client.py` |
| `VORTOONE_MODEL_CONTEXT_WINDOWS` | — | 按模型名前缀分别指定窗口，优先于全局值。 | `llm/client.py` |
| `VORTOONE_CONTEXT_WINDOW_FRACTION` | `0.5` | 自适应历史预算取窗口的比例。 | `agents/agent_loop.py` |
| `VORTOONE_CONTEXT_BUDGET_CAP` | `200000` | 自适应历史预算的绝对上限。 | `agents/agent_loop.py` |
| `VORTOONE_MAX_CONTEXT_TOKENS` | — | 精确钉死历史预算，完全关掉自适应（优先级最高）。 | `agents/agent_loop.py` |
| `VORTOONE_CONTEXT_POLICY` | `auto` | 上下文策略：`auto` 按模式选择，或固定为 `compact` / `balanced` / `preserve`。 | `agents/agent_loop.py` |
| `VORTOONE_COMPACT` | 开 | 设 `0` 关闭摘要式压缩，退回纯锚点裁剪。 | `agents/agent_loop.py` |
| `VORTOONE_NATIVE_TOOLS` | 开 | 默认走原生 function-calling，不支持时自动回退。设 `0` 强制用提示式协议。 | `agents/agent_loop.py`、`gateway/canary.py` |
| `VORTOONE_STREAM_USAGE` | 按端点 | 流式响应里请求 usage。服务明确支持时开启。 | `llm/client.py` |
| `VORTOONE_VISION_MODEL` | `mimo-v2.5` | 看图委派用的模型。 | `llm/client.py` |
| `VORTOONE_MODEL_PRICES` | — | 每百万 token 的运行方单价（JSON）。不设则费用保持未知。 | `llm/observations.py` |
| `VORTOONE_COST_BUDGET` | — | 总费用预算，超限告警（去重）。 | `models/cost.py` |
| `VORTOONE_USAGE_DIR` | `~/.vortoone/usage` | 每日用量台账目录（同机多进程共用，写时加锁）。 | `llm/usage_ledger.py` |
| `VORTOONE_DAILY_TOKEN_LIMIT` | 不限 | 全局每日总 token 硬上限（覆盖所有者与后台任务，无单价也生效；设为 `0` 立即拦截）。 | `llm/spending_cap.py` |
| `VORTOONE_DAILY_USD_LIMIT` | 不限 | 全局每日美元费用硬上限（按已配置单价折算，本机回环免费模型不触发；设为 `0` 立即拦截）。 | `llm/spending_cap.py` |
| `VORTOONE_MONTHLY_USD_LIMIT` | 不限 | 全局自然月美元费用硬上限（本月 1 日至今，本机回环免费模型不触发；设为 `0` 立即拦截）。 | `llm/spending_cap.py` |
| `VORTOONE_BG_DAILY_TOKEN_LIMIT` | 不限 | 后台/自动任务每日 token 独立硬上限（触顶仅熔断后台调用，保留交互对话排障）。 | `llm/spending_cap.py` |
| `VORTOONE_BG_DAILY_USD_LIMIT` | 不限 | 后台/自动任务每日美元费用独立硬上限（触顶仅熔断后台调用，本机回环模型不触发）。 | `llm/spending_cap.py` |
| `VORTOONE_LLM_FALLBACK_URL` | — | 备用 OpenAI 兼容模型中转端点地址（http/https）。主端点出现连接失败、超时或 429/5xx 时自动切至备用；不设则关闭。 | `llm/failover.py` |
| `VORTOONE_LLM_FALLBACK_KEY` | 同主密钥 | 备用模型端点 API Key（沙箱子进程自动剥离；本机回环端点可省略）。 | `llm/failover.py`、`sandbox/policy.py` |
| `VORTOONE_LLM_FALLBACK_MODEL` | 同请求模型 | 切至备用端点时覆盖使用的模型名（主备模型名不同时设置）。 | `llm/failover.py` |
| `VORTOONE_LLM_FAILOVER_THRESHOLD` | `3` | 主端点连续发生可切换故障多少次后打开熔断器直接走备用（下限 1）。 | `llm/failover.py` |
| `VORTOONE_LLM_FAILOVER_COOLDOWN_SEC` | `300` | 熔断打开后停留在备用端点的冷却秒数（下限 5），到期后重新探测主端点。 | `llm/failover.py` |

## Agent 循环与工具限额

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_MAX_STEPS` | `16` | 单段工具调用步数上限（与模式解耦，默认 16 步；调用方显式传入 `max_steps` 时优先）。 | `agents/agent_loop.py` |
| `VORTOONE_BUILD_MAX_STEPS` | 同 `VORTOONE_MAX_STEPS`（默认 `16`） | 可选覆盖 build 段步数上限；到段尾按 `VORTOONE_BUILD_AUTO_CONTINUES` 自动续跑。 | `agents/agent_loop.py` |
| `VORTOONE_BUILD_AUTO_CONTINUES` | `3` | build 模式到步数上限后自动续跑的次数。 | `agents/agent_loop.py` |
| `VORTOONE_MAX_WEB_TOOL_CALLS` | `12` | 单回合联网检索次数上限，到限后收尾。 | `agents/agent_loop.py` |
| `VORTOONE_MAX_TOOL_RESULT` | `4000` | 单个工具结果回灌给模型的字符上限。 | `agents/tools/_common.py` |
| `VORTOONE_MAX_READ_FILE` | `6000` | `read_file` 整文件读取的字符上限。 | `agents/tools/_common.py` |
| `VORTOONE_MAX_IMAGE_BYTES` | 5 MiB | `read_file` 读图的大小上限。 | `agents/tools/_common.py`、`agents/tools/files.py` |
| `VORTOONE_ARTIFACT_MAX_BYTES` | 16 MiB | 发布制品的大小上限。 | `agents/tools/artifacts.py` |
| `VORTOONE_AUTO_RECALL` | 开 | 回合开始时自动召回相关长期记忆。设 `0` 关闭。 | `gateway/agent_session.py` |
| `VORTOONE_TURN_DIGEST` | 开 | 回合结束后在后台写工作记录摘要（助理动态用）。设 `0` 关闭。 | `gateway/turn_digest.py` |
| `VORTOONE_SEARCH_BACKEND` | 自动 | 固定网页搜索后端：`ddg` 或 `bing`。 | `agents/web_search.py` |

## 隔离开发流水线与外部执行者

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_TEST_TIMEOUT` | `1200` | worktree 里跑测试的超时（秒）。 | `agents/worktree.py` |
| `VORTOONE_TEST_WORKERS` | — | 给 pytest 加 xdist 并行，如 `auto` 或 `4`。 | `agents/worktree.py` |
| `VORTOONE_BG_TASKS` | `2` | 后台任务池的并发上限。 | `workflow/tasks/tasks.py` |
| `VORTOONE_EXTERNAL_WORKER_TIMEOUT` | `1800` | 外部执行者单次运行的超时（秒）。 | `agents/external_workers.py` |
| `VORTOONE_CODEX_BIN` / `VORTOONE_CLAUDE_BIN` | 走 `PATH` | 外部 CLI 的路径。 | `agents/external_workers.py` |
| `VORTOONE_CODEX_SESSION_CONTROL` | 关 | 设 `1` 后允许通过本机所有者认证启用受管 Codex 会话及实时操作。关闭后保留已登记的历史和回执。 | `workflow/staff/codex_session_state.py` |
| `VORTOONE_CODEX_SESSION_PROJECTS` | 关 | 与 `VORTOONE_CODEX_SESSION_CONTROL=1` 同时开启时，允许受管会话写入明确授权的项目副本。 | `workflow/staff/codex_managed.py` |
| `VORTOONE_CODEX_EXTERNAL_READ` | 开 | 本机历史入口仍须由本人明确连接。设 `0` 停止发现、读取和外部控制。 | `workflow/staff/codex_external_catalog.py` |
| `VORTOONE_CODEX_EXTERNAL_SOCKET` | — | 本机用户明确启用的 Codex App Server Unix socket 绝对路径。父目录和 socket 必须归本人所有且权限仅本人可用，用于共享正在运行的原生轮次。 | `workflow/staff/codex_external_shared.py` |
| `VORTOONE_WORKER_HOME` | — | 常驻模式下外部 CLI 登录用的专用 HOME 目录；开发 agent 的外部框架（OpenCode、DeepSeek Harness）的 HOME 在 `<它>/<框架>`，可执行文件优先找 `<它>/bin`，临时工作目录在 `<它>/runs`。 | `agents/external_workers.py`、`agents/team_engines.py`、`cli.py` |
| `VORTOONE_RELAY_BASE` / `VORTOONE_RELAY_KEY` | — | 不由主人设置：VortoOne 起 OpenCode 时写进子进程环境，取自默认模型配置的端点与令牌；注入给 OpenCode 的配置只以 `{env:…}` 引用它们。 | `agents/team_engines.py` |

## 浏览器、桌面控制

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_ENABLE_BROWSER_CONTROL` | 关 | 网站连接、人工登录接管与桌面/手机网页工具。只在 Desktop 托管的 Web 会话生效，IM、CLI 和无人值守一律不给；非原生手机 App。详见 [网站连接](WEBSITE_CONNECTIONS.md)。 | `agents/tools/browser.py` |
| `VORTOONE_AGENT_BROWSER` | 关 | 设为 `1` 时，派给 agent 的事可以在**服务器本机**用一个独立的无头浏览器（没有 `DISPLAY` 时无头运行，要找得到 Chromium，`VORTOONE_BROWSER_PATH` 可指定）。只给所有者发起的事（私聊、所有者派的活），成员发起的、频道里的、例行工作都不给。看网页、普通链接和展开的点击、滚动不用确认；输入、表单里的、提交购买删除这类按钮每次确认。邮箱网页版和云控制台只读，银行支付、账号与密码管理一律拒绝。临时配置目录用完就删，不登录、不登记网站。 | `agents/tools/server_browser.py` |
| `VORTOONE_AGENT_BROWSER_INTRANET` | 空 | 服务器上的 agent 浏览器可以访问的内网主机，逗号分隔（主机名或 IP，端口不限）。其它内网地址照旧拒绝；名单放不开银行支付、账号与密码管理。 | `agents/tools/server_browser.py` |
| `VORTOONE_BROWSER_PATH` | 自动查找 | 本机 Chromium 系浏览器的路径。 | `browser/cdp.py` |
| `VORTOONE_BROWSER_BLOCKED_DOMAINS` | — | 追加禁止操作的域名（逗号分隔）。只能追加，不能删减内置名单。 | `agents/tools/browser.py` |
| `VORTOONE_ENABLE_ANDROID_CONTROL` | 关 | 实验 Android 插件，只在有人确认的 Desktop local Project 会话装配；读取原生界面和确认点按，不创建会话或安装应用。见 [Android 插件](ANDROID_SESSION_PLUGIN.md)。 | `agents/tools/android.py` |
| `VORTOONE_ANDROID_SESSION_FILE` | — | 工作区外、本人所有的私有宿主 JSON，绑定一个已启动本机 Appium 会话、设备、应用、工作区与代次。 | `devices/android.py` |
| `VORTOONE_ENABLE_DESKTOP_CONTROL` | 关 | 允许控制一台桌面机器。只在有人值守的 Web/Desktop 项目会话里可用，见 `docs/DESKTOP_CONTROL.md`。 | `agents/tools/desktop.py` |
| `VORTOONE_DESKTOP_TARGET` | — | 被控桌面：`local` 或 `ssh:<user>@<host>`。 | `agents/tools/desktop.py`、`computer/status.py` |
| `VORTOONE_DESKTOP_APPS` | — | 被控桌面上允许启动的应用（逗号分隔）。 | `agents/tools/desktop.py` |
| `VORTOONE_DESKTOP_DISPLAY` | `:0` | 被控桌面的显示号。 | `agents/tools/desktop.py` |

## IM（Telegram / 钉钉）与通知

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_IM` | — | 在服务进程内启动的 IM 渠道：`telegram` 或 `dingtalk`。 | `web/server.py`、`gateway/runtime.py` 等 |
| `VORTOONE_IM_BINDINGS_FILE` | — | 显式启用 Project 的 N 入口只读托管，值为项目外宿主 JSON 的绝对路径。bot 定义、账号绑定、主通知入口和 IM 模型槽分开；不能与非空 `VORTOONE_IM` 同用。配置与未覆盖门禁见 [N 入口托管](IM_MULTI_HOST.md)。 | `gateway/runtime.py`、`gateway/im_host.py` |
| `VORTOONE_IM_ROLE` | `interactive` | `interactive` 接收并执行消息；`notify` 只推送。 | `gateway/im_service.py` |
| `VORTOONE_IM_CONVERSATION` | `primary` | 单入口路径中，`isolated` 独立保存聊天与人设，不合入主聊天、不接主通知/跨 bot 审批；要求稳定账号身份，不能与 `notify` 同用。N 托管另由显式绑定配置控制。 | `gateway/im_service.py`、`cli.py` |
| `VORTOONE_IM_POLICY` | `standard` | `research_read` 为项目只读研究：仅 `read_file/list_files/grep`，无写入、命令、联网、MCP 或委派；必须显式配置 Project scope、isolated、interactive，只允许配对主人。独立策略历史不导入原普通会话。不是同 runtime 多桥开关。 | `gateway/im_service.py`、`cli.py`、`agents/research_read.py` |
| `VORTOONE_IM_ALLOW_FROM` | — | 允许对话的发送者 ID 白名单（逗号分隔，所有渠道通用）。 | `gateway/im_service.py`、`gateway/roster.py` 等 |
| `VORTOONE_TG_ALLOW_FROM` / `VORTOONE_DD_ALLOW_FROM` | — | 按渠道单独设的白名单。 | `gateway/roster.py`、`gateway/im_service.py` |
| `VORTOONE_TG_TOKEN` | — | Telegram 机器人令牌。 | `gateway/im_service.py` 等 |
| `VORTOONE_TG_OWNER_ID` | — | Telegram 主人 ID。新部署可以不设，走配对。 | `gateway/im_service.py`、`gateway/roster.py` |
| `VORTOONE_TG_BOT_USERNAME` | 自动解析 | 机器人用户名，用于识别群聊里的 @。解析不出来时群消息一律不响应。 | `gateway/im_service.py` |
| `VORTOONE_DD_CLIENT_ID` / `VORTOONE_DD_CLIENT_SECRET` | — | 钉钉应用凭据。 | `gateway/im_service.py` 等 |
| `VORTOONE_DD_OWNER_ID` | — | 钉钉主人的 staffId。 | `gateway/im_service.py`、`gateway/roster.py` |
| `VORTOONE_DD_CARD_TEMPLATE_ID` | — | 钉钉互动卡片模板 ID（含 `.schema` 后缀）。不设则用文本消息。 | `im/dingtalk_card.py` |
| `VORTOONE_DD_WS_HEARTBEAT` | 关 | 钉钉长连接的应用层心跳间隔（秒），如 `30`。 | `im/dingtalk.py` |
| `VORTOONE_IM_HEARTBEAT_EVERY` | `150` | 后台任务「还活着」心跳的间隔（秒），0 或负数关闭。 | `im/bridge.py` |
| `VORTOONE_IM_HELLO_QUIET_MIN` | `30` | 距上次打过招呼不足这么多分钟就不再打招呼。 | `im/bridge.py` |
| `VORTOONE_IM_LOCK_DIR` | `~/.vortoone/channel-locks` | 同一机器人只允许一个进程接管的锁文件目录。 | `gateway/process_lease.py` |
| `VORTOONE_OWNER_NOTIFY_URL` | — | 本进程不持有 IM 桥时，把通知交给同机哪个服务转发。 | `gateway/im_runtime.py`、`scheduling/assistant_watch.py` |
| `VORTOONE_QUIET_HOURS` | — | 手机通知的安静时段，如 `23:00-08:00`。时段内只记台账，结束后合并成一条推送。 | `scheduling/notices.py` |
| `VORTOONE_NOTICE_DEDUP_MIN` | `60` | 同一来源、同样内容多少分钟内只推一次手机。0 关闭去重。 | `scheduling/notices.py` |

## 常驻助理、定时与值班

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_CRON` | 关 | 启动定时作业调度循环。 | `gateway/runtime.py`、`agents/tools/cron.py` 等 |
| `VORTOONE_CRON_TOKEN_BUDGET` | 不封顶 | 定时作业的默认 token 预算（作业自己的 `budget` 优先）。 | `scheduling/cron.py` |
| `VORTOONE_CRON_FAIL_ESCALATE` | `3` | 连续失败多少次升级告警，0 关闭。 | `scheduling/cron.py` |
| `VORTOONE_HEARTBEAT` | 关 | 启动值班巡视（heartbeat）。 | `gateway/runtime.py`、`scheduling/scheduler.py` 等 |
| `VORTOONE_HEARTBEAT_EVERY` | `30m` | 值班巡视的间隔。 | `scheduling/heartbeat.py`、`scheduling/assistant_watch.py` |
| `VORTOONE_HEARTBEAT_HOURS` | 不限 | 值班的活跃时段，如 `9-23`。 | `scheduling/heartbeat.py` |
| `VORTOONE_HEARTBEAT_CHECKLIST` | `.vortoone/HEARTBEAT.md` | 值班检查单文件。 | `scheduling/heartbeat.py` |
| `VORTOONE_HEARTBEAT_MODEL` | 默认模型 | 值班巡视用的模型。 | `scheduling/heartbeat.py` |
| `VORTOONE_ASSISTANT_REPORT_TIMES` | `09:00,21:00` | 助理早报、晚报的时间。 | `scheduling/assistant_watch.py` |
| `VORTOONE_ASSISTANT_NEWS_ROOT` | — | 早报末尾附新闻：指向一个有信号采集产出的项目目录。 | `scheduling/assistant_watch.py` |
| `VORTOONE_SELF_HEAL` | 开 | 环境预检发现可自愈问题时自动处置。设 `0` 关闭。 | `scheduling/remediation.py` |

## 中转站巡检

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_RELAY_URL` | 项目默认中转 | 巡检的 OpenAI 兼容中转地址。 | `scheduling/relay_duty.py` |
| `VORTOONE_RELAY_SK` | — | 用户 key，用于端到端检查鉴权链路。 | `scheduling/relay_duty.py` |
| `VORTOONE_RELAY_ADMIN_TOKEN` | — | 管理 token，用于读取渠道状态和当日消耗。 | `scheduling/relay_duty.py` |
| `VORTOONE_RELAY_DAILY_QUOTA_LIMIT` | — | 当日消耗的告警阈值。 | `scheduling/relay_duty.py` |
| `VORTOONE_RELAY_DEPLOY_SOURCE` | `relay-deploy` | 部署后向常驻助理报到时用的来源名。 | `scheduling/relay_duty.py` |

## 插件

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_CALENDAR_REMIND_MINUTES` | `15` | 日程开始前多少分钟提醒，0 关闭，最多 120。 | `plugins/calendar_ics.py` |
| `VORTOONE_MAIL_NOTIFY` | 开 | 新邮件推送。设 `0` 关闭。 | `plugins/mail.py` |

## Web 与 CLI

| 变量 | 默认 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_SERVE_URL` | `http://127.0.0.1:8080` | CLI 连接的服务地址（`vc attach`、`vc doctor` 等）。 | `cli.py`、`gateway/doctor.py` |
| `VORTOONE_WEB_BASE` | `http://127.0.0.1:8080` | 拼制品可点链接用的地址。 | `agents/tools/artifacts.py` |
| `VORTOONE_WEB_MCP` | 关 | 网页会话首回合自动连 MCP（opt-in）。 | `web/routers/realtime.py` |
| `VORTOONE_JSON_LOGS` | 关 | 控制台输出 JSON 结构化日志。 | `cli.py` |
| `VORTOONE_LOG_FILE` | — | 结构化日志落盘路径。 | `cli.py` |
| `VORTOONE_PYTHON` | 自动 | 派生 Python 子进程时用的解释器。 | `utils/python_exe.py` |

## 存储位置覆盖

默认都在用户目录下。主要给测试和多实例隔离用。

| 变量 | 作用 | 读取位置 |
| --- | --- | --- |
| `VORTOONE_HOOK_TRUST_STORE` | 项目 Hook 信任记录文件（刻意放在仓库外，项目不能自己声明被信任）。 | `hooks/trust.py` |
| `VORTOONE_HOOK_ISSUE_STORE` | Hook 问题记录文件。 | `workflow/workbench/hook_issues.py` |
| `VORTOONE_CHANGE_SOURCE_STORE` | 变更来源记录文件。 | `workflow/review/change_sources.py` |
| `VORTOONE_RESIDENT_PROJECTS` | 常驻电脑的项目登记表文件。 | `workflow/workbench/resident_projects.py` |
| `VORTOONE_STATE_DIR_MIGRATION` | 设 `off` 时不把旧状态目录（`.vortocode`、Application Support/VortoCode 等）搬到新名字，只认位置：新目录在用新的，没搬就用旧的。默认会搬（ADR-018 批次 C）；测试套件默认关掉。 | `utils/state_dir.py` |
| `VORTOONE_MAX_RUN_FILES` | 控制台运行记录保留条数（默认 200；0、负数或非法值按默认处理，不会清空）。 | `workflow/workbench/runs.py` |
| `VORTOONE_AUDIT_RETENTION_MONTHS` | 审计日志按月归档的保留月数（默认 `6`，6～84，低于 6 按 6 算；所有者在 Desktop 审计页设过的优先，见 `docs/AUDIT_EXPORT_RETENTION.md`；超期归档文件在下次轮转时自动清理）。 | `gateway/audit.py` |
| `VORTOONE_BACKUP_S3_ENDPOINT` / `VORTOONE_BACKUP_S3_BUCKET` / `VORTOONE_BACKUP_S3_REGION` | 异地备份的 S3 兼容存储（默认不开，三项和下面的密钥、公钥都配了才开；见 `docs/OFFSITE_BACKUP.md`）。 | `utils/s3_client.py` |
| `VORTOONE_BACKUP_S3_ACCESS_KEY_ID` / `VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY` | 异地备份存储的访问密钥；不传给子进程。 | `utils/s3_client.py` |
| `VORTOONE_BACKUP_PUBLIC_KEY` | 所有者的备份公钥（`vortoone-runtime offsite-keygen` 生成；私钥不放服务器）。 | `workflow/offsite_backup.py` |
| `VORTOONE_BACKUP_S3_PATH_STYLE` / `VORTOONE_BACKUP_S3_ALLOW_HTTP` / `VORTOONE_BACKUP_S3_PREFIX` | 路径风格（MinIO）、放行内网 http、存储里的目录（默认 `vortoone-backups/`）。 | `utils/s3_client.py` |
| `VORTOONE_BACKUP_KEEP` / `VORTOONE_BACKUP_HOUR` / `VORTOONE_BACKUP_OFFSITE` | 存储里留几份（默认 30）、每天本机时间几点后备份（默认 3）、`off` 暂停。 | `workflow/offsite_backup.py` |
| `VORTOONE_MASTER_KEY_FILE` | 凭据加密的主密钥文件（家目录外；安装脚本默认 `<安装目录>/master.key`，Docker 默认 `/data/master.key`，第一次启动时生成）。没配就不加密（开发、测试）。见 `docs/CREDENTIAL_ENCRYPTION.md`。不传给子进程。 | `utils/secret_box.py` |
| `VORTOONE_MASTER_KEY` | 主密钥本身（32 字节 base64），给从系统钥匙串里取钥匙的宿主用；设了就不读钥匙文件。不传给子进程。 | `utils/secret_box.py` |
| `VORTOONE_AUDIT_MAX_BYTES` | 活跃 `audit.log` 单文件大小上限（默认 20 MiB，下限 4096 字节；达到后立即归档到 `.vortoone/audit-archive/`）。 | `gateway/audit.py` |

## Mobile Gateway v2 与统一登录薄平台（ADR-036）

| 变量 | 作用 | 读取位置 |
| --- | --- | --- |
| `VORTOONE_PLATFORM_ISSUER` | 统一登录平台签发方 URL（默认回落 `VORTOONE_ACCOUNT_URL`，如 `https://account.vortotech.com`）；核验平台短期断言 `iss` 时使用。 | `gateway/mobile_v2_sessions.py`、`gateway/platform_client.py`、`web/routers/mobile_v2.py` |
| `VORTOONE_PLATFORM_URL` | 统一登录平台 API 根地址覆盖（未设置时回落 `VORTOONE_PLATFORM_ISSUER` 或 `VORTOONE_ACCOUNT_URL`），供 Home 侧心跳、成员目录、邀请码与密文推送中继调用。 | `gateway/platform_client.py` |
| `VORTOONE_PLATFORM_HOME_TOKEN` | 当前工作空间在统一登录平台注册后获得的专属凭据（`vth_...`），用于 Home 侧调用平台心跳、成员目录同步、统一邀请码与密文推送中继；未配置时仅运行本地自建模式。 | `gateway/platform_client.py` |
| `VORTOONE_PLATFORM_PUBLIC_KEY` | 统一登录平台用于签发短期断言的 Ed25519 / P-256 公钥（PEM 格式，推荐生产使用）。 | `gateway/mobile_v2_sessions.py`、`web/routers/mobile_v2.py` |
| `VORTOONE_PLATFORM_ASSERTION_SECRET` | 统一登录平台短期断言的对称 HS256 共享密钥（仅用于受控自建或测试环境）。 | `gateway/mobile_v2_sessions.py`、`web/routers/mobile_v2.py` |
| `VORTOONE_MOBILE_V2_EMAIL_LOGIN` | 是否允许 Mobile Gateway v2 的自建空间邮箱密码直连（默认 `1` 开启，设 `0` 关闭并仅接受平台断言或一次性码）。 | `web/routers/mobile_v2.py` |
| `VORTOONE_HOME_NAME` | 当前工作空间在 Mobile Gateway v2 发现接口中的默认展示名（未配置时回落账号归属登记名或 `VortoOne`）。 | `web/routers/mobile_v2.py` |

## 内部变量：由 Desktop、沙箱或父进程注入，不要手动设置

| 变量 | 谁设置 | 作用 | 读取位置 |
| --- | --- | --- | --- |
| `VORTOONE_SIDECAR_ALLOWED_ORIGINS` | 工作台 | 默认关闭跨域。以逗号分隔精确的 HTTPS 来源，仅回环主机（localhost、127.0.0.1、[::1]）可用 HTTP。不接受通配符。仅适用于 `/api/workbench/*` 和 `/api/health`，仍需通过接口鉴权。 | `web/server.py` |
| `VORTOONE_BRIDGE_MCP_URL` | 工作台 | 当前工作桌的回环 MCP 地址，供本机工具读取已拉取的上下文和暂存笔记。 | `workflow/workbench_space/bridge_mcp.py` |
| `VORTOONE_BRIDGE_MCP_TOKEN` | 工作台 | 仅限本工作桌的临时 Bearer 凭据。不得记录或转发给企业服务。 | `workflow/workbench_space/bridge_mcp.py` |
| `VORTOONE_BRIDGE_DESK_ID` | 工作台 | 当前回环 MCP 服务对应的工作桌编号。 | `workflow/workbench_space/bridge_mcp.py` |
| `VORTOONE_DESKTOP_SIDECAR` | Desktop | 标记 runtime 由 Desktop 托管，放开本机文件等 Desktop 专属能力。 | `web/routers/realtime.py`、`agents/tools/browser.py` 等 |
| `VORTOONE_WORKSPACE_SCOPE` | Desktop | 工作区范围：`general` / `scratch` / `project`（不设按 `project`）。 | `gateway/workspace_scope.py` |
| `VORTOONE_PUBLIC_URL` | 请求自己的地址 | 本服务对外的地址（如 `https://one.example.com`）。AI 应用接入的发现文档、授权地址和设置页显示的 `/mcp` 地址都由它给出。成员邀请也优先使用它提供的非回环 HTTPS 源（主机和可选端口）。没有可用配置时，用当前访问的地址。 | `web/routers/ai_apps.py`、`web/routers/app_api.py` |
| `VORTOONE_APP_UI_DIR` | Desktop | 新版界面构建产物的目录（含 `index.html`）。设了才由本服务把它当自己的网站提供；不设则页面与原来一样。 | `web/app_ui.py` |
| `VORTOONE_UPGRADE_FILE` | 安装命令 | 安装命令记下的升级结果（`<安装目录>/upgrade.json`）。服务启动时读一次，没报过的成功或退回写进通知。不设则不读。 | `scheduling/upgrade_notice.py` |
| `VORTOONE_BUNDLED_DESKTOP` | Desktop 内部 | 随包启动器设为 `1`，只在本机所有者窗口开放安装时创建的引导。 | `workflow/desktop_setup.py` |
| `VORTOONE_BUNDLED_DESKTOP_VERSION` | Desktop 内部 | 随包启动器传入桌面应用的版本。在随包模式下由 `/api/instance` 报告，单独安装的服务仍读取 Python 包版本。 | `web/routers/app_api.py` |
| `VORTOONE_DESKTOP_MODEL_SETTINGS_FILE` | Desktop 内部 | 随包启动器传入本机模型配置的绝对路径。后端用它读取已保存的模型和对应凭据。 | `llm/desktop_models.py` |
| `VORTOONE_CODEX_REPORT_TOKEN` | 已退役 | 旧 Codex 观察员的上报令牌（ADR-035 删除）。代码不再使用，但旧环境里可能还设着，所以仍从子进程环境里剥掉。 | `sandbox/policy.py` |
| `VORTOONE_SUPERVISOR_PID` | Desktop | 监护进程 pid；它退出时 runtime 随之退出，不留孤儿。 | `gateway/supervisor_watchdog.py` |
| `VORTOONE_MODEL_CONFIGURATION_REVISION` | Desktop | 不含凭据的模型配置版本。运行时就绪后回传启动回执；不代表模型服务可用或推理成功。 | `gateway/configuration_receipt.py` |
| `VORTOONE_CONFIGURATION_LAUNCH_ID` | Desktop | 每次启动独有的身份，与配置版本共同核对，防止旧进程响应被当作新进程的回执。 | `gateway/configuration_receipt.py` |
| `VORTOONE_MODEL_CHOICES` | Desktop | 默认服务上允许点名的模型列表。 | `llm/routing.py` |
| `VORTOONE_MODEL_CONTEXT_WINDOW_SOURCE` | Desktop | 窗口值的来源标记，供设置页显示。 | `llm/client.py` |
| `VORTOONE_IN_SANDBOX` | 隔离流水线 | 标记当前进程在 worktree 隔离测试里。 | `agents/worktree.py` |
