# VortoOne Desktop 架构现状与收敛路线（0.3.x）

> 本文档记录当前真正发版的 **0.3.x 桌面端** 架构边界、窗口与宿主契约，以及根目录历史 `desktop/`（v0.2）的依赖清点与退役清单。

---

## 1. 当前发版栈（单一事实来源）

0.3.x 正式版（`VortoOne` / `com.vorto.vortoone`）与开发版（`VortoOne Dev` / `com.vorto.vortoone.dev`）均由 `frontend/` 下的三层协作构成：

| 层级 | 目录 | 职责 |
| --- | --- | --- |
| **原生 Tauri 宿主** | `frontend/apps/desktop-dev/src-tauri/` | 管理随包 Python 后端生命周期、本机持久化数据、`LIVE` 主窗口导航边界、原生窗口（模型配置、连接的电脑、版本管理、灰度登记、更新进度）及签名自动更新 |
| **React 桌面外壳窗口** | `frontend/apps/desktop/` | 提供 `welcome`（首次引导/服务选择）与 `prefs`（偏好设置），通过 `app_info.capabilities` 按宿主真实能力渲染控件 |
| **Web 主界面** | `frontend/apps/web/` | 运行在 `LIVE` WebView 内的工作区主应用，消费 `@vortoone/ui` 设计系统与 `window.__vortooneDesktop` 外观/能力元数据 |
| **共享设计系统** | `frontend/packages/ui/src/styles/tokens.css` | 桌面端与 Web 端统一色板与尺寸标尺；原生静态 HTML 窗口通过 `frontend/apps/desktop-dev/native-theme.css` 与之对齐（使用 `@media (prefers-color-scheme: dark)` 兼容 macOS 13.0+） |

---

## 2. 窗口与宿主契约边界

### 2.1 `LIVE` 主窗口（`http://127.0.0.1:<port>` 或远程家地址）

- **能力最小化**：仅授予 `core:window:allow-start-dragging` 与 `core:window:allow-internal-toggle-maximize`（见 `main.rs::live_window_capability_for`），不暴露任何自定义宿主命令给远程页面。
- **导航与新窗口边界**：
  - 同源普通页面在 `LIVE` 原地导航；
  - `/desktop/sign-in` 外部 OAuth 登录跳转由宿主拦截并转交系统浏览器，原 `LIVE` 窗口保持活跃完成 PKCE `verifier` 轮询；`/desktop/signed-in` 自动将 `LIVE` 拉回前台；
  - `target="_blank"` 外部链接（`https`/`http`/`mailto`/`tel`）经 `on_new_window` 转交系统浏览器；同源原生触发路径拒绝在新窗口触发；
  - macOS 全屏状态通过 `WindowEvent::Resized` + `PageLoadEvent::Finished` 同步到 `html[data-fullscreen]`。
- **受控原生入口**：`LIVE` 仅允许从受信任页面路径触发本机模型配置（`/onboarding`、`/org/<id>/home`、`/org/<id>/settings/usage`）、本机更新检查（`/org/<id>/settings/about`）以及 macOS Codex/OpenCode 交接。

### 2.2 打包静态壳窗口（`tauri://localhost` / `http://tauri.localhost`）

- 严格校验 `packaged_url`（禁止端口、`user:pass@`、非打包 scheme）与窗口 `label` + 精确路径（无 query/fragment）：
  - `welcome` / `prefs` → `shell.rs`（通过 `app_info.capabilities` 显式声明宿主能力，前端不再渲染无后端支撑的假开关）；
  - `model-settings` → `model_settings.rs`（读写 `model.env` 已异步化，不阻塞 IPC 线程）；
  - `computers` → `connector.rs` + `connector_secrets.rs`（按当前 App `identifier` 隔离 Stable / Dev 通道钥匙串与私密文件）；
  - `versions` / `gray-enrollment` / `update-progress` → `stable_update.rs` / `gray_update.rs` / `deb_update.rs`。

---

## 3. 本地与 CI 门禁

- **本地门禁**：`./scripts/ci-local.sh`（及 `./scripts/ci-local.sh changed`）已涵盖 `frontend/` 类型检查、`npm test`（含 `apps/desktop-dev/computers.test.mjs` 与 `tests/desktop-shell-p0.test.ts`）以及 `desktop-dev` 离线 `cargo test`；提供 `SKIP_FRONTEND=1` 逃生口。
- **GitHub Actions**：`.github/workflows/frontend.yml` 的 `desktop-dev` 任务在 `macos-latest`、`ubuntu-24.04`、`windows-2025` 三平台矩阵上运行 `prepare-desktop-dev.mjs` 与 `cargo test --locked`。

---

## 4. 根目录 `desktop/` 瘦身与历史 v0.2 退役结果

根目录原先约 8 万行的旧版 v0.2 Desktop 源码（`desktop/src/`、`desktop/src-tauri/`、`desktop/qa/` 及旧 Vite/Vitest/npm 工程）已全部退役删除，桌面端应用源码彻底收敛至 `frontend/`。

当前根目录 `desktop/` 仅保留 0.3.x 三平台打包与发布链路复用的共享运行时资产：

1. **随包 Python 运行时**：`desktop/runtime_entry.py`、`desktop/local_resident_config.py`、`desktop/requirements-runtime.{in,lock}`、`desktop/managed-python-sources.json`。
2. **Sidecar 构建与发版辅助脚本**：`desktop/scripts/{build-sidecar,sidecar-environment,managed-python,prepare-managed-python,runtime-tree,env-names,release-commit,release-dmg,updater-release,oss-release}.mjs` 与 `generate_third_party_notices.py`；构建中间产物与成品统一输出到 gitignored 的 `desktop/target/`，不再触碰任何旧 `src-tauri/` 目录。
3. **CI 与本地门禁对齐**：`.github/workflows/ci.yml` 的 `desktop` 必需检查与 `./scripts/ci-local.sh` 的 `desktop` 段已改为运行零依赖的离线 `node --test desktop/scripts/*.test.mjs`；`scripts/design_tokens.py` 与 `tests/unit/test_design_tokens.py` 聚焦于 `design/*.json → mobile/ios/.../MobileCore/{DesignTokens,Copy}.swift`。
4. **已解耦至 `frontend/apps/desktop-dev/src-tauri/` 的原生资产**：应用图标、`SidecarEntitlements.plist`，以及固化于 `frontend/scripts/desktop-dev-model.mjs::PUBLISHED_STABLE_CHANNEL` 的正式版身份与更新信任根。

---

## 5. 已落地的工程健壮性加固（0.3.x）

- **跨平台密钥隔离**：`connector_secrets.rs` 按 App `identifier` 隔离 Stable / Dev 通道钥匙串与私密文件，并在 Windows 侧采用 DPAPI 当前用户加密存储与 NTFS 安全文件名；
- **并发与锁安全**：消除 `connector.rs` 持锁路径的 `.unwrap()` panic 风险，并将 `model_settings` 读写与 `gray_update_status` 异步化（`spawn_blocking`）；
- **统一打包窗口信任边界**：将 5 个模块的重复 origin 校验收敛到 `main.rs::packaged_page`，所有打包静态窗口通过统一入口校验 scheme、host 与精确路径；
- **后续可选演进**：若 `connector.rs` 继续增长可按配对/传输/任务子域进一步拆模块；`tauri-plugin-updater` 若上游支持流式文件安装 API，可将下载缓冲从 `Vec<u8>` 切换为落盘流式校验。
