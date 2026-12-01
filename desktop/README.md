# VortoOne Desktop 共享运行时与发版工具

> **0.3.x 桌面端应用源码已统一收敛到 `frontend/`**：
> - 原生 Tauri 宿主：`frontend/apps/desktop-dev/src-tauri/`（正式版 `VortoOne` 与开发版 `VortoOne Dev` 共用同一宿主，按配置隔离通道）
> - React 桌面外壳窗口：`frontend/apps/desktop/`
> - Web 主界面与设计系统：`frontend/apps/web/` 与 `frontend/packages/ui/`
>
> 完整架构与通道说明见 [docs/DESKTOP_ARCHITECTURE.md](../docs/DESKTOP_ARCHITECTURE.md) 与 [frontend/DESKTOP_CHANNELS.md](../frontend/DESKTOP_CHANNELS.md)。

根目录 `desktop/` 原先的 v0.2 前端与 Tauri 壳已退役移除，目前**仅保留** 0.3.x 桌面端三平台打包链路复用的 Python 随包运行时与正式版发布辅助脚本：

## 目录内容

| 文件 | 用途 |
| --- | --- |
| `runtime_entry.py` | PyInstaller 冻结后的内置后端启动与能力自检入口（`desktop.runtime_entry`） |
| `local_resident_config.py` | 本机常驻服务目录、端口与回环地址准备逻辑（`desktop.local_resident_config`） |
| `requirements-runtime.in` / `requirements-runtime.lock` | 内置 Python sidecar 的精确依赖锁 |
| `managed-python-sources.json` | 各目标平台固定的 `python-build-standalone` 归档与 SHA-256 校验源 |
| `scripts/build-sidecar.mjs` | 构建 PyInstaller onedir sidecar 与第三方开源许可声明（产物输出到 gitignored 的 `desktop/target/`） |
| `scripts/sidecar-environment.mjs` / `scripts/managed-python.mjs` / `scripts/prepare-managed-python.mjs` | 校验并准备固定 CPython 归档与隔离构建虚拟环境 |
| `scripts/generate_third_party_notices.py` / `scripts/runtime-tree.mjs` / `scripts/env-names.mjs` | 第三方许可清单生成、目录树哈希/Mach-O 枚举、旧环境变量名兼容 |
| `scripts/release-commit.mjs` / `scripts/release-dmg.mjs` / `scripts/updater-release.mjs` / `scripts/oss-release.mjs` | 正式版提交检查、macOS DMG 公证、更新签名清单与三平台 OSS/GitHub 发布校验 |

## 常用验证命令

```sh
# 离线验证发版与更新清单脚本单测（无需 npm 依赖，与 CI desktop 关同口径）
node --test desktop/scripts/*.test.mjs

# 离线验证 Python 运行时入口与本地常驻配置单测
python3 -m pytest tests/unit/test_desktop_runtime_entry.py tests/unit/test_local_resident_config.py
```
