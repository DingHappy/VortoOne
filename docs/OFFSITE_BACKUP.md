# 定时异地备份与恢复演练

ADR-037 第 2 步第 4 项「定时备份到对象存储与恢复演练」。状态：已实现（2026-12-14）：服务器端，以及 Desktop「设置 → 存储」里给所有者看的状态。

## 1. 原来是什么样

- `home-backup` / `home-restore`：整个家一份 `.tar.gz`（含凭据，0600），放在同一台机器上。
- 裸机安装（`deploy/install.sh`）每天跑一次 `home-backup`、留 7 份；Docker 安装没有定时。
- `scripts/assistant-backup.py`：加密给主人公钥的备份，但一次读进内存加密，只适合常驻助理那几个文件。
- 机器坏了，备份跟着一起没了；也没有人定期确认备份真能恢复。

## 2. 主人的决定（2026-12-14）

1. 放到 **S3 兼容的对象存储**：一套代码能用阿里云 OSS、腾讯云 COS、华为云 OBS、MinIO（内网自建）和 AWS S3。2026-11-24 定的「不接 S3」说的是文件存储，不是备份。
2. 加密用**所有者的密钥对，服务器上只放公钥**：服务器被攻破或存储泄露都读不出备份；私钥丢了，备份就打不开。
3. 存储地址和访问密钥**配在服务器的环境文件里**，和其它密钥一样；Desktop 只看状态。
4. **可以不开**（主人 2026-12-14 补充）：默认不开，配了才开；也可以暂停，配置留着。

## 3. 怎么开

1. 在**你自己的电脑**上生成钥匙（或者在服务器上生成后立刻把私钥拿走）：

   ```bash
   vortoone-runtime offsite-keygen --private ~/vortoone-backup-key.pem
   ```

   打出 `public_key`。私钥放进密码管理器或安全的地方：**丢了它，所有异地备份都解不开**。
2. 在存储里建一个桶，开一个只能读写这个桶的访问密钥。
3. 在服务器的环境文件里加上：

   | 变量 | 说明 |
   |---|---|
   | `VORTOONE_BACKUP_S3_ENDPOINT` | 存储地址，如 `https://oss-cn-hangzhou.aliyuncs.com`、`https://cos.ap-shanghai.myqcloud.com`、`https://minio.lan:9000` |
   | `VORTOONE_BACKUP_S3_BUCKET` | 桶名 |
   | `VORTOONE_BACKUP_S3_REGION` | 签名用的区域，如 `cn-hangzhou`、`ap-shanghai`、MinIO 一般是 `us-east-1` |
   | `VORTOONE_BACKUP_S3_ACCESS_KEY_ID` / `VORTOONE_BACKUP_S3_SECRET_ACCESS_KEY` | 访问密钥（不会传给任何子进程） |
   | `VORTOONE_BACKUP_PUBLIC_KEY` | 第 1 步打出的公钥 |
   | `VORTOONE_BACKUP_S3_PATH_STYLE` | `1`：路径风格（MinIO 常用）；默认虚拟主机风格（OSS 要求这种） |
   | `VORTOONE_BACKUP_S3_ALLOW_HTTP` | `1`：内网存储只有 http 时放行；默认只认 https（本机回环地址除外） |
   | `VORTOONE_BACKUP_S3_PREFIX` | 存储里的目录，默认 `vortoone-backups/` |
   | `VORTOONE_BACKUP_KEEP` | 存储里留几份，默认 30 |
   | `VORTOONE_BACKUP_HOUR` | 每天本机时间几点以后备份，默认 3 |
   | `VORTOONE_BACKUP_OFFSITE` | `off`：暂停，配置留着 |

4. 重启服务，跑一次确认：

   ```bash
   vortoone-runtime offsite-backup
   vortoone-runtime offsite-status
   ```

   Docker 安装在命令前加 `docker compose exec -w /data/home vortoone /opt/vortoone/venv/bin/`。

## 4. 怎么做的

- **备份**（每天，`VORTOONE_BACKUP_HOUR` 点以后一次；失败隔 3 小时再试）：
  1. 用 `home_backup` 做一份整个家的备份（数据库用在线备份接口拷一致快照，服务开着也能做）；
  2. 流式加密给所有者的公钥（`src/utils/backup_crypto.py`，格式见文件头说明：X25519 + HKDF-SHA256 + 分块 AES-256-GCM，换块、删块、截尾、改文件头都解不开）；
  3. 加密完当场删掉明文，再上传到 `<前缀><家的 id>/vortoone-backup-<时间>.vobak`；上传带内容摘要签名，传完核对大小；
  4. 这个家的目录下只留最新 `KEEP` 份；不是这个命名的对象、别的家的目录一律不碰。
- **自动演练**（每周）：服务器上没有私钥，解不开。它把最新一份下载回来，核对和上传时记下的 SHA-256 一致、文件头是这种格式，说明异地那份在、完整、没被换掉。
- **完整演练**（每月提醒一次，在有私钥的机器上跑）：

  ```bash
  vortoone-runtime offsite-drill --private ~/vortoone-backup-key.pem
  ```

  下载、解开、核对备份包的清单和每一项路径（和 `home-restore` 同样的检查），整个包从头读到尾核对 gzip 校验码，然后删掉。不动那台机器上的家。
- **恢复**（例如服务器坏了，在新装的服务器上）：

  ```bash
  vortoone-runtime offsite-list --home '*'                      # 找到坏掉那台的家的 id
  vortoone-runtime offsite-fetch --private KEY.pem --home <id> --into /tmp/home.tar.gz
  # 停服务后
  vortoone-runtime home-restore /tmp/home.tar.gz
  # 把旧服务器的 master.key 放到新服务器的同一位置（凭据是用它加密的，见 CREDENTIAL_ENCRYPTION.md），再启动
  ```

- **Desktop 里看**：「设置 → 存储」下面的「异地备份」卡片，只给所有者（要所有者证明，手机上不给），服务器版和这台电脑上都有，云端版没有。只看不改：未开启时写怎么开，暂停、配置不全、出错时说原因；开着时写存到哪个桶、留几份、上次备份和上次核对，以及每月该做的完整演练命令。接口 `GET /api/app/organizations/{org}/backup/offsite`，不给对象名、摘要和任何密钥。
- **告诉主人**：不依赖 IM。结果报进运维心跳（`offsite-backup` 30 小时、`offsite-drill` 8 天没报算断档），失败、恢复、配置不全和每月完整演练的提醒都记进通知，Desktop 里看得到；有 IM 时运维巡检会在断档时推送。

## 5. 保守取舍（没问主人，按保守定）

- **单个备份最大 5 GiB**（S3 单次上传的上限），更大的报错，不悄悄截断；分段上传等真有这么大的家再做。
- **加密前的明文要在本机临时目录放一会儿**（备份和加密期间），加密完立刻删；它和家本身在同一台机器上，不扩大暴露面。
- **自动演练核对不了「能解开」**：那要私钥。所以每月提醒一次完整演练，而不是把私钥放上服务器。
- **服务器以外的上传核对不了**：存储里最新那份如果不是这台服务器传的（例如换了服务器），自动演练报失败，而不是放过。
- **http 默认不认**：内容是加密的，但请求元数据和签名仍要防窃听与重放，内网确实只有 http 时显式放行。
- **访问密钥不进子进程**：加进 `sandbox/policy.py` 的剥离名单，agent 起的命令拿不到。
- 本机的每日 `home-backup`（裸机安装）照旧，和异地备份互不影响。
- **状态只给所有者看**：管理员即使有「修改空间设置」也看不到（多管理员清单 V 类），放不放开另定。
