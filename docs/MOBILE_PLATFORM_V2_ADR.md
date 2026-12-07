# 统一登录薄平台与移动端 2.0（ADR-036）

日期：2026-12-06。**状态：已确认**（主人已批准完整方案 `mobile_platform_redesign_proposal.md` 的 5 项核心决策）。

本 ADR 正式修订并替代 [ADR-034](IPHONE_APP_API_ADR.md)（B 方案「仅缩到主助理单聊与审批」）和 [ADR-033](MEMBER_PHONE_PUSH.md) 的 M2 限制（「成员手机仅只读收件箱」）。公网边界（ADR-009 / ADR-011 修订：公网只到不执行的手机网关）与「家」的隐私底线（[HOME_AND_MEMBERS_DESIGN.md](HOME_AND_MEMBERS_DESIGN.md) H3 / H5：资料只留在各自的「家」，不做多租户大池子）**保持不变**。

---

## 一、核心决定

1. **薄平台定位**：以现有 `account.vortotech.com`（[ACCOUNT_SERVICE_DESIGN.md](ACCOUNT_SERVICE_DESIGN.md)）为底座升级为全员统一登录平台，仅承担四项轻量职责：
   - 全员统一身份认证（所有者与成员共用，邮箱 / Sign in with Apple）；
   - 工作空间目录（`user_subject ↔ home_id`，不同步聊天、记忆、文件或模型密钥）；
   - 按目标家签发短期一次性断言（Scoped Assertion：`aud == home_instance_id`、`exp <= 60s`、`jti` 防重放）；
   - 统一端到端加密推送网关与后续内网加密中继隧道（H4）。
2. **身份映射分层**：
   - 所有者沿用 `AccountRegistration`（`(issuer, subject)` 归属校验）；
   - 成员在 `src/workflow/members/accounts.py` 新增可选 `external_identity: {issuer, subject}` 绑定字段，支持由平台断言免密登录本家，同时保留原本地邮箱 + 密码作为私有/自建回退。
3. **Mobile Gateway v2（白名单代理 `/api/app/*` + `/api/ws`）**：
   - 独立无执行进程 `src/web/mobile_server.py` 继续不加载 Agent、调度或模型运行时；
   - 新增 `/api/mobile/v2/*` 精确白名单路由与 `WS /api/mobile/v2/ws`，统一颁发与校验 `v2m_` 移动设备会话令牌，按 `Principal`（所有者或成员）经回环内部桥安全访问常驻主服务的频道、真人私聊、私人助理、专员、线程、动态与审批能力；
   - 高风险审批决断（`POST /api/mobile/v2/approvals/{approval_id}/decide`）对所有者继续强制 Secure Enclave 批准钥匙硬件签名（`X-VC-Signature` / `X-VC-Timestamp` / `X-VC-Nonce`）+ Face ID，且 `requiresLocalOwner` 动作仍在手机端禁止放行；
   - 成员请求在主服务侧继续经过 `MemberAPIRouter` 原有 fail-closed 策略，绝不复用所有者令牌。
4. **iOS 2.0 消息优先架构**：
   - 废弃旧版「手填公网域名 + 所有者/成员双入口大卡片 + 单聊遥控器」；
   - 采用一屏式极简登录（平台登录为主，底部保留「连接自建服务器」高级入口）与全员统一的 **3-Tab 导航**：**`消息`（默认屏：空间切换 + 频道/真人私聊/私人助理/团队专员统一列表 + 实时对话/线程/`@` 提及）· `动态`（等你处理/审批 + 全部通知直达会话）· `我的`（团队名录/邀请/偏好/安全与设备）**。
5. **分阶段落地**：
   - 阶段 0：退役旧版 mobile web 与旧原型单独成 PR（#1280），落盘 ADR-036；
   - 阶段 1：本仓库落地 `external_identity` 绑定、Mobile Gateway v2（HTTP + WS + 平台断言 + 邀请/邮箱直连）与 iOS 2.0 核心文字协作 + Face ID 审批闭环；
   - 阶段 2：独立私有仓 `vortocode-account` 上线全员目录、邀请兑换与统一 APNs 密文投递；
   - 阶段 3：iOS 补齐语音/图片发送，配合 H1/H4 上线平台加密中继与云端空间一键创建。

---

## 二、安全边界核对

| 防线 | 约束 |
|---|---|
| 公网暴露面 | 手机网关只放行显式登记在 `MOBILE_SELF_AUTHENTICATED` 的精确路由；主服务的 600+ 路由不对外暴露 |
| 网关隔离 | `mobile_server.create_app()` 不得导入 `src.web.server`、`src.web.runtime`、`src.gateway.runtime` 或 `src.llm.client` |
| 平台断言防重放 | Scoped Assertion 严格校验 `iss`、`aud == home_instance_id`、`exp`（≤ 120s）、签名与一次性 `jti` |
| 跨空间隔离 | 手机凭据 `v2m_` 绑定单一 `home_instance_id` 与单一设备；退出、成员移出或撤销后立即失效 |
| 审批防降级 | 审批写操作必须核验设备批准钥匙硬件签名与防重放 nonce；禁止在移动端把「批准这一次」扩大为常设放行 |
| 成员越权防护 | 成员会话仅构造 `Principal(MEMBER, member_id, root)`，主服务对非允许路由一律 403 fail-closed |
