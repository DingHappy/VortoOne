# VortoOne 移动端

移动端已收敛为唯一的原生 iOS 工程：[mobile/ios](ios/README.md)。

## 已退役（2026-12-06）

- 旧版浏览器只读手机页（`mobile/src/`、`/mobile`、`/mobile/manage`、`/static/mobile/*`）已退役删除；桌面 Web（`frontend/apps/web`）本身具备完整的响应式窄屏布局，手机侧统一使用原生 iOS App。
- 配套的 `packages/mobile-client/` 与早期静态原型 `prototypes/mobile-assistant/` 一并退役删除。
- 原生登录回调（`/api/mobile/account/callback`）、手机网关（`src/web/mobile_server.py`）、主人接口（`/api/mobile/native/*`）与成员扫码收件箱接口（`/api/mobile/member/*`）继续保留并由 `mobile/ios` 使用。
