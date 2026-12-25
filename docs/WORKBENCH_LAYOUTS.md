# 用原来的 Agent 搭工作台

在团队协作台看任务分布和交付情况，在「我的工作台 → 我的任务」看分给自己的工作。两处都读取当前团队已授权的任务。下发人、下发时间、负责人、截止日期和阻塞情况由客户端读取，模型只负责选布局。

## 从原来的私聊开始

直接在内置主助理、成员个人助理或内置专员的私聊里说出需求。第一行要明确提出设计工作台，后面可以补充细节。

> 帮我搭一个团队交付验收工作台，只看待验收的任务，按照截止日期分组。点进去先看验收标准和交付物，再看负责人和最近动态。

在同一私聊里紧接上一份有效方案继续调整。

> 这个改成团队所有人都在跟进的任务，按状态分列的看板，只看高优先级，最近动态放到第一位，其他模块保留。

也可在任一工作台点「请 AI 设计」，填写需求，选择有权对话的内置助手，预览将要发送的文字，再发送到原私聊。入口只添加一句自然语言请求，不附带任务、成员名单或协议示例。含首行的总长度上限为 8000 字，收件人的限制更低时以较低值为准。外部 CLI 和外部引擎不自动接入。频道消息、明确派活和一般问答仍走原有流程。

模型回复后，客户端把合法配置展示为「工作台方案」。点「预览工作台」才加载当前团队有权查看的任务。可以打开任务检查模块顺序，也可以关掉预览或继续提要求。

- 选择「用于团队协作台」或「用于我的工作台」才覆盖该位置的布局。每个账号、每个团队在本设备的两个位置分别保存一份。其他成员的视图不变。
- 可在工作台手动更换视图、筛选条件和模块顺序，或恢复默认。应用布局不会改派、创建、更新任务，也不会发送团队消息。
- 私聊中只有紧接着上一份有效方案的调整可以引用该方案。引用内容限于协议版本和清单里的 ID，不回放标题、说明、任务详情或其他会话历史。助手看不到你在本地另行做的布局修改。
- 自然语言识别有范围限制。未出现方案时可用「请 AI 设计」重述。个人工作区中的内置模型对话也支持该协议，当会话无法唯一确定团队时只展示摘要。

## 布局协议

模型用语言标记为 `vorto-workbench` 的 Markdown 代码块返回 JSON。用户无需手写。第二次调整可以得到如下方案。

```vorto-workbench
{
  "version": 1,
  "title": "团队高优先级任务",
  "scope": "team",
  "view": "kanban",
  "filters": ["highPriority"],
  "panels": ["activity", "criteria", "deliverables", "people"]
}
```

| 字段 | 含义和约束 |
| --- | --- |
| `version` | 数字 1，兼容未指定视图或筛选的旧版方案 |
| `title` | 非空，最长 32 个 UTF-16 代码单元。请避免填写敏感信息 |
| `scope` | `mine` 分配给我，`team` 全部可见任务，`review` 审核中的可见任务 |
| `view` | `split` 列表与详情，`kanban` 按状态分列，`agenda` 按本地截止日期分组。省略时使用列表 |
| `filters` | 可选，多个条件同时满足。`openOnly` 未完成且未取消，`overdue` 已过截止日且仍未完成、未取消，`dueToday` 今天到期，`highPriority` 重要或紧急，`blocked` 有阻塞。已逾期与今天到期互斥 |
| `panels` | 依次显示，至少一个。`brief` 任务说明，`criteria` 验收标准，`deliverables` 交付物，`people` 协作成员，`discussion` 任务讨论，`activity` 最近动态，`channels` 可见团队频道 |

交付物只展示任务接口已有的文件、合并请求、消息交付状态和可见子任务。没有记录时显示空状态。任务身份、下发概况、状态和操作入口由客户端控制。团队讨论和与 AI 讨论保留原来的确认步骤。

## 如何扩展

1. 在 [共享清单](../src/workflow/workbench_space/layout_plugins.json) 添加稳定 ID 和描述，为视图或详情模块指定现有图标。后端 [布局提示与校验](../src/workflow/workbench_space/layout_prompt.py) 从清单生成模型可选项，前端 [布局类型与校验](../frontend/apps/web/src/components/workbench/layout.ts) 从同一文件取得 ID。Python 包和桌面 sidecar 都要携带清单。
2. 在 [TASK_VIEWS](../frontend/apps/web/src/components/workbench/TaskViews.tsx) 注册视图组件，或在 [TASK_PANELS](../frontend/apps/web/src/components/workbench/TaskPanels.tsx) 注册详情组件和可选摘要。新增范围或筛选时，在 `layout.ts` 的 `scopes` 或 `predicates` 增加判断函数。只使用当前团队已授权的数据。
3. 在 `frontend/packages/i18n/src` 补中英文 `workbench.board.<id>`，再验证编辑、预览、应用和无数据状态。增加互斥条件时要同步前后端校验和编辑器。用 `pytest tests/unit/test_workbench_layout_prompt.py tests/unit/test_workbench_dm.py tests/unit/test_workbench_builtin.py` 和 `cd frontend && node --import tsx --test tests/workbench-*.test.ts` 检查。
4. 模型仅能选择客户端已有的实现。配置正文最多 2048 个 UTF-16 代码单元，额外字段、未知 ID、重复选项和冲突筛选会被拒绝。无效代码块保持普通代码显示。配置不能切换团队、指定收件人、运行脚本或安装第三方代码。新增数据源或操作需要沿用 [能力管理](PLUGGABLE_CAPABILITIES.md) 和 [助手插件](ASSISTANT_PLUGINS.md) 的授权与审计。
