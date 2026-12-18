# ADR-039 附表：所有者判断盘点（第 0 步）

日期：2026-12-12。基线：main `ec430648`。只盘点、不改代码。本文是 [ADR-039 多位管理员](MULTI_ADMIN_ADR.md) 第 5 节第 0 步的结论。

## 怎么数的

- 用 AST 扫 `src/` 下所有 `.is_owner` 属性访问，以及四个所有者证明函数的调用：`owner_proof`、`has_computer_owner_proof`、`has_local_owner_browser_session`、`_require_owner_proof`。按最内层函数归类：同一函数里有几处判断时，按决定它能不能交给管理员的那一处归。
- 正文里说的「312 处」是 grep 的行数，其中 2 处在注释里；AST 数到的属性访问是 310 处。
- 归类依据是判断那一行加后面两行（一般是报错文案）。A 类迁移时，每个接口仍要读完整代码再改。
- **没有统计的**：`views.owner_connection()`（51 处）、`kind == "owner"` / `role == "owner"` 这类直接比较（12 处），以及把 `"owner"` 当作键或身份名的写法。第 1 步做棘轮时一并纳入。

## 汇总

| 类 | 函数 | `is_owner` | 所有者证明调用 | 怎么处理 |
| --- | ---: | ---: | ---: | --- |
| A1 空间设置与成员 | 21 | 21 | 14 | 改为问权限项，第 2 步第 1 批 |
| A2 用量 | 1 | 1 | 0 | 第 2 步第 2 批 |
| A3 审计 | 1 | 1 | 1 | 先拆分审计（决定 7），第 2 步第 3 批 |
| A4 连接、凭据与电脑权限 | 6 | 7 | 2 | 敏感操作要重新验证，第 2 步第 4 批 |
| A5 例行工作与 agent 管理 | 19 | 19 | 17 | 第 2 步第 5 批 |
| A6 批准、验收与共识 | 22 | 32 | 3 | `roles.approve`，第 2 步第 6 批 |
| A7 频道与 Wiki 管理 | 8 | 8 | 0 | 原第 2 步没有列，新增第 7 批 |
| V 所有者看得到全部 | 10 | 10 | 0 | 不随管理员自动开放；第 6 步已逐项定，见[第 6 步](MULTI_ADMIN_STEP6.md) |
| C 所有者发起才放行 | 2 | 3 | 1 | 逐项决定，见[第 5 步](MULTI_ADMIN_C_ITEMS.md) |
| D 资源的主人 | 61 | 65 | 42 | 不交给管理员 |
| 已按权限项判断 | 12 | 17 | 1 | 所有者恒通过，其余问权限项或办事级别；不用改 |
| B 认证强度与身份核对 | 52 | 33 | 47 | 不是权限问题；管理员要有同等证明（决定 4） |
| E 身份分流 | 82 | 94 | 15 | 所有者和成员走各自的存储或流程，事情本身人人能做；不用改 |
| **合计** | **297** | **311** | **143** | |

盘点之后新增（不计入上表）：2026-12-14 [离职交接](DEPARTURE_HANDOVER.md)判断的是**接手人**是不是所有者，用来选存储的写法，不是权限判断。`web/app_members.py` 的 `_heir`，`workflow/members/handover.py` 的 `_key`、`_person`、`hand_over`、`_drive_of`（接手人是所有者时用所有者自己上传的私有库）归 E；`handover._card_visible` 照看板卡 `can_see` 的规则判断接手人看不看得到，和它一样归 D。2026-12-17 UI 2.0 第 1 批：`web/app_proposals.py` 的 `waiting_items` 把待审的团队背景提议列进「等你处理」和概览的数量，只列给所有者——团队背景按第 1c 批归所有者、第 6c 批定为不开放，和 `_row` 的「决定」同一条规则，归 D。

## 结论

1. **和「管理员能不能做」有关的只有三成。** A 类一共 78 个函数、89 处 `is_owner`。数量最多的是 E 身份分流（94 处）和 D 资源的主人（62 处），这两类都不用改。第 2 步的工作量比「312 处」看上去小得多。
2. **更正 ADR-039 第 2.2 节。** 服务端完全不认的权限项是 9 个：`roles.view_all`、`roles.approve`、`roles.set_auto_approval`（界面上也没有）、`computers.manage_connections`、`computers.manage_credentials`、`material.upload`、`space.view_usage`、`space.view_audit`、`space.manage_billing`。只认一部分的有 2 个：`space.edit_settings` 只用在 Wiki 管理（界面键 `configure`）；`roles.manage_routines` 只在提议例行工作时检查，增删改跑仍然只认所有者。`material.review_memory` 已经生效，正文原先把它列为不认，写错了。
3. **V 类要先定隐私，再谈开放。** 11 个函数让所有者看得到全部：所有看板卡、所有 agent、所有 Wiki 页面，远程 MCP 里还能读任何 agent 的对话。建议管理员默认拿不到这一类。`roles.view_all` 只开放 agent 列表，不开放对话内容。
4. **A6 最多（32 处），而且有一处涉及凭据。** 批准规格书、验收、退回、确认共识可以直接改问 `roles.approve`。但推送交付分支用的是所有者这台电脑上的 git 凭据：交给管理员时，应该把「点头」和「执行推送」分开，管理员批准，所有者的电脑负责推送。
5. **已经有可以照着写的例子。** 12 个函数已经是推荐写法（所有者恒通过，其余问权限项或办事级别）。内核里的 `principal.may_approve` 已经按「持有批准权」判断，第 6 批可以直接复用。
6. **第 2 步漏了一批。** 频道与 Wiki 管理（A7，8 个函数：删频道、拉 agent 进频道、频道自动接力、Wiki 的可见范围与永久删除）原来不在六批里，补为第 7 批。Wiki 的 `WikiReader` 已有 `configure` 标志，可以直接接上。
7. **两类要在迁移时注意。** `_common.py::_owner_write` 是 Logo、技能、制品回收站共用的关卡，要按调用方拆开再分别归类。`chat.py` 里的运行列表和任务管理器（A5）里，可能混有所有者私聊发起的运行，开放前先核对。

## 明细

### A1 空间设置与成员（21 个函数）

改为问权限项，第 2 步第 1 批。按模块拆成三个 PR：

- **1a 成员与身份组（已做）**：`team_permissions_matrix`、`set_role_permission_row`、`MemberRegistry.set_permission_row`、`preview_role_members`、`member_removal_preview`、`member_phones`、`revoke_member_phone` 改问权限项；新建、改、删、排序身份组和给成员授身份组、移除成员这几条接口登记处本来就按权限项和先后核对，只是路由先把成员挡在外面，这次一并放开。`preview_role_members` 改用 `space.manage_members`（与真正授予时 `may_grant` 的判据一致，不用上表的 `space.manage_posts`）。成员移除别人要 15 分钟内凭密码登录过（P3）；手机桥白名单不含这些接口（P4）。
- **1b 邀请与加入申请（已做）**：邀请链接（看、开、改、关、续）与换邮箱邀请链接改问 `space.invite`，加入申请（看全部、批准、拒绝）改问 `space.manage_members`；批准就是发邀请，所以还要有 `space.invite`。链接和换出来的新链接会交回给操作的人，所以另加一条：带了他授予不了的身份组的链接与邀请，他看不到、改不了、续不了、换不了，经这种链接来的申请也只留给发得了它的人（判据就是发邀请时的 `invite_posts`）。改、关、续别人开的链接，换别人发的邮箱邀请，要持有 `space.manage_members`。手机桥白名单不含这些接口（P4）。
- **1c 空间设置（已做）**：`_patch_settings`、Logo（原 `_owner_write` 的调用方，`_owner_write` 留给技能 A5 与制品回收站 D）、存储（`_storage_owner` 改名 `_storage_admin`）、`feedback_inbox` 改问 `space.edit_settings`。背景信息、个人 / 团队模式、向频道共享背景仍只有所有者能改：背景信息进每个 agent 的系统提示，包括所有者自己那个能跑命令、写文件的助理，成员写进去会绕过污点追踪。Desktop 对非所有者把这几项显示为只读。手机桥按路径放行、不分方法（空间本身的路径读写同一个地址），所以 `_manager` 里统一拒绝经手机桥来的成员管理动作（P4）。远程访问（`get_remote_access` / `update_remote_access`）暴露到公网，先留给所有者，单独再定。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/app_members.py` | `all_invitations` |  | `space.invite` | 重新生成邀请链接 |
| `web/app_members.py` | `join_suggestions` |  | `space.manage_members` |  |
| `web/routers/app_api/_common.py` | `_owner_write` |  | `space.edit_settings` | 共用关卡：Logo 归 A1、技能归 A5、制品回收站归 D，迁移时按调用方拆开 |
| `web/routers/app_api/auth.py` | `feedback_inbox` | GET _FEEDBACK | `space.edit_settings` | 本地反馈收件箱 |
| `web/routers/app_api/knowledge.py` | `team_permissions_matrix` | GET ORG/team/permissions-matrix | `space.manage_posts` |  |
| `web/routers/app_api/workspace.py` | `_invite_link_call` |  | `space.invite` |  |
| `web/routers/app_api/workspace.py` | `_join_suggestion_call` |  | `space.manage_members` | 加入建议 |
| `web/routers/app_api/workspace.py` | `_patch_settings` |  | `space.edit_settings` |  |
| `web/routers/app_api/workspace.py` | `_storage_owner` |  | `space.edit_settings` | 存储与备份位置 |
| `web/routers/app_api/workspace.py` | `all_invitations` | GET ORG/invitations/all | `space.invite` |  |
| `web/routers/app_api/workspace.py` | `get_remote_access` | GET ORG/remote-access | `space.edit_settings` | 远程访问；暴露到公网，敏感 |
| `web/routers/app_api/workspace.py` | `member_phones` | GET ORG/members/{user_id}/phones | `space.manage_members` | 成员的手机 |
| `web/routers/app_api/workspace.py` | `member_removal_preview` | GET ORG/members/{user_id}/removal | `space.manage_members` | 移除成员（P3：要重新验证） |
| `web/routers/app_api/workspace.py` | `preview_role_members` | POST ORG/roles/{role_id}/members/preview | `space.manage_posts` |  |
| `web/routers/app_api/workspace.py` | `resend_invitation` | POST ORG/invitations/{invitation_id}/resend | `space.invite` |  |
| `web/routers/app_api/workspace.py` | `revoke_member_phone` | DELETE ORG/members/{user_id}/phones/{device_id} | `space.manage_members` |  |
| `web/routers/app_api/workspace.py` | `set_role_permission_row` | PUT ORG/permissions/{row} | `space.manage_posts` |  |
| `web/routers/app_api/workspace.py` | `update_remote_access` | PUT ORG/remote-access | `space.edit_settings` | 远程访问；暴露到公网，敏感 |
| `workflow/members/registry.py` | `MemberRegistry.approve_join_suggestion` |  | `space.manage_members` |  |
| `workflow/members/registry.py` | `MemberRegistry.rotate_email_invitation` |  | `space.invite` |  |
| `workflow/members/registry.py` | `MemberRegistry.set_permission_row` |  | `space.manage_posts` |  |

### A2 用量（1 个函数）

第 2 步第 2 批。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/routers/app_api/resources.py` | `usage_person.read` | GET ORG/usage/people/{user_id} | `space.view_usage` | 看金额 |

**已做**：盘点只数到 `usage_person.read` 一处，其余用量接口共用 `_usage_call` 一道关（原先成员一律进不去）。现在只读的用量页（总览、每周报告、订阅额度、按人、某个人含金额、上限、某个 agent 的用量）改问 `space.view_usage`，`space.view_usage` 从「尚未生效」里拿掉。仍只认所有者的：改上限、答复加额度申请（钱的决定；`space.manage_billing` 怎么用另定），以及某个 agent 排着等额度的事（逐条列出私聊里的运行、能一键停掉，按 V 类处理）。Desktop 对非所有者把上限显示为只读、不出「调高」。这些接口都不在手机桥白名单里，手机上的管理员等第 4 步。

### A3 审计（1 个函数）

先拆分审计（决定 7），第 2 步第 3 批。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/routers/app_api/resources.py` | `_audit_scope`（原在 `audit` 里） | GET ORG/audit、ORG/audit/export、ORG/audit/retention；PUT ORG/audit/retention | `space.view_audit` | 先拆团队审计与所有者个人部分（决定 7）；导出与保留期限（2026-12-14）共用这一处判定，导出范围同审计页，改保留期限只给所有者 |

**已做**：
- **记管理动作**：第 1 批放给管理员的 24 个写接口在路由上声明权限项和审计动作（`_common._admin(item, action)`，FastAPI 的路由类），成功（2xx）后在共享审计台账里记一笔 `admin_action` 事件：谁（所有者或哪个成员）、凭哪个权限项、做了什么（审计页的「区域.动词」词汇）、对哪个对象（路径参数）。请求正文不记，邀请邮箱和链接不进台账。被拒绝的尝试不记。
- **拆分**：管理动作是「团队审计」，持有 `space.view_audit` 的成员看得到；工具调用和确认门的决定仍只给所有者。台账分不出哪些工具调用发生在团队频道里（`staff:<agent>` 会话混着所有者私聊、频道和成员的对话），所以「成员和 agent 在团队里的操作」暂不进团队审计，等台账记上发生在哪里再补。`space.view_audit` 从「尚未生效」里拿掉。
- Desktop 审计页对非所有者去掉按 agent 和按结果的筛选，说明只看得到管理员做过的事。
- 没有审计导出接口，导出与重新验证、保留期限随 ADR-037 第 4 节第 4 条再做。后面各批放开的管理写操作照同样方式加 `_admin(...)`。

### A4 连接、凭据与电脑权限（7 个函数）

敏感操作要重新验证，第 2 步第 4 批。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/app_members.py` | `require_agent_screen_level` |  | 电脑权限阶梯 | 所有者恒为最高级 |
| `web/routers/app_api/agents.py` | `_paired_desktop_status` |  | 电脑权限 all_computers | 看 agent 操作的桌面画面 |
| `web/routers/app_api/agents.py` | `watch_paired_role_desktop` | WEBSOCKET ORG/agents/{agent_id}/desktop/paired-preview/{run_id} | 电脑权限 all_computers |  |
| `web/routers/app_api/chat.py` | `_gif_key_owner` |  | `computers.manage_credentials` | 第三方服务 Key |
| `web/routers/app_api/knowledge.py` | `_connector_call` |  | `computers.manage_connections` | 连接器 |
| `web/routers/app_api/knowledge.py` | `_credential_call` |  | `computers.manage_credentials` | AI 密钥（P3：要重新验证） |
| `web/routers/app_api/workspace.py` | `_secrets_owner` | GET ORG/secrets、POST ORG/secrets/set-aside | 不开放 | 2026-12-14 新增：凭据加密的状态，主密钥找不回来时挪开读不出来的凭据。主密钥和整个家的凭据都是所有者的，只给所有者 |

**已做**：`computers.manage_connections`、`computers.manage_credentials` 从「尚未生效」改为「部分生效」。
- **AI 密钥与价格**：持有「管凭据」的人能看、能加新的、能试、能改价格；加、换、改模型、删要 15 分钟内凭密码登录过。仍只认所有者：设默认、决策的备用钥匙，以及动一把正在用的密钥（`app_credentials.in_use`：服务配置那一行、默认的、或有 agent 的模型写着它）。理由：换掉正在用的 key 或改默认，会把正在发生的对话（包括所有者私聊）送到另一个账号，对方后台可能看得到请求。加一把新的不会接走任何流量：每把密钥是单独的供应商，没人选它就没人用。
- **GIF 的 Key**：拆出 `_gif_key_admin`，按「管凭据」放行，改要重新登录。语音的 Key 仍走 `_gif_key_owner`：它决定语音消息送到哪里，包括所有者私聊里的。
- **自定义连接器**：持有「管连接」的人能看、能接（要重新登录，会存 key）、能刷新、能改名、能断开。哪些工具给 agent、给到什么程度（`PUT …/tools`）仍只认所有者：标成「只读」的工具不经确认就会被调用，包括所有者自己的助理，参数里可能带着他私聊里的内容。管理员接好，所有者再放给 agent。
- **电脑权限**：`require_agent_screen_level` 已经是推荐写法（所有者恒为最高级，成员按身份组的电脑权限），不用改；`_paired_desktop_status` / `watch_paired_role_desktop` 看的是所有者配对电脑的实时画面，按 V 类处理，不开放。
- 这些写操作都按第 3 批的方式记进团队审计（`_admin(...)`）。Desktop：非所有者存下的密钥不自动设为默认、不出「给所有人用」，价格卡对「管凭据」开放，接连接器后对非所有者不出「调整 / 继续」，改为说明由所有者来选工具。

### A5 例行工作与 agent 管理（19 个函数）

第 2 步第 5 批。

> **5a 已做（例行工作）**：`resources.py:_routine_actor` 统一判断。持有「管理例行工作」的成员能看运行记录、立即运行、停止、启停、删除、管 webhook，但只限成员建的例行工作（带 `initiator`，每次运行仍按创建者自己的权限核对）；所有者自己的例行工作按所有者的权限跑，对其他人回 `routine.owner_only`。这些写操作记进团队审计（`routine.started/stopped/updated/deleted`）。`create_routine`、`duplicate_routine` 产出的是所有者自己的例行工作，成员走原有的 `POST …/routines/proposals`，不改。批准提议（`routine_proposal_reviews`、`decide_routine_proposal`）和接手（`_routine_takeover`）走内核「只有主人写入路由」的规矩，留到第 6 批。`GET …/routines` 对管理者只列成员建的那些（`canManage` 为真、`canTakeOver` 为假），Desktop 在「我的提议」页加了「团队的例行工作」入口，改内容、复制只给所有者；agent 管理（`agents.py`、`chat.py` 的运行与汇报线、`import_skill`）是 5b。

> **5b 已做（agent 管理）**：持有「管理所有 agent」的成员改分工表里**他看得到的**团队 agent 和频道的卡（`_team_card_refusal`、`_team_cards_view` 的 `editableKinds`），在他名册里的团队 agent 之间设汇报关系（`set_agent_lines`）；人的角色卡由所有者写（ADR-038），所有者的主助理不在成员名册里，两者都回 `team_card.owner_only` / `agent_lines.owner_only`。写操作记进团队审计（`agent.role_card_updated/removed`、`agent.reports_to_changed`）。按「所有者看得到全部」（V 类）不开放：`agent_brain`（只有主助理能在这里选模型）、`active_runs` / `task_manager` / `task_manager_steps`（全家的运行里有所有者私聊）、`stop_reason`（停别人的运行）、`import_skill`（个人技能只给主助理）。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/routers/app_api/agents.py` | `_team_card_refusal` |  | `roles.manage_all` | 改分工表（ADR-038：人的角色卡由所有者写） |
| `web/routers/app_api/agents.py` | `_team_cards_view` |  | `roles.manage_all` | 分工表可编辑 |
| `web/routers/app_api/agents.py` | `agent_brain` | GET ORG/agents/{agent_id}/brain | `roles.manage_all` | 改 agent 的模型 |
| `web/routers/app_api/chat.py` | `active_runs` | GET ORG/active-runs | `roles.view_all` | 看全家正在跑的 agent；先核对有没有所有者私聊 |
| `web/routers/app_api/chat.py` | `set_agent_lines` | PUT ORG/agent-lines | `roles.manage_all` | 团队图的汇报关系 |
| `web/routers/app_api/chat.py` | `stop_reason` | POST ORG/runs/{run_id}/stop-reason | `roles.manage_all` | 停下别人的运行 |
| `web/routers/app_api/chat.py` | `task_manager` | GET ORG/task-manager | `roles.view_all` | 看全家的运行；先核对有没有所有者私聊 |
| `web/routers/app_api/chat.py` | `task_manager_steps` | GET ORG/task-manager/{run_id}/steps | `roles.view_all` | 看运行的每一步；先核对有没有所有者私聊 |
| `web/routers/app_api/resources.py` | `_hook_call` |  | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `_routine_takeover` |  | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `create_routine` | POST ORG/routines | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `decide_routine_proposal` | POST ORG/routines/proposals/{proposal_id}/decision | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `duplicate_routine` | POST ORG/routines/{routine_id}/duplicate | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `import_skill` | POST ORG/skills/import | `roles.manage_all` |  |
| `web/routers/app_api/resources.py` | `routine_proposal_reviews` | GET ORG/routines/proposals/review | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `routine_runs` | GET ORG/routines/{routine_id}/runs | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `run_routine` | POST ORG/routines/{routine_id}/run | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `stop_routine` | POST ORG/routines/{routine_id}/stop | `roles.manage_routines` |  |
| `web/routers/app_api/resources.py` | `test_routine_hook` | POST ORG/routines/{routine_id}/hook/test | `roles.manage_routines` |  |

### A6 批准、验收与共识（22 个函数）

`roles.approve`，第 2 步第 6 批。

> **6a 已做（频道里的拍板）**：`app_members.may_approve`（所有者，或持有「批准」的成员；经手机桥来的成员不认，由 `_team_call` 记下）接到规格书的批准与退回（`app_specs.view/approve/reject`）、规格变更（`view_change/_pending_change`）、测试结论的验收与退回（`app_verdicts.view/_pending`）、研讨拍板（`app_discussions._may_decide`，发起人照旧能拍板）。批准后叫开发开工按批准的人算发起人和额度；频道消息写「某某（有批准权限）已批准」。六个写接口记团队审计（`spec.approved/rejected/change_forwarded/change_declined`、`delivery.accepted/rejected`）。研讨的拍板、停止、退回不打团队审计标签：发起研讨的成员拍板不是管理动作，原有的决定审计照旧。`app_proposals._row` 是团队背景的提议，第 1c 批定了背景归所有者，**不开放**。共识与 Mission 草稿随后也做了：`channel_consensus.board/for_message/decide` 和 `MissionDrafts.cancel` 收一个 web 层判好的 `approves`（`workflow/` 不导入 web 层），共识写入记 `channel.consensus_updated`，「放进团队背景」仍是给所有者的提议；草案的 `canCancelDraft` 也给有批准权限的人，Mission 的手机桥请求同样不认成员的批准。**6b 已做（看板验收与推送交付）**：看板上频道工作的验收（`app_board.review_options` 的 `canAccept`、`app_channel_tasks.review/waiting_reviews`、`channel_tasks.review_message_task` 收 web 层判好的 `approves` 和称呼）认「批准」，有批准权限的人的待办里也列出别人发起、等验收的工作；本机 Codex 的话题交付仍只由原所有者验收。推送交付把「谁批准」和「谁执行」分开：所有者或持有「批准」的成员点头，推送总由所有者的电脑用它自己的 Git 凭据执行；成员要先经新接口 `GET …/delivery-cards/{card_id}/plan` 核对去向并带回指纹，只能推送并开 PR；仓库没有远端时的本地合入改的是所有者正在用的分支，仍归所有者（`delivery.owner_local_merge`）。推送记团队审计 `delivery.pushed`，决定审计补 `approved_by`、`executed_on`；频道消息写「某某（有批准权限）批准推送，由所有者的电脑执行」。看板的验收接口不打团队审计标签：同一个接口还承载发起人的退回和邀请复核，原有的决定审计照旧记验收人。**6c 定为不开放**：专员提议（新建 agent、岗位、部门、开通单，`_decide_staff_proposal`、`_agent_proposal_call`，以及 `_waiting_for` 里给所有者列的那部分）都由所有者发起——所有者的主助理在主要聊天里提，或所有者在 Desktop 的表单里提——卡片和待批都在所有者和主助理的私聊里，批准一条就给 agent 登记身份和权限，内核用「只有主人写入路由」和落盘的主人回执守着。决定 7 说管理员看不到任何人的个人空间，决定 8 说管理员不能给出超过自己的权限，所以「批准」不覆盖它们；团队背景的提议（`missions._proposal_call`）按第 1c 批归所有者。这四个函数实际归 D 类（所有者自己的资源），表里保留原行并标明，不改代码，由 `tests/unit/test_admin_proposals_batch6c.py` 钉住：有批准权限的成员和默认管理员看不到、批不了，待办里也不出现。成员自己的私人助理的提议（ADR-032）照旧由成员本人决定，不受影响。第 6 批到此结束。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/app_board.py` | `_view` |  | `roles.approve` | 看板卡上的退回、验收、同行评审按钮 |
| `web/app_channel_tasks.py` | `waiting_reviews` |  | `roles.approve` | 等我验收 |
| `web/app_deliveries.py` | `publish` |  | `roles.approve` | 推送交付分支；用的是本机 git 凭据，迁移时核对 |
| `web/app_deliveries.py` | `view` |  | `roles.approve` | 交付卡「推送」按钮 |
| `web/app_discussions.py` | `_may_decide` |  | `roles.approve` | 研讨拍板 |
| `web/app_proposals.py` | `_row` |  | `roles.approve` | 提议卡「决定」 |
| `web/app_specs.py` | `_pending_change` |  | `roles.approve` | 处理规格变更 |
| `web/app_specs.py` | `approve` |  | `roles.approve` | 批准规格书 |
| `web/app_specs.py` | `reject` |  | `roles.approve` | 退回规格书 |
| `web/app_specs.py` | `view` |  | `roles.approve` |  |
| `web/app_specs.py` | `view_change` |  | `roles.approve` |  |
| `web/app_verdicts.py` | `_pending` |  | `roles.approve` | 验收或退回 |
| `web/app_verdicts.py` | `view` |  | `roles.approve` |  |
| `web/routers/app_api/_common.py` | `_waiting_for` |  | `roles.approve` | agent 提议的待批。6c：不开放，归所有者（见上） |
| `web/routers/app_api/agents.py` | `_agent_proposal_call` |  | `roles.approve` | agent 的提议卡。6c：不开放，归所有者（见上） |
| `web/routers/app_api/approvals.py` | `_decide_staff_proposal` |  | `roles.approve` | 6c：不开放，归所有者（见上） |
| `web/routers/app_api/missions.py` | `_proposal_call` |  | `roles.approve` | 团队背景的提议。6c：不开放，第 1c 批定了背景归所有者 |
| `workflow/board/channel_tasks.py` | `review_message_task` |  | `roles.approve` | 验收 |
| `workflow/members/channel_consensus.py` | `board` |  | `roles.approve` | 待确认的共识 |
| `workflow/members/channel_consensus.py` | `decide` |  | `roles.approve` | 确认或撤回共识 |
| `workflow/members/channel_consensus.py` | `for_message` |  | `roles.approve` | 编辑共识 |
| `workflow/members/mission_drafts.py` | `MissionDrafts._setter_or_owner` |  | `roles.approve` | 设目标的人或所有者 |

### A7 频道与 Wiki 管理（8 个函数）

原第 2 步没有列，新增第 7 批。第 7 批已做：能撤回、能收紧的按权限项放行；找不回来的和拉 agent 进频道仍归所有者。
经手机桥来的成员都不认（P4）；成员做的管理动作记团队审计（`channel.changed`、`issue.deleted`、`wiki.changed`）。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/app_board.py` | `delete` |  | `chat.manage_channels` | 第 7 批：建卡人，或管理频道的人删别人建的卡（记审计） |
| `web/routers/app_api/chat.py` | `create_team_channel.create` | POST ORG/channels | `chat.manage_channels` | 第 7 批：不开放，建频道时直接拉 agent 进来仍只有所有者（2026-11-22 定） |
| `web/routers/app_api/chat.py` | `delete_team_channel.delete` | POST ORG/channels/{channel_id}/delete | `chat.manage_channels` | 第 7 批：不开放，永久删除找不回来；管理频道的人可以归档 |
| `workflow/members/channels.py` | `TeamChannels.update` |  | `chat.manage_channels` | 第 7 批：管理这个频道的人能开关自动接力；接力每一步仍按发起人自己的权限核对 |
| `workflow/wiki.py` | `Wiki._change` |  | `space.edit_settings` | 第 7 批：移动页面并收紧可见范围 |
| `workflow/wiki.py` | `Wiki._require_folder_owner` |  | `space.edit_settings` | 第 7 批：只能动自己看得到的文件夹，只能收紧，不能借此把自己加进去 |
| `workflow/wiki.py` | `Wiki.narrow_audience` |  | `space.edit_settings` | 第 7 批：只能收紧，页面要自己看得到 |
| `workflow/wiki.py` | `Wiki.purge` |  | `space.edit_settings` | 第 7 批：不开放，永久删除找不回来；成员能删进回收站和恢复 |

### V 所有者看得到全部（11 个函数）

不随管理员自动开放，逐项决定。2026-12-14 第 6 步定（见[第 6 步](MULTI_ADMIN_STEP6.md)）：
- 团队页名册、在线状态、概览数（`directory_agents`、`team_directory`、`_visible_ids`、`overview`）按「看到所有 agent」放开，只是名册。
- 日历上的例行工作（`listing`）按「管理例行工作」放开到成员建的。
- 远程 MCP 的三个（`_agents`、`_status`、`read_conversation`）、看板卡 `can_see`、引用解析 `id_ref.resolve` 不放开，改归 D 类。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/app_board.py` | `can_see` |  | `roles.view_all` | 所有者看得到所有看板卡 |
| `web/app_calendar.py` | `listing` |  | `roles.manage_routines` | 日历上只有所有者看到例行工作 |
| `web/app_members.py` | `directory_agents` |  | `roles.view_all` |  |
| `web/app_members.py` | `team_directory` |  | `roles.view_all` | 谁的 agent 在跑 |
| `web/mcp_server.py` | `_agents` |  | `roles.view_all` | 远程 MCP 里所有者看得到所有 agent |
| `web/mcp_server.py` | `_status` |  |  | 远程 MCP 里所有者看得到任何 agent 的状态 |
| `web/mcp_server.py` | `read_conversation` |  |  | 远程 MCP 里所有者能读任何 agent 的对话 |
| `web/routers/app_api/chat.py` | `_visible_ids` |  | `roles.view_all` | 所有者看得到所有 agent |
| `web/routers/app_api/chat.py` | `id_ref.resolve` | GET ORG/refs/{ref_id} |  | 所有者能解析任何制品引用 |
| `web/routers/app_api/workspace.py` | `overview` | GET ORG/overview |  | 所有者看全家概览 |
| `web/routers/app_api/workspace.py` | `offsite_backup_status` | GET ORG/backup/offsite |  | 2026-12-14 新增，先只给所有者：备份是整个家的，存储地址是服务器配置；放不放给管理员另定 |

### C 所有者发起才放行（2 个函数）

第一批不放开（P2），逐项决定见[第 5 步](MULTI_ADMIN_C_ITEMS.md)。2026-12-14 更正：桌面交接和频道里个人 Codex 的团队工具原归 C，读完代码后改归 D（理由见第 5 步第 5 节）。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `web/routers/app_api/knowledge.py` | `_mail_call` |  |  | 团队邮箱（ADR-029），P2 |
| `web/routers/app_api/knowledge.py` | `mail_providers` | GET ORG/mail/providers |  | 团队邮箱（ADR-029），P2 |

### D 资源的主人（61 个函数）

不交给管理员。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `agents/tools/desktop.py` | `build_desktop_tools._handoff` |  |  | 桌面工具只装在所有者自己的会话里（2026-12-14 由 C 改归） |
| `web/app_discussions.py` | `_channel_agents` |  |  | 只有个人 Codex 按所有者发起放宽，用的是所有者本人的订阅（2026-12-14 由 C 改归） |
| `agents/staff.py` | `build_staff_member` |  |  | 所有者的家背景是否注入 agent |
| `web/app_channel_agents.py` | `_start` |  |  | 个人 Codex 本条模型、登记本机项目 |
| `web/app_channel_agents.py` | `check_can_call` |  |  | 写代码的 agent 在所有者电脑的项目里改 |
| `web/app_deliveries.py` | `codex_session` |  |  | 本机 Codex 执行详情 |
| `web/app_main_channel_agent.py` | `_allowed` |  |  | 主助理是所有者的 |
| `web/app_main_channel_agent.py` | `schedule` |  |  | 主助理是所有者的 |
| `web/routers/app_api/_common.py` | `_local_personal_codex_owner` |  |  | 本机个人 Codex |
| `web/routers/app_api/agents.py` | `_screen_status` |  |  | 所有者电脑的屏幕 |
| `web/routers/app_api/agents.py` | `agent_update.update_main` | PATCH ORG/agents/{agent_id} |  | 主助理 |
| `web/routers/app_api/agents.py` | `create_personal_codex_agent` | POST ORG/personal-codex-agent |  |  |
| `web/routers/app_api/agents.py` | `personal_codex_availability` | GET ORG/personal-codex-agent |  |  |
| `web/routers/app_api/approvals.py` | `_drive_of` |  |  | 第 6 步：谁的云盘。所有者是他自己的，成员是自己的（个人空间里），互相看不到；原先在 `_artifact_read` 里 |
| `web/routers/app_api/approvals.py` | `_may_access_desktop_uploads` |  |  |  |
| `web/routers/app_api/approvals.py` | `_message_unavailable` |  |  |  |
| `web/routers/app_api/approvals.py` | `decide_phone_key_request` | POST ORG/me/phone-keys/{device_id} |  |  |
| `web/routers/app_api/approvals.py` | `phone_key_requests` | GET ORG/me/phone-keys |  | 所有者自己的手机钥匙 |
| `web/routers/app_api/approvals.py` | `remove_trusted_phone_key` | DELETE ORG/me/phone-keys/trusted/{code} |  |  |
| `web/routers/app_api/approvals.py` | `set_agent_skills` | PUT ORG/agents/{agent_id}/skills |  | 主助理的个人技能 |
| `web/routers/app_api/approvals.py` | `set_approval_cover` | PUT ORG/me/approval-cover |  | 所有者把自己的确认交给别人代批 |
| `web/routers/app_api/auth.py` | `save_onboarding` | PATCH ORG/onboarding |  | 所有者的首次引导 |
| `web/routers/app_api/chat.py` | `device_wait` | POST ORG/runs/{run_id}/device-wait |  |  |
| `web/routers/app_api/chat.py` | `open_dm` | POST ORG/dms |  | 本机个人 Codex 会话 |
| `web/routers/app_api/chat.py` | `post_message` | POST ORG/channels/{channel_id}/messages |  | 本机个人交接 |
| `web/routers/app_api/chat.py` | `post_message.post` | POST ORG/channels/{channel_id}/messages |  | 个人 Codex 本条模型 |
| `web/routers/app_api/chat.py` | `send_voice` | POST ORG/channels/{channel_id}/voice |  | 主助理 |
| `web/routers/app_api/knowledge.py` | `import_wiki_project_docs.run` | POST WIKI/import-project |  | 本机项目文档 |
| `web/routers/app_api/knowledge.py` | `preview_wiki_github.plan` | GET WIKI/import/github |  | 用所有者的 GitHub 凭据 |
| `web/routers/app_api/resources.py` | `notice_feedback` | POST INBOX/{notice_id}/feedback |  | 所有者的提醒 |
| `web/routers/app_api/resources.py` | `patch_memory` | PATCH ORG/memories/{memory_id} |  | 所有者自己的记忆 |
| `web/routers/app_api/resources.py` | `share_memory` | POST ORG/memories/{memory_id}/team |  | 把所有者自己的记忆分享到团队 |
| `web/routers/app_api/workspace.py` | `antigravity_status` | GET ORG/antigravity/status |  | 本机安装与订阅 |
| `web/routers/app_api/workspace.py` | `connect_antigravity` | POST ORG/antigravity/connect |  |  |
| `web/routers/app_api/workspace.py` | `create_harness_agent` | POST ORG/harnesses/{harness_id}/agents |  | 本机 harness 与个人订阅（ADR-038 第 10 条） |
| `web/routers/app_api/workspace.py` | `cross_review_project_branch` | POST ORG/projects/{project_name}/cross-review |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `deepseek_harness_status` | GET ORG/deepseek-harness/status |  |  |
| `web/routers/app_api/workspace.py` | `delete_registered_project` | DELETE ORG/projects/{project_name} |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `get_harness_quotas` | GET ORG/harnesses/quotas |  | 本机 harness 与个人订阅（ADR-038 第 10 条） |
| `web/routers/app_api/workspace.py` | `get_project_branch_diff` | GET ORG/projects/{project_name}/diff |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `list_harnesses` | GET ORG/harnesses |  | 本机 harness 与个人订阅（ADR-038 第 10 条） |
| `web/routers/app_api/workspace.py` | `list_project_delivery_branches` | GET ORG/projects/{project_name}/branches |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `list_registered_projects` | GET ORG/projects |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `merge_project_delivery_branch` | POST ORG/projects/{project_name}/merge |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `pi_status` | GET ORG/pi/status |  |  |
| `web/routers/app_api/workspace.py` | `register_project` | POST ORG/projects |  | 项目登记在所有者电脑上，用本机仓库 |
| `web/routers/app_api/workspace.py` | `reset_main_harness_session` | POST ORG/main-harness/reset |  | 本机 harness 与个人订阅（ADR-038 第 10 条） |
| `web/routers/app_api/workspace.py` | `run_harness` | POST ORG/harnesses/{harness_id}/run |  | 本机 harness 与个人订阅（ADR-038 第 10 条） |
| `web/routers/app_api/workspace.py` | `save_deepseek_harness_credential` | POST ORG/deepseek-harness/credential |  |  |
| `web/routers/app_api/workspace.py` | `save_desktop_setup` | PATCH /desktop-setup |  |  |
| `web/routers/app_api/workspace.py` | `update_main_harness` | PUT ORG/main-harness |  | 本机 harness 与个人订阅（ADR-038 第 10 条） |
| `workflow/board/channel_deliveries.py` | `_owner_project` |  |  |  |
| `workflow/board/channel_deliveries.py` | `register_intake` |  |  |  |
| `workflow/board/channel_tasks.py` | `managed_delivery_preview` |  |  | 本机 Codex 交付 |
| `workflow/board/channel_tasks.py` | `submit_managed_delivery` |  |  |  |
| `workflow/members/mission_drafts.py` | `MissionDrafts._owner` |  |  | 所有者助理起草的任务草案 |
| `workflow/members/registry.py` | `MemberRegistry.share_plan` |  |  | 所有者的订阅回不回应别人 |
| `web/routers/app_api/agents.py` | `agent_plan_sharing` | PUT ORG/agents/{agent_id}/plan-sharing |  | 2026-12-15 新增：共享订阅的开关（调 `share_plan`）。订阅是所有者本人的，经手机桥也不给 |
| `workflow/staff/codex_managed.py` | `_work_context` |  |  |  |
| `workflow/staff/codex_work_submission.py` | `_scope` |  |  |  |
| `workflow/wiki.py` | `Wiki.import_notes` |  |  | GitHub 导入与私有 Drive 附件用所有者的凭据 |

### 已按权限项判断（12 个函数）

所有者恒通过，其余问权限项或办事级别；不用改。

| 文件 | 函数 | 接口 | 建议权限项 | 说明 |
| --- | --- | --- | --- | --- |
| `agents/principal.py` | `may_approve` |  | holds_approval | 内核已按「持有批准权」判断 |
| `web/app_board.py` | `can_edit` |  | `material.edit` |  |
| `web/app_channel_relays.py` | `_roster` |  | 办事级别 |  |
| `web/app_channel_tasks.py` | `_source` |  | `roles.dispatch` |  |
| `web/app_members.py` | `_standing` |  | 身份组 |  |
| `web/app_members.py` | `permission_keys` |  | 全部权限项 | 所有者恒有全部 |
| `web/routers/ai_apps.py` | `_sees_all` |  | `space.manage_members` |  |
| `web/routers/app_api/resources.py` | `_patch_team_memory` |  | `material.review_memory` |  |
| `web/routers/app_api/resources.py` | `team_memories` | GET ORG/team-memories | `material.review_memory` |  |
| `workflow/members/registry.py` | `MemberRegistry._actor` |  | 身份组 |  |
| `workflow/members/registry.py` | `MemberRegistry.act_level_on` |  | 办事级别 | 所有者恒为最高级 |
| `workflow/wiki.py` | `WikiReader.edits` |  | `material.edit` |  |

### B 认证强度与身份核对（52 个函数）

不是权限问题；管理员要有同等证明（决定 4）。按文件列出函数名，作为第 1 步棘轮白名单的底稿。

- `web/app_channel_agents.py`：`_prompt`、`mentioned`
- `web/app_channel_relays.py`：`_consider`
- `web/app_channel_tasks.py`：`review`
- `web/app_views.py`：`local_approval_allowed`
- `web/routers/app_api/_common.py`：`_lifecycle`、`_team_call`
- `web/routers/app_api/agents.py`：`agent_member_action_levels`、`agent_member_policy`、`set_agent_member_action_level`
- `web/routers/app_api/approvals.py`：`_artifact_trash_owner`、`_decide_staff_action`、`answer_message_now`、`end_approval_cover`
- `web/routers/app_api/auth.py`：`device_sign_out`、`submit_feedback`
- `web/routers/app_api/chat.py`：`_deliver_voice`、`agent_team_directory`、`cancel_run`、`channel_active_runs`、`channel_messages`、`dms`、`id_ref`
- `web/routers/app_api/knowledge.py`：`_calendar_call`、`_honest_gate`、`_owner_gate`、`_owner_only`、`_wiki_call`
- `web/routers/app_api/missions.py`：`_board`、`ask_agent_on_issue`、`list_issues.listing`、`review_channel_issue`
- `web/routers/app_api/realtime.py`：`app_socket`、`app_socket.team_session_valid`
- `web/routers/app_api/resources.py`：`_question_reply`、`_usage_call`、`skill`
- `web/routers/app_api/workspace.py`：`_avatar_actor`、`_change_my_display`、`_change_workspace_logo`、`_owner_cannot_leave`、`account_deletion_plan`、`me`、`set_person_status`、`update_person_profile`、`workspace_unread`
- `web/routers/computers.py`：`_pairer`、`download_transfer`、`has_computer_owner_proof`
- `workflow/members/channel_relays.py`：`check_task_access`
- `workflow/members/channels.py`：`TeamChannels.check_task_mention`
- `workflow/members/team_context.py`：`read_context`

### E 身份分流（82 个函数）

所有者和成员走各自的存储或流程，事情本身人人能做；不用改。按文件列出函数名，作为第 1 步棘轮白名单的底稿。

- `web/app_assistant_trust.py`：`_place`、`change`
- `web/app_board.py`：`ask_agent`
- `web/app_channel_agents.py`：`start_recommendation`
- `web/app_channel_dispatch.py`：`complete`
- `web/app_channel_relays.py`：`_launch.start`
- `web/app_channel_tasks.py`：`launch.start`、`launch.start.audit`、`review.audit`
- `web/app_covers.py`：`covering`、`covers_for`
- `web/app_discussions.py`：`decide`、`start`
- `web/app_issue_chat.py`：`IssueChat._person`
- `web/app_member_assistant.py`：`draft_mention_reply`
- `web/app_member_push.py`：`work_alert_allowed`
- `web/app_member_realtime.py`：`_inbox_page`、`watch_inbox`
- `web/app_members.py`：`deletion_plan`、`set_person_status`、`update_person_profile`
- `web/app_mentions.py`：`_person`、`handle_of`
- `web/app_proposals.py`：`listing`
- `web/app_review_queue.py`：`_memory_root`
- `web/app_waiting.py`：`live_approvals`
- `web/mcp_server.py`：`_staff_id`、`send_to_agent`
- `web/routers/app_api/_common.py`：`_current_profile`、`_who`
- `web/routers/app_api/agents.py`：`agent_member_action_levels.run`、`agent_member_policy.run`、`agent_update.run`、`assistant_trust`、`set_agent_member_action_level.run`、`set_assistant_trust`、`set_assistant_trust.run`
- `web/routers/app_api/approvals.py`：`_decide`、`approval`、`approvals`、`decide_memory_candidate`、`decide_memory_candidate.run`、`end_approval_cover.run`、`memory_candidates`
- `web/routers/app_api/auth.py`：`change_login_email`、`submit_feedback.save`
- `web/routers/app_api/chat.py`：`dms.listing`、`voice_audio`、`waiting_on_me`
- `web/routers/app_api/knowledge.py`：`_vault_call`
- `web/routers/app_api/missions.py`：`_mission_request`、`ask_about_proposal.ask`
- `web/routers/app_api/resources.py`：`_notification_preferences`、`_notifications_call`、`_notifications_call.run`、`_question_reply.run`、`request_more_usage.ask`
- `web/routers/app_api/workspace.py`：`_phone_member`、`_workspace_unread_counts`、`account_deletion_code`、`delete_my_account`、`device_accounts`、`members`、`replace_member_password`、`restore_my_account`、`roles`、`set_work_area`、`settings`、`workspace_details`
- `workflow/members/channels.py`：`TeamChannels._actor_key`
- `workflow/members/direct_messages.py`：`DirectMessages._viewer`
- `workflow/members/invite_links.py`：`InviteLinks.create`
- `workflow/members/mission_drafts.py`：`MissionDrafts.create`
- `workflow/members/mission_runs.py`：`MissionCards.waiting`、`MissionRuns.role_of`
- `workflow/members/person_mention_proxy.py`：`ProgressProxy.publish`
- `workflow/members/profile_preferences.py`：`save_profile`
- `workflow/private_calendar.py`：`PrivateCalendar.__init__`
- `workflow/wiki.py`：`Wiki._detail`、`Wiki._require_destination`、`WikiReader.sees`、`_audience`
