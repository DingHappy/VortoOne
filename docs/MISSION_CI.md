# 用一个话题目标跟进一次 GitHub Actions 构建

适合已有可信 Webhook 接收器的本机工作区。默认关闭。第一版通过本机 API 使用，无需给 VortoOne 开放公网端口。VortoOne 不负责对外接收 Webhook，不轮询 GitHub，也不会安装仓库钩子。

## 授权

1. 在 **VortoOne 服务进程**和指定仓库的 GitHub Webhook 上配置相同的随机密钥。服务端变量名为 `VORTOONE_GITHUB_CI_SECRET`，至少 32 个字符。Webhook 选择 JSON 和 `workflow_run`。只为可信来源使用该密钥。不要复用工作区令牌。
2. 在普通团队频道创建话题目标草案，暂不启动 Agent。记下工作区 ID、目标 ID 和目标详情中的 `ownerId`。本机专用频道不可用。
3. 所有者在本机为自己订阅一个准确的构建。仓库、完整提交 SHA、workflow ID、run ID、尝试序号都须已知。重跑时的 `runAttempt` 由 GitHub 提供。构建展示编号 `run_number` 和 `runId` 含义不同。
4. 可信接收器只把 GitHub 的原始请求体和事件、签名头交给本机适配器。**仅本机适配器持有工作区令牌**，目标地址和目标 ID 由本机配置固定。不要向外部转交者提供令牌，也不要透传远端的路径、身份、转发头或响应。

## 最小接入示例

在宿主机使用系统 Python。将 `VORTOONE_PORT`、`ORG_ID`、`MISSION_ID` 和 `VORTOONE_API_TOKEN` 放在可信本机进程环境中，按部署填写。下例固定访问本机回环，不读代理设置。每次命令均使用同一个目标。

```python
# 保存为本机 ci_local.py
import http.client
import json
import os
import sys
from urllib.parse import quote

env = os.environ
org = quote(env["ORG_ID"], safe="")
goal = quote(env["MISSION_ID"], safe="")
path = f"/api/app/organizations/{org}/missions/{goal}"
headers = {"Authorization": "Bearer " + env["VORTOONE_API_TOKEN"], "Content-Type": "application/json"}
method, data = "GET", None
if sys.argv[1:] == ["watch"]:
    method, path = "POST", path + "/ci"
    data = sys.stdin.buffer.read()
elif sys.argv[1:] == ["event"]:
    method, path = "POST", path + "/ci/event"
    headers["X-GitHub-Event"] = env["GITHUB_EVENT"]
    headers["X-Hub-Signature-256"] = env["GITHUB_SIGNATURE"]
    data = sys.stdin.buffer.read(1048577)
elif sys.argv[1:] != ["show"]:
    sys.exit("watch | event | show")
conn = http.client.HTTPConnection("127.0.0.1", int(env["VORTOONE_PORT"]), timeout=10)
conn.request(method, path, data, headers)
response = conn.getresponse()
print(response.status, json.load(response))
sys.exit(response.status >= 300)
```

启动一次性跟进。示例中的值都应替换为该目标的真实数据。

```sh
python ci_local.py watch <<'JSON'
{
  "recipientId": "工作区所有者的 ownerId",
  "repository": "example/P",
  "headSha": "abc0000000000000000000000000000000000000",
  "workflowId": 31,
  "runId": 880,
  "runAttempt": 1
}
JSON
```

收到 `201 waiting` 后，目标进入进行中。每当接收器提供事件时，由本机适配器将原始 `X-GitHub-Event` 和 `X-Hub-Signature-256` 分别作为 `GITHUB_EVENT` 和 `GITHUB_SIGNATURE`，将原始字节通过标准输入交给命令。不要重新序列化 JSON、补换行或在本机给收到的内容重新签名。

```sh
python ci_local.py event < webhook-body.json
python ci_local.py show
```

## 结果与边界

- 只接收签名正确、仓库与提交来源仓库一致、各项标识都匹配的已完成构建。成功、失败、取消、超时、需人工处理、跳过、过期、中立和启动失败会给出对应结果。无关事件、进行中的构建和未知结论返回 `ignored`。
- 首次有效结果返回 `recorded`，目标等人收尾。所有者可从目标详情 `ci` 读取固定格式的构建结果、编号、完整提交、接收时间和原始请求 SHA256。非成功结果还会进入本人工作收件箱，收尾后消失。实时提醒沿用回复通知偏好和安静时段，推送候选只含通用提示，不带仓库、提交和构建详情。不会自动发频道消息、启动 Agent、接受交付或发布。构建成功不能证明所有验收条件都满足。
- 同仓库同一次 run 和 attempt 只能关联一个目标。重复投递返回 `duplicate`，矛盾结果返回 409。暂停或停止期间拒绝新结果，订阅者手动继续后才可重新投递。已关闭目标不再推进。绑定在收尾后仍保留。如需重试，请使用新的 run 或 attempt 和新目标。
- 请求体上限 1 MiB。签名、权限或本机直连校验失败返回 403，格式不合法返回 400，未配置密钥返回 409。不要把完整请求体、签名或工作区令牌写进日志。
- 离线验证使用 `python -m pytest tests/unit/test_mission_ci.py` 和 `python -m evals.work --case C15 C16 C17 C18 --strict`。这些测试用临时团队和合成签名事件，能检查实时通知帧和移动推送候选。真实 GitHub 连接、外部接收器与设备上的实际通知需要单独核验。
