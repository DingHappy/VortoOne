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

## 4. 根目录旧 `desktop/`（v0.2）依赖清点与退役清单

根目录 `desktop/` 中约 6.2 万行旧 React（`desktop/src/`）与 1.6 万行旧 Rust（`desktop/src-tauri/src/`）已停止发版，但 0.3.x 打包链路仍复用其中的少量公共构建资产。清理旧目录前需按以下顺序解耦：

1. **迁移共享运行时与打包脚本**（目前仍被 `frontend/scripts/bundle-desktop-dev-portable.mjs` 与 `.github/workflows/desktop-dev-installers.yml` 引用）：
   - `desktop/runtime_entry.py`
   - `desktop/requirements-runtime.in` / `desktop/requirements-runtime.lock`
   - `desktop/scripts/build-sidecar.mjs`、`managed-python.mjs`、`oss-release.mjs`、`updater-release.mjs`
   - 建议迁至仓库根 `packaging/desktop-runtime/` 或 `frontend/scripts/runtime/`，并同步更新 `tests/unit/test_desktop_runtime_entry.py` 与 workflow paths。
2. **迁移图标与签名配置**：
   - `desktop/src-tauri/icons/*`（被 `frontend/apps/desktop-dev/src-tauri/tauri.conf.json` 与 `tauri.stable.conf.json` 引用）
   - macOS entitlements / notarization 脚本
3. **解除基线校验耦合**：
   - `frontend/scripts/prepare-desktop-dev.mjs` 已改用 `tauri.stable.conf.json` 输出展示版本号，但 `checkDevConfig` / `checkStableConfig`（及 `frontend/tests/desktop-dev.test.ts`）仍读取 `desktop/src-tauri/tauri.conf.json` 校验 `identifier` 与 `updater.pubkey`。待将已发布身份常量固化到 `desktop-dev-model.mjs` 后，即可完全移除对 `desktop/src-tauri/tauri.conf.json` 的引用。
4. **移除退役代码与旧 CI 关卡**：
   - 删除 `desktop/src/`、`desktop/src-tauri/` 及旧 `CI/desktop` 关卡（`ci-local.sh` 中的旧 `desktop` 段与 `.github/workflows/ci.yml` 对应 job）。

---

## 5. 后续可选收敛项（P2 工程健壮性）

- 拆分 `frontend/apps/desktop-dev/src-tauri/src/connector.rs`（当前 2,300+ 行），抽取公共原子私有写与窗口信任校验模块；
- 将 `gray_update.rs` / `stable_update.rs` 安装包下载从内存 `Vec<u8>` 改为流式落盘，降低大包峰值内存；
- 进一步收敛 `ConnectedComputerPairing` 与 `DevicesSection` 的列表视图，并在桌面端逐步统一 Windows/Linux 密钥存储（DPAPI / SecretService）。
