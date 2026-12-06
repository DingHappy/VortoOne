# VortoOne iPhone 原生版（0.3.25 · Mobile 2.0 / ADR-036）

同仓库 SwiftUI iOS 17+ 工程（XcodeGen 维护 `project.yml`），已按 [ADR-036](../../docs/MOBILE_PLATFORM_V2_ADR.md) 升级为 **Mobile Gateway v2 + 3-Tab 消息优先协作客户端**，所有者和团队成员共用同一套全功能体验，支持团队频道、真人私聊、每人私人助理、团队专员对话、线程、`@` 提及、表情回应、动态通知直达与 Face ID 硬件签名审批。

## 目录结构

- `Packages/MobileCore/Sources/MobileCore/`：
  - `WorkspaceModels.swift`：Mobile Gateway v2 全套领域模型、会话列表投影（`ConversationDirectory`）、`@` 提及解析（`MentionParser`）与实时帧解码（`V2RealtimeFrame`）。
  - `MobileV2API.swift`：`/api/mobile/v2/*` REST 与薄平台目录客户端，审批决断自动通过 `RequestSigner` 附加 P-256 硬件签名头。
  - `MobileV2Realtime.swift`：基于 `URLSessionWebSocketTask` 的 `/api/mobile/v2/ws` 实时流客户端（Bearer 鉴权 + 频道订阅 + 指数退避重连）。
  - `DesignTokens.swift` / `Copy.swift`：由 `python3 scripts/design_tokens.py` 生成。
- `VortoCodeMobile/V2/`：
  - `WorkspaceVault.swift`：多空间 Keychain 令牌与元数据管理。
  - `WorkspaceStore.swift`：统一协作状态中心、乐观发送与实时帧合流。
  - `V2Design.swift`：像素天空地平线、真人圆形头像 / AI 切角头像 / 频道徽标组件。
  - `Auth/AuthFlowView.swift`：一屏式极简登录 + 扫码加入 + 底部「连接到自建服务器」Sheet。
  - `V2RootShellView.swift`：3-Tab 原生壳（`消息` · `动态` · `我的`）。
  - `Messages/`：`MessagesTabView.swift`、`ConversationDetailView.swift`、`NewConversationSheet.swift`。
  - `Activity/ActivityTabView.swift`：等你处理（Face ID 审批 + 关注事项）与全部动态。
  - `Me/MeTabView.swift`：名片、空间切换、团队与 AI 名录、邀请链接、设备管理、安全钥匙与诊断。
- `VortoCodeMobile/DesignSystem/`：`DesignSystem.swift`、`MarkdownMessageView.swift`。
- `VortoCodeMobile/DeviceKeys.swift`：Secure Enclave P-256 `device` / `approval` / 推送解密三把钥匙（模拟器 Debug 退回软件钥匙，Release 强制硬件安全芯片）。

## 本地开发与验证命令

```bash
# 1. 校验设计令牌与生成文件一致
python3 scripts/design_tokens.py --check

# 2. 运行 Swift Package 单元测试（81 条）
swift test --package-path mobile/ios/Packages/MobileCore

# 3. 如有新增文件，重新生成 Xcode 工程
(cd mobile/ios && xcodegen generate)

# 4. 运行模拟器全量单测 + UI 测试
xcodebuild -project mobile/ios/VortoCodeMobile.xcodeproj \
  -scheme VortoCodeMobile \
  -destination 'platform=iOS Simulator,name=iPhone 18 Pro Max' \
  test

# 5. 验证真机 Release 编译（未签名）
xcodebuild -project mobile/ios/VortoCodeMobile.xcodeproj \
  -scheme VortoCodeMobile \
  -configuration Release \
  -destination 'generic/platform=iOS' \
  CODE_SIGNING_ALLOWED=NO build
```

> 注：APNs 远程加密推送、真机摄像头扫码、真实 Face ID 硬件签名与 TestFlight 分发仍需在签名真机构建上完成实机烟测。
