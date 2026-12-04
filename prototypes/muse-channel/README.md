# 个人 Muse 频道试用

VortoOne 可以把一张由私有频道消息创建、已指定真人负责人的任务交给个人 Muse。Muse 只收到所有者填写的任务文字。它的回复回到原话题，同一张任务进入待审核。真人在任务详情验收。

## 跑本机试验

1. 在隔离工作区启动开发版 VortoOne。为 VortoOne 后端和下面的连接器进程设置同一个工作区路径以及这两个环境变量。

   ```sh
   export VORTOONE_MUSE_CHANNEL_TRIAL=1
   export VORTOONE_MUSE_CHANNEL_PUBLIC_URL=http://127.0.0.1:50882
   ```

2. 用能导入 VortoOne 源码的 Python，从同一个工作区目录启动连接器进程。开发版后端和连接器分别监听自己的本机端口。

   ```sh
   python -m uvicorn src.web.muse_channel_bridge:app --host 127.0.0.1 --port 50882
   ```

3. 在私有频道把一条测试消息「转为任务」，选择仍在频道里的真人作为负责人。打开任务详情，在「个人 Muse」生成频道令牌，写清楚要分享的文字并提交。保存返回的 OpenAPI 地址。令牌只显示一次，24 小时内有效。
4. 用令牌作为 `Authorization: Bearer …` 调用连接器的 `GET /tasks` 和 `POST /tasks/{task_id}/reply`，回帖体为 `{"text":"测试结果"}`。回到原话题核对结果，再在同一张任务上完成真人验收。此步骤模拟 Muse 客户端。

## 用个人 Muse 实测

将独立连接器进程接到 Muse 云端可访问的 HTTPS 测试域名，并在两个进程上把 `VORTOONE_MUSE_CHANNEL_PUBLIC_URL` 改为该 HTTPS 源。反向代理只连接独立进程，确保可信的代理告知服务请求来自 HTTPS。连接器对外只有 OpenAPI、取件和回帖。

在你已登录的 Muse 中，请它按 OpenAPI 地址创建自定义连接器。在 Muse 的安全凭据界面输入刚生成的频道令牌。让 Muse 检查 VortoOne 待接任务，查看它给出的授权请求，再允许一次无敏感数据的测试回复。

回帖重试使用同一个投递 ID，同一份回复只保存一次。如果原话题已有回复，看板写入中断时会恢复原回执。任务状态以 VortoOne 实际收到的读取和回复为准。

旧授权失效时，在原任务卡生成新的频道令牌，再按卡片提示确认重新派发。已有回帖的任务会显示原回执。对于已读取而尚未回帖的任务，重新派发前请确认 Muse 是否已停止之前的工作。重新派发沿用原来的任务卡和话题，并生成一个新的投递 ID。原话题关闭或验收人缺少权限时，卡片会显示具体原因。

Muse 回帖后，已打开的任务详情会更新。审核人在通知中可打开同一张卡验收。 [Meta 自定义连接器说明](https://www.meta.com/en-gb/help/superintelligence/1687253048996149/)
