#!/bin/sh
# VortoOne 安装命令：把 VortoOne 装在一台常开的电脑上（Linux 或 macOS），一条命令。
#
#   curl -fsSL https://github.com/DingHappy/VortoOne/releases/download/server-latest/install.sh | sh
#   curl -fsSL https://github.com/DingHappy/VortoOne/releases/download/server-latest/install.sh | sh -s -- --plan
#
# 想先看一遍再跑：curl -fsSLo install.sh <上面的地址>，读完再 sh install.sh。
#
# 它做的事（--plan 只打印，不做）：
#   1. 没有 uv 就下载一份固定版本的 uv（核对写死在这里的 SHA-256）。
#   2. 从 GitHub Releases 下载这一版的安装包、界面和依赖锁，按同一版的 SHA256SUMS 核对。
#   3. 装进 <目录>/versions/<版本>/，<目录>/current 指向它（升级时换指向，旧版本留着可以退回）。
#   4. 第一次装时生成所有者令牌（只存在 <目录>/server.env，0600），服务只听 127.0.0.1。
#   5. 登记成开机自启的用户服务（Linux：systemd --user；macOS：launchd），启动，等它应答；
#      另登记每天 3:30 的备份（<目录>/backups，只留最新 7 份）。
#   6. 打印一次性的所有者认领链接：第一个打开它的人成为所有者。它只出现在这个终端里。
#
# 升级就是再跑一次（或加 --version）：先停服务、备份，换到新版本启动，限定时间里自检（应答、报的是新版本）。
# 自检不过就退回旧版本和升级前的数据，原因写进 <目录>/upgrade.json。旧版本留一个，更早的删掉。
#
# 不做的事：不用 sudo，不改防火墙，不对外开端口。服务只听 127.0.0.1；别的设备要连进来，加下面两个选项之一：
#   --tailscale 经 Tailscale 分享到你自己的 tailnet（推荐）；--domain 用你自己的域名，由反向代理对外。
#
# 选项：
#   --version <版本>   装哪一版（默认最新一版）
#   --dir <目录>       装到哪里（默认 ~/.local/share/vortoone）
#   --port <端口>      本机端口（默认 8080；已经装过的以 server.env 里的为准）
#   --from <目录>      从本地目录取安装文件（离线安装、测试），不下载
#   --no-service       不登记、不启动服务，只装好（之后自己跑 <目录>/run.sh）
#   --background       不登记服务，在后台直接启动（没有 systemd 的机器、测试）；不登记每天的备份
#   --tailscale        经 Tailscale 把服务分享到你的 tailnet（HTTPS），对外地址写进 server.env
#   --domain <域名>    用你自己的域名对外：地址写进 server.env，生成 <目录>/Caddyfile（Caddy 要你自己装、自己跑）
#   --plan             只打印要做什么
#
# 整个脚本在 main 里，最后一行才调用：下载到一半断了不会执行半截。
main() {
  set -eu
  REPO=DingHappy/VortoOne
  UV_VERSION=0.12.9
  PYTHON_VERSION=3.12
  EXTRAS=llm,mcp
  VERSION='' DIR="${HOME}/.local/share/vortoone" PORT=8080 FROM='' SERVICE=1 PLAN=0 ACCESS='' DOMAIN=''
  TS_APP=/Applications/Tailscale.app/Contents/MacOS/Tailscale
  while [ $# -gt 0 ]; do
    case $1 in
      --version) VERSION=${2:?--version 后面要跟版本}; shift ;;
      --version=*) VERSION=${1#--version=} ;;
      --dir) DIR=${2:?--dir 后面要跟目录}; shift ;;
      --dir=*) DIR=${1#--dir=} ;;
      --port) PORT=${2:?--port 后面要跟端口}; shift ;;
      --port=*) PORT=${1#--port=} ;;
      --from) FROM=${2:?--from 后面要跟目录}; shift ;;
      --from=*) FROM=${1#--from=} ;;
      --no-service) SERVICE=0 ;;
      --background) SERVICE=2 ;;
      --tailscale) [ "$ACCESS" != domain ] || die "--tailscale 和 --domain 只能选一个"; ACCESS=tailscale ;;
      --domain) DOMAIN=${2:?--domain 后面要跟域名}; shift; [ "$ACCESS" != tailscale ] || die "--tailscale 和 --domain 只能选一个"; ACCESS=domain ;;
      --domain=*) DOMAIN=${1#--domain=}; [ "$ACCESS" != tailscale ] || die "--tailscale 和 --domain 只能选一个"; ACCESS=domain ;;
      --plan | --dry-run) PLAN=1 ;;
      -h | --help) sed -n '2,35p' "$0" 2>/dev/null || true; return 0 ;;
      *) die "不认识的选项：${1}（--help 看说明）" ;;
    esac
    shift
  done
  case $PORT in ''|*[!0-9]*) die "端口要是数字：$PORT" ;; esac
  [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ] || die "端口要在 1024～65535 之间：$PORT"
  [ "$(id -u)" != 0 ] || die "不要用 root 跑：VortoOne 装在你自己的用户下面，不需要 sudo"
  case $DIR in /*) ;; *) die "--dir 要是绝对路径：$DIR" ;; esac
  [ "$DIR" != / ] && [ "$DIR" != "$HOME" ] || die "--dir 不能是 / 或你的主目录本身"
  if [ "$ACCESS" = domain ]; then
    DOMAIN=$(printf '%s' "$DOMAIN" | tr 'A-Z' 'a-z' | sed 's|^https://||; s|/*$||; s|\.$||')
    domain_ok "$DOMAIN" || die "域名不对：${DOMAIN}（只写域名，例如 chat.example.com）"
  fi

  OS=$(uname -s) ARCH=$(uname -m)
  case $OS-$ARCH in
    Darwin-arm64) UV_TARGET=aarch64-apple-darwin UV_SHA=301f72afaf54060f92da7016cb0115bd077f43a9c8e39c1d8170a0bac80fd398 ;;
    Darwin-x86_64) UV_TARGET=x86_64-apple-darwin UV_SHA=e1ca175824f1056589ce9908f7631879ebc3c36535b5e63dc06510beb370b4c1 ;;
    Linux-x86_64) UV_TARGET=x86_64-unknown-linux-gnu UV_SHA=ec7a99cd05e0cd7f80243f135ce1361c76835cb0ee60055d14d20eba8eba1460 ;;
    Linux-aarch64 | Linux-arm64) UV_TARGET=aarch64-unknown-linux-gnu UV_SHA=c36fe17937ff6bd16dc42fc13854b5465999fcab2efe0af559381e945e3c6001 ;;
    *) die "这台电脑（$OS ${ARCH}）还不支持；可以用 Docker 镜像，见 deploy/docker-compose.yml" ;;
  esac

  if [ -z "$VERSION" ]; then
    if [ -n "$FROM" ]; then
      VERSION=$(cat "$FROM/VERSION" 2>/dev/null) || die "$FROM 里没有 VERSION 文件"
    else
      VERSION=$(fetch_text "https://github.com/$REPO/releases/download/server-latest/VERSION") || die "查不到最新版本（连得上 github.com 吗？）"
    fi
  fi
  VERSION=$(printf '%s' "$VERSION" | tr -d ' \r\n')
  case $VERSION in ''|*[!0-9A-Za-z.+-]*) die "版本号不对：$VERSION" ;; esac
  BASE="https://github.com/$REPO/releases/download/server-v$VERSION"
  TARGET="$DIR/versions/$VERSION"

  say "VortoOne $VERSION → ${DIR}（端口 ${PORT}，只听 127.0.0.1）"
  if [ "$PLAN" = 1 ]; then
    command -v uv >/dev/null 2>&1 || say "· 下载 uv ${UV_VERSION}（${UV_TARGET}），核对 SHA-256"
    say "· 下载 ${FROM:-$BASE} 的安装包、界面、依赖锁，按 SHA256SUMS 核对"
    say "· 用 Python $PYTHON_VERSION 装进 ${TARGET}，$DIR/current 指向它"
    [ -f "$DIR/server.env" ] || say "· 生成所有者令牌，写进 $DIR/server.env（0600）"
    [ "$SERVICE" = 1 ] && say "· 登记并启动用户服务（$(service_kind)），登记每天的备份"
    [ "$ACCESS" = tailscale ] && say "· 用 tailscale serve 把服务分享到你的 tailnet（HTTPS），对外地址写进 server.env"
    [ "$ACCESS" = domain ] && say "· 把 https://$DOMAIN 写进 server.env，生成 $DIR/Caddyfile"
    if [ -L "$DIR/current" ] && [ "$(current_version)" != "$VERSION" ]; then
      say "· 从 $(current_version) 升级：停服务、备份、换版本、自检，不过就退回"
    fi
    say "· 打印一次性的所有者认领链接"
    return 0
  fi

  umask 077
  mkdir -p "$DIR/versions" "$DIR/home" "$DIR/downloads"
  UV=$(find_uv)

  # ── 安装文件 ──
  WORK="$DIR/downloads/$VERSION"
  rm -rf -- "${DIR:?}/downloads/${VERSION:?}"
  mkdir -p "$WORK"
  WHEEL="vortocode-$VERSION-py3-none-any.whl"
  for name in SHA256SUMS "$WHEEL" "vortoone-web-$VERSION.tar.gz" constraints.txt; do
    if [ -n "$FROM" ]; then cp "$FROM/$name" "$WORK/$name" || die "$FROM 里没有 $name"
    else fetch "$BASE/$name" "$WORK/$name" || die "下载 $name 失败"; fi
  done
  for name in "$WHEEL" "vortoone-web-$VERSION.tar.gz" constraints.txt; do
    want=$(awk -v n="$name" '$2 == n || $2 == "*"n {print $1}' "$WORK/SHA256SUMS")
    [ -n "$want" ] || die "SHA256SUMS 里没有 $name"
    [ "$(sha256 "$WORK/$name")" = "$want" ] || die "$name 的 SHA-256 对不上，停下（文件可能被换过）"
  done
  say "✓ 安装文件已核对"

  # ── 装到 versions/<版本> ──
  # 直接装在最终位置（venv 里的脚本写死了自己的路径，装完不能再改名）；装完才写 .complete，没有它的当没装好、重装
  if [ ! -f "$TARGET/.complete" ]; then
    rm -rf -- "${DIR:?}/versions/${VERSION:?}"
    "$UV" venv -q --python "$PYTHON_VERSION" "$TARGET"
    "$UV" pip install -q --python "$TARGET/bin/python" --constraint "$WORK/constraints.txt" "$WORK/$WHEEL[$EXTRAS]"
    mkdir -p "$TARGET/web"
    tar -xzf "$WORK/vortoone-web-$VERSION.tar.gz" -C "$TARGET/web"
    [ -f "$TARGET/web/index.html" ] || die "界面包里没有 index.html"
    "$TARGET/bin/vc" --help >/dev/null 2>&1 || die "装好的 vc 跑不起来"
    printf '%s\n' "$VERSION" > "$TARGET/.complete"
  fi
  say "✓ 已装好 $VERSION"

  # ── 配置与启动脚本 ──
  [ -f "$DIR/server.env" ] || write_server_env
  PORT=$(sed -n 's/^VORTOONE_PORT=//p' "$DIR/server.env" | tail -1)
  case $PORT in ''|*[!0-9]*) PORT=8080 ;; esac
  write_scripts

  # ── 对外的地址：在启动之前写进 server.env，服务一起来就用它 ──
  case $ACCESS in
    tailscale)
      if tailscale_share; then say "✓ 已分享到你的 Tailscale 网络：$SHARED"
      else say "⚠ 没有分享到 Tailscale：$WHY"; fi ;;
    domain) use_domain && say "✓ 对外地址：https://${DOMAIN}（还要你自己跑反向代理，见最后的说明）" ;;
  esac

  # ── 先登记认领状态，再启动新服务（owner-key 不是已认领的证明） ──
  URL=$(sed -n 's/^VORTOONE_PUBLIC_URL=//p' "$DIR/server.env" | tail -1)
  [ -n "$URL" ] || URL="http://127.0.0.1:$PORT"
  CLAIM=$(cd "$DIR/home" && "$TARGET/bin/vc" owner-claim --url "$URL" 2>/dev/null || true)
  LINK=$(printf '%s' "$CLAIM" | sed -n 's/.*"link": *"\([^"]*\)".*/\1/p')

  # ── 换到这一版：第一次装直接用；升级要先备份，自检不过就退回 ──
  PREVIOUS=$(current_version)
  if [ -z "$PREVIOUS" ] || [ "$PREVIOUS" = "$VERSION" ] || [ ! -f "$DIR/versions/$PREVIOUS/.complete" ]; then
    ln -sfn "versions/$VERSION" "$DIR/current"
    if [ "$SERVICE" != 0 ]; then
      start_server || die "服务启动失败：${WHY:-服务管理器没有完成启动}；看 $DIR/server.log"
      self_check || die "${WHY}；看 $DIR/server.log"
      say "✓ 服务已启动：http://127.0.0.1:$PORT"
    fi
  else
    upgrade "$PREVIOUS"
  fi

  say ""
  if [ -n "$LINK" ]; then
    say "所有者认领链接（24 小时内有效，只能用一次；第一个打开的人成为所有者）："
    say ""
    say "    $LINK"
    say ""
    case $URL in
      http://127.0.0.1:*) say "在这台电脑的浏览器里打开它，填名字、邮箱和密码。链接别发给别人。" ;;
      *) say "在你自己的电脑或手机的浏览器里打开它，填名字、邮箱和密码。链接别发给别人。" ;;
    esac
  else
    say "这个家已经有所有者了。忘了密码：cd $DIR/home && $DIR/current/bin/vc owner-claim --reset"
  fi
  say ""
  access_help
  [ "$SERVICE" != 0 ] || say "没有启动：自己跑 $DIR/run.sh。"
  [ "$SERVICE" = 1 ] || say "没有登记每天的备份：可以用 cron 每天跑一次 $DIR/backup.sh。"
}

say() { printf '%s\n' "$*"; }
die() { printf 'VortoOne 安装：%s\n' "$*" >&2; exit 1; }

fetch() { curl -fsSL --proto '=https' --tlsv1.2 --retry 2 -o "$2" "$1"; }
fetch_text() { curl -fsSL --proto '=https' --tlsv1.2 --retry 2 "$1"; }

sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'
  else shasum -a 256 "$1" | awk '{print $1}'; fi
}

random_hex() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }

service_kind() { [ "$(uname -s)" = Darwin ] && echo "launchd" || echo "systemd --user"; }

current_version() { readlink "$DIR/current" 2>/dev/null | sed -n 's|^versions/||p'; }

now_iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# 有 uv 就用；没有就把固定版本下载到 <目录>/tools，核对 SHA-256 后再用
find_uv() {
  if command -v uv >/dev/null 2>&1; then command -v uv; return; fi
  tools="$DIR/tools/uv-$UV_VERSION"
  if [ ! -x "$tools/uv" ]; then
    tmp="$DIR/downloads/uv-$UV_VERSION.tar.gz"
    fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UV_TARGET.tar.gz" "$tmp" \
      || die "下载 uv 失败"
    [ "$(sha256 "$tmp")" = "$UV_SHA" ] || die "uv 的 SHA-256 对不上，停下"
    mkdir -p "$tools"
    tar -xzf "$tmp" -C "$tools" --strip-components 1
    rm -f -- "$tmp"
  fi
  echo "$tools/uv"
}

# ── 别的设备怎么连进来：Tailscale 或自己的域名。服务本身一直只听 127.0.0.1 ──

# 只认像样的主机名：字母、数字、连字符、点；至少两段；不超长。
domain_ok() {
  case $1 in ''|*[!a-z0-9.-]*|.*|*..*|*.) return 1 ;; esac
  case $1 in *.*) ;; *) return 1 ;; esac
  [ ${#1} -le 253 ] || return 1
  printf '%s\n' "$1" | tr '.' '\n' | while IFS= read -r label; do
    case $label in ''|-*|*-) exit 1 ;; esac
    [ ${#label} -le 63 ] || exit 1
  done
}

# server.env 里的一项：有就原地改，没有就加在最后；文件一直是 0600。
set_env() {
  env_tmp="$DIR/server.env.new"
  ( umask 077
    if grep -q "^$1=" "$DIR/server.env"; then
      sed "s|^$1=.*|$1=$2|" "$DIR/server.env"
    else
      cat "$DIR/server.env"; printf '%s=%s\n' "$1" "$2"
    fi > "$env_tmp" ) && chmod 600 "$env_tmp" && mv "$env_tmp" "$DIR/server.env"
}

# Tailscale 的命令行：PATH 里的，或 Mac App 里带的那一个。
find_tailscale() {
  TS=$(command -v tailscale 2>/dev/null || true)
  [ -n "$TS" ] || { [ -x "${TS_APP:-}" ] && TS=$TS_APP; } || true
  [ -n "$TS" ]
}
ts() { TAILSCALE_BE_CLI=1 "$TS" "$@" </dev/null; }

# 这台电脑在 tailnet 里的名字（box.tail1234.ts.net）；没连上就是空。JSON 交给装好的 Python 读。
ts_device() {
  ts status --json 2>/dev/null | "$TARGET/bin/python" -I -c '
import json, re, sys
try:
    status = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
name = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
plain = 0 < len(name) <= 253 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in name.split("."))
print(name if status.get("BackendState") == "Running" and plain else "")
' 2>/dev/null || true
}

# 用哪个 HTTPS 端口：443，除非这台设备在 443 上已经在分享别的东西（那就 8443）；都被占了是空。
ts_port() {
  ts serve status --json 2>/dev/null | "$TARGET/bin/python" -I -c '
import json, sys
device, target = sys.argv[1], sys.argv[2]
try:
    serve = json.load(sys.stdin) or {}
except ValueError:
    serve = {}
def taken(port):
    web = (serve.get("Web") or {}).get(f"{device}:{port}")
    if web is None:
        return str(port) in (serve.get("TCP") or {})
    handlers = (web.get("Handlers") or {}).values()
    return any(str(h.get("Proxy") or "").rstrip("/") != target for h in handlers)
print(next((p for p in (443, 8443) if not taken(p)), ""))
' "$1" "$2" 2>/dev/null || true
}

# 经 tailscale serve 把 http://127.0.0.1:<端口> 分享到 tailnet（只在这个人的 tailnet 里、走 HTTPS），
# 对外地址写进 server.env。tailnet 里没开 HTTPS 时 Tailscale 给一个管理页地址并一直等：转告，最多等 10 分钟。
tailscale_share() {
  WHY='' SHARED=''
  find_tailscale || { WHY="这台电脑没装 Tailscale。到 https://tailscale.com/download 装好并登录，再加 --tailscale 跑一次安装命令"; return 1; }
  ts_device=$(ts_device)
  [ -n "$ts_device" ] || { WHY="Tailscale 没连上。先登录（Linux：sudo tailscale up；Mac：点菜单栏里的 Tailscale 连上），再加 --tailscale 跑一次安装命令"; return 1; }
  ts_target="http://127.0.0.1:$PORT"
  ts_https=$(ts_port "$ts_device" "$ts_target")
  [ -n "$ts_https" ] || { WHY="这台电脑在 Tailscale 里的 443 和 8443 都在分享别的东西（tailscale serve status 看一眼）"; return 1; }
  ts_log=$(mktemp "${TMPDIR:-/tmp}/vortoone-tailscale.XXXXXX") || { WHY="建不了临时文件"; return 1; }
  # 直接起程序（不经 ts 函数），$! 才是 tailscale 自己，超时能停掉它
  TAILSCALE_BE_CLI=1 "$TS" serve --bg "--https=$ts_https" "$ts_target" < /dev/null > "$ts_log" 2>&1 &
  ts_pid=$! ts_waited=0 ts_asked=''
  while process_running "$ts_pid"; do
    if [ -z "$ts_asked" ]; then
      ts_asked=$(grep -o 'https://login\.tailscale\.com/[^ )]*' "$ts_log" 2>/dev/null | head -1 | sed 's/[.,)]*$//')
      [ -z "$ts_asked" ] || say "Tailscale 要先在你的网络里打开 HTTPS：在浏览器里打开 $ts_asked ，打开后这里会自己接着做（最多等 10 分钟）"
    fi
    ts_limit=30; [ -z "$ts_asked" ] || ts_limit=600
    if [ "$ts_waited" -ge "$ts_limit" ]; then
      kill "$ts_pid" 2>/dev/null || true; wait "$ts_pid" 2>/dev/null || true
      WHY="等 Tailscale 太久没有结果${ts_asked:+（HTTPS 还没打开：${ts_asked}）}，弄好后加 --tailscale 再跑一次安装命令"
      rm -f -- "$ts_log"; return 1
    fi
    sleep 1; ts_waited=$((ts_waited + 1))
  done
  if wait "$ts_pid"; then ts_rc=0; else ts_rc=$?; fi
  ts_said=$(tr 'A-Z' 'a-z' < "$ts_log" 2>/dev/null || true)
  rm -f -- "$ts_log"
  if [ "$ts_rc" != 0 ]; then
    case $ts_said in
      *"access denied"*|*operator*|*"permission denied"*)
        WHY="Tailscale 不让这个用户改分享设置。跑一次 sudo tailscale set --operator=$(id -un)，再加 --tailscale 跑一次安装命令" ;;
      *https*"not enabled"*|*certificate*|*login.tailscale.com*)
        WHY="你的 Tailscale 网络还没打开 HTTPS。到 ${ts_asked:-https://login.tailscale.com/admin/dns} 打开，再加 --tailscale 跑一次安装命令" ;;
      *) WHY="Tailscale 没能分享：$(printf '%s' "$ts_said" | tail -2 | tr '\n' ' ')" ;;
    esac
    return 1
  fi
  if [ "$ts_https" = 443 ]; then SHARED="https://$ts_device"; else SHARED="https://$ts_device:$ts_https"; fi
  set_env VORTOONE_PUBLIC_URL "$SHARED" || { WHY="写不进 $DIR/server.env"; return 1; }
}

# 自己的域名：地址写进 server.env，生成一份 Caddy 配置。装 Caddy、开 80/443 要 sudo，留给人自己做。
use_domain() {
  set_env VORTOONE_PUBLIC_URL "https://$DOMAIN" || die "写不进 $DIR/server.env"
  cat > "$DIR/Caddyfile" <<EOF
# VortoOne 用你自己的域名对外。Caddy 自动申请和续期 HTTPS 证书，再转给只听本机的 VortoOne。
# 前提：$DOMAIN 的 DNS 指到这台电脑的公网地址，路由器把 80 和 443 转到这台电脑。
$DOMAIN {
	encode zstd gzip
	reverse_proxy 127.0.0.1:$PORT
}
EOF
}

# 安装结束时：别的设备怎么连进来。
access_help() {
  public=$(sed -n 's/^VORTOONE_PUBLIC_URL=//p' "$DIR/server.env" | tail -1)
  case $public in
    https://*.ts.net|https://*.ts.net:*)
      say "手机、别的电脑和你邀请的人：连 ${public}（只在你的 Tailscale 网络里能打开）。"
      say "成员要先加入你的 Tailscale 网络，或者在 Tailscale 里把这台电脑分享给他。"
      return 0 ;;
    https://*)
      say "对外地址：${public}。"
      [ -f "$DIR/Caddyfile" ] || return 0
      say "还差反向代理，用你自己的 sudo 做一次："
      say "  1. 装 Caddy：https://caddyserver.com/docs/install"
      say "  2. 把 $DIR/Caddyfile 的内容放进 /etc/caddy/Caddyfile，再 sudo systemctl reload caddy"
      say "     （macOS 或没有 systemd：sudo caddy run --config $DIR/Caddyfile）"
      say "反向代理弄好后，上面的认领链接才打得开；过期了就 cd $DIR/home && $DIR/current/bin/vc owner-claim 再开一个。"
      return 0 ;;
  esac
  say "现在只有这台电脑能连。让手机、别的电脑和成员连进来，二选一，再跑一次安装命令："
  if find_tailscale; then
    if [ -n "$(ts_device)" ]; then
      say "  · 加 --tailscale（推荐）：这台电脑已经连上 Tailscale，分享只在你的 Tailscale 网络里"
    else
      say "  · 加 --tailscale（推荐）：这台电脑装了 Tailscale 但没连上，先登录"
    fi
  else
    say "  · 加 --tailscale（推荐，免费）：先到 https://tailscale.com/download 装好 Tailscale 并登录"
  fi
  say "    想让 Desktop 自己找到它，先在 Tailscale 里把这台电脑改名为 vortoone"
  say "  · 加 --domain <你的域名>：用自己的域名对外，会生成一份 Caddy 配置"
}

# 第一次装时生成 server.env。已经有的不动：用户改过的设置和所有者令牌都在里面。
write_server_env() {
  {
    echo "# VortoOne 服务的设置。所有者令牌只在这里：别给别人看。改完重启服务生效。"
    echo "VORTOONE_API_TOKEN=$(random_hex)"
    echo "VORTOONE_PORT=$PORT"
    echo "# 别的设备经 Tailscale 连进来时，填它在 tailnet 里的地址，例如 https://vortoone.tail1234.ts.net"
    echo "VORTOONE_PUBLIC_URL="
    echo "# 模型：OpenAI 兼容的地址和密钥（也可以以后在界面里填）"
    echo "OPENAI_BASE_URL="
    echo "OPENAI_API_KEY="
    echo "# 例行工作和定时任务：常开的电脑就是为了让它们在 Desktop 关着时也照常跑。改成 0 就全部停下。"
    echo "VORTOONE_CRON=1"
    echo "# 心跳：助理定期按检查单（.vortoone/HEARTBEAT.md）值班，会持续用模型额度，默认不开。要开改成 1。"
    echo "VORTOONE_HEARTBEAT=0"
  } > "$DIR/server.env"
  chmod 600 "$DIR/server.env"
}

write_scripts() {
  cat > "$DIR/run.sh" <<EOF
#!/bin/sh
# 启动 VortoOne 服务（用户服务调用它；也可以手动跑）。设置在 server.env。
set -eu
cd "$DIR/home"
set -a
. "$DIR/server.env"
set +a
[ -n "\${VORTOONE_PUBLIC_URL:-}" ] || unset VORTOONE_PUBLIC_URL
# 凭据加密的主密钥：在家目录外（docs/CREDENTIAL_ENCRYPTION.md），第一次启动时生成。它不进家备份，要另外保管。
export VORTOONE_MASTER_KEY_FILE="\${VORTOONE_MASTER_KEY_FILE:-$DIR/master.key}"
# 团队工作空间：和 Desktop 本机的服务一样按通用范围运行（agent 派活、频道接续、话题目标都靠它）；
# 不按项目范围给主助理仓库和宿主命令工具。
export VORTOONE_WORKSPACE_SCOPE=general
export VORTOONE_APP_UI_DIR="$DIR/current/web"
export VORTOONE_UPGRADE_FILE="$DIR/upgrade.json"
exec "$DIR/current/bin/vc" server --host 127.0.0.1 --port "\${VORTOONE_PORT:-$PORT}"
EOF
  cat > "$DIR/backup.sh" <<EOF
#!/bin/sh
# 备份这个家到 $DIR/backups，只留最新 7 份（每天 3:30 跑一次；也可以手动跑）。
set -eu
cd "$DIR/home"
exec "$DIR/current/bin/vc" home-backup --dir "$DIR/backups" --keep 7 --reason "\${1:-daily}"
EOF
  chmod 700 "$DIR/run.sh" "$DIR/backup.sh"
}

# 升级和回退都必须先确认进程退出；任何失败都留下阶段，不能把受理启动当成升级成功。
upgrade() {
  from=$1 saved=''
  say "从 $from 升级到 ${VERSION}："
  if [ "$SERVICE" != 0 ] && ! stop_server; then
    record false "$from" "${WHY}" "" stop_old_failed
    die "旧服务没有确认停止，没有切换版本：${WHY}"
  fi
  if backup_result=$(cd "$DIR/home" && "$TARGET/bin/vc" home-backup --dir "$DIR/backups" --keep 7 --reason upgrade 2>/dev/null); then
    saved=$(printf '%s' "$backup_result" | sed -n 's/.*"path": *"\([^"]*\)".*/\1/p')
  fi
  if [ -z "$saved" ]; then
    why="升级前的备份没做成，没有切换版本"
    stage=backup_failed
    if [ "$SERVICE" != 0 ]; then
      if ! start_server || ! self_check "$from"; then
        why="${why}；旧服务未恢复：${WHY}"
        stage=backup_failed_restart_failed
      fi
    fi
    record false "$from" "$why" "" "$stage"
    die "${why}（版本仍是 ${from}）"
  fi
  say "✓ 升级前已备份：$saved"
  if ! ln -sfn "versions/$VERSION" "$DIR/current"; then
    record false "$from" "切换版本指向失败，服务保持停止" "$saved" switch_failed
    die "切换版本指向失败；备份在 ${saved}，请检查 current 后手动启动"
  fi
  if [ "$SERVICE" = 0 ]; then
    record true "$from" "" "$saved" not_started
    say "✓ 已换到 ${VERSION}；没有启动服务，下次启动生效。不行就 ln -sfn versions/$from $DIR/current 退回"
    return 0
  fi
  if ! start_server; then
    why="新版本启动失败：${WHY:-服务管理器没有完成启动}"
    failure_stage=start_failed
  elif self_check; then
    record true "$from" "" "$saved" completed
    # 服务已经起来了，自己读不到这次的结果：直接写进它的通知（和它启动时读的是同一段程序）
    (cd "$DIR/home" && VORTOONE_UPGRADE_FILE="$DIR/upgrade.json" "$TARGET/bin/python" -c \
      'import os; from src.scheduling.upgrade_notice import report; report(os.getcwd())' >/dev/null 2>&1) || true
    prune "$from"
    say "✓ 已升级到 ${VERSION}，服务在 http://127.0.0.1:$PORT"
    return 0
  else
    why=$WHY
    failure_stage=self_check_failed
  fi
  say "✗ 新版本未通过（${why}），准备退回 $from 和升级前的数据"
  if ! stop_server; then
    record false "$from" "${why}；回退中止：${WHY}" "$saved" rollback_stop_failed "$failure_stage"
    die "回退中止：没有确认新服务退出，未恢复数据。${WHY}"
  fi
  if ! ln -sfn "versions/$from" "$DIR/current"; then
    record false "$from" "${why}；回退时切换版本指向失败" "$saved" rollback_switch_failed "$failure_stage"
    die "回退未完成：切换旧版本失败，服务保持停止；备份在 $saved"
  fi
  if ! (cd "$DIR/home" && { "$DIR/versions/$from/bin/vc" home-restore "$saved" >/dev/null 2>&1 \
                            || "$TARGET/bin/vc" home-restore "$saved" >/dev/null 2>&1; }); then
    record false "$from" "${why}；恢复升级前的数据失败，服务保持停止" "$saved" rollback_restore_failed "$failure_stage"
    die "回退未完成：数据恢复失败，服务保持停止；备份在 $saved"
  fi
  # 先记成「已退回」再启动旧版本：它启动时读到这条，告诉所有者；起不来或自检不过再改记
  record false "$from" "$why" "$saved" rolled_back "$failure_stage"
  if ! start_server; then
    record false "$from" "${why}；旧版本启动失败：${WHY}" "$saved" rollback_start_failed "$failure_stage"
    die "旧版本和数据已恢复，但服务启动失败：${WHY}"
  fi
  if ! self_check "$from"; then
    record false "$from" "${why}；旧版本自检失败：${WHY}" "$saved" rollback_check_failed "$failure_stage"
    die "旧版本和数据已恢复，但服务自检未通过：${WHY}"
  fi
  die "升级到 $VERSION 失败，已退回 ${from}。原因：${why}（详见 $DIR/server.log 和 $DIR/upgrade.json）"
}

# 健康与版本查询共用同一个截止时间；每一次 curl 也有限时，接上却不响应的服务不能拖住回退。
probe() {
  probe_left=$(($2 - $(date +%s)))
  [ "$probe_left" -gt 0 ] || return 1
  [ "$probe_left" -le 2 ] || probe_left=2
  curl -fsS --noproxy '*' --connect-timeout "$probe_left" --max-time "$probe_left" "$1"
}

self_check() {
  WHY=""
  expected=${1:-$VERSION}
  check_deadline=$(($(date +%s) + ${READY_TIMEOUT:-60}))
  if ! wait_ready "$check_deadline"; then
    if [ "$SERVICE" = 2 ] && [ ! -f "$DIR/server.pid" ]; then WHY="服务启动后就退出了"
    else WHY="服务没有在 ${READY_TIMEOUT:-60} 秒内应答"; fi
    return 1
  fi
  if ! instance=$(probe "http://127.0.0.1:$PORT/api/instance" "$check_deadline" 2>/dev/null); then
    WHY="版本自检请求失败或超过限定时间"
    return 1
  fi
  reported=$(printf '%s' "$instance" | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p')
  [ "$reported" = "$expected" ] || { WHY="服务报的版本是 ${reported:-没有}，不是 $expected"; return 1; }
}

# 用已安装解释器写 JSON，路径和错误消息中的引号、反斜杠也必须保真。
record() {
  "$TARGET/bin/python" - "$DIR/upgrade.json" "$1" "$2" "$VERSION" "$3" "$4" "${5:-completed}" "${6:-}" <<'PY_RECORD'
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
path, ok, old, new, reason, backup, stage, failure_stage = sys.argv[1:]
target = Path(path)
temporary = target.with_suffix('.json.part')
with temporary.open('w', encoding='utf-8') as handle:
    os.chmod(temporary, 0o600)
    json.dump({'ok': ok == 'true', 'from': old, 'to': new,
               'at': datetime.now(timezone.utc).isoformat(), 'reason': reason,
               'backup': backup, 'stage': stage, 'failure_stage': failure_stage},
              handle, ensure_ascii=False)
    handle.write('\n')
os.replace(temporary, target)
PY_RECORD
}

# 只留现在的和刚升级前的那个版本
prune() {
  for old in "$DIR"/versions/*; do
    [ -d "$old" ] || continue
    name=${old##*/}
    [ "$name" = "$VERSION" ] || [ "$name" = "$1" ] || rm -rf -- "${DIR:?}/versions/${name:?}"
  done
}

wait_ready() {
  ready_deadline=${1:-$(($(date +%s) + ${READY_TIMEOUT:-60}))}
  while [ "$(date +%s)" -lt "$ready_deadline" ]; do
    if [ "$SERVICE" = 2 ] && [ -f "$DIR/server.pid" ] && ! process_running "$(cat "$DIR/server.pid")"; then
      rm -f -- "$DIR/server.pid"
      return 1
    fi
    probe "http://127.0.0.1:$PORT/api/health/quick" "$ready_deadline" >/dev/null 2>&1 && return 0
    [ "$(date +%s)" -lt "$ready_deadline" ] || break
    sleep 0.2
  done
  return 1
}

start_server() {
  WHY=""
  case $SERVICE in
    2)
      stop_server || return 1
      nohup "$DIR/run.sh" >> "$DIR/server.log" 2>&1 &
      echo $! > "$DIR/server.pid" || { WHY="无法记录后台服务的 PID"; return 1; } ;;
    1) install_service || { WHY="${WHY:-服务管理器没有完成启动}"; return 1; } ;;
  esac
}

process_running() {
  case $1 in ''|*[!0-9]*) return 1 ;; esac
  [ "$1" -gt 1 ] || return 1
  kill -0 "$1" 2>/dev/null || return 1
  # 已退出、等待父进程回收的 zombie 不会继续写数据。
  process_status=$(ps -o stat= -p "$1" 2>/dev/null | tr -d ' ') || return 0
  case $process_status in Z*) return 1 ;; esac
  return 0
}

wait_stopped() {
  stop_deadline=$(($(date +%s) + ${STOP_TIMEOUT:-30}))
  while process_running "$1"; do
    [ "$(date +%s)" -lt "$stop_deadline" ] || { WHY="进程 $1 在 ${STOP_TIMEOUT:-30} 秒内没有退出"; return 1; }
    sleep 0.2
  done
}

bootout_job() {
  launch_domain="gui/$(id -u)"
  launch_job="$launch_domain/$1"
  launchctl print "$launch_domain" >/dev/null 2>&1 || { WHY="无法查询 launchd 用户服务"; return 1; }
  if launch_details=$(launchctl print "$launch_job" 2>/dev/null); then
    launch_pid=$(printf '%s\n' "$launch_details" | sed -n 's/^[[:space:]]*pid = \([0-9]*\).*$/\1/p' | head -1)
    launchctl bootout "$launch_job" >/dev/null 2>&1 || { WHY="launchd 没有停止 $1"; return 1; }
    [ -z "$launch_pid" ] || wait_stopped "$launch_pid" || return 1
  else
    launch_query_status=$?
    # launchctl 对“服务未注册”返回 113；其他错误不能当作已经停止。
    [ "$launch_query_status" = 113 ] || { WHY="无法确认 launchd 服务 $1 的状态（查询退出码 ${launch_query_status}）"; return 1; }
  fi
  return 0
}

stop_server() {
  WHY=""
  case $SERVICE in
    2)
      if [ -f "$DIR/server.pid" ]; then
        stop_pid=$(cat "$DIR/server.pid") || { WHY="读不出后台服务的 PID"; return 1; }
        case $stop_pid in ''|*[!0-9]*) WHY="后台服务 PID 无效，保留 server.pid"; return 1 ;; esac
        [ "$stop_pid" -gt 1 ] || { WHY="后台服务 PID 无效，保留 server.pid"; return 1; }
        if process_running "$stop_pid"; then
          kill "$stop_pid" 2>/dev/null || { WHY="无法停止后台进程 $stop_pid"; return 1; }
          wait_stopped "$stop_pid" || return 1
        fi
        rm -f -- "$DIR/server.pid" || return 1
      fi ;;
    1)
      if [ "$(uname -s)" = Darwin ]; then
        bootout_job com.vorto.vortoone.server || return 1
      else
        systemctl --user stop vortoone.service >/dev/null 2>&1 || { WHY="systemd 没有完成停止服务"; return 1; }
        stopped_state=$(systemctl --user show vortoone.service -p ActiveState --value 2>/dev/null) \
          || { WHY="无法确认 systemd 服务已停止"; return 1; }
        stopped_pid=$(systemctl --user show vortoone.service -p MainPID --value 2>/dev/null) \
          || { WHY="无法确认 systemd 服务进程已退出"; return 1; }
        case "$stopped_state:$stopped_pid" in inactive:0|failed:0) ;; *) WHY="systemd 服务仍未停止（${stopped_state}，PID ${stopped_pid}）"; return 1 ;; esac
      fi ;;
  esac
  return 0
}

install_service() {
  if [ "$(uname -s)" = Darwin ]; then
    agents="$HOME/Library/LaunchAgents"
    mkdir -p "$agents" || return 1
    cat > "$agents/com.vorto.vortoone.server.plist" <<EOF || return 1
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.vorto.vortoone.server</string>
  <key>ProgramArguments</key><array><string>$DIR/run.sh</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$DIR/server.log</string>
  <key>StandardErrorPath</key><string>$DIR/server.log</string>
</dict>
</plist>
EOF
    cat > "$agents/com.vorto.vortoone.backup.plist" <<EOF || return 1
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.vorto.vortoone.backup</string>
  <key>ProgramArguments</key><array><string>$DIR/backup.sh</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>$DIR/backup.log</string>
  <key>StandardErrorPath</key><string>$DIR/backup.log</string>
</dict>
</plist>
EOF
    for label in server backup; do
      bootout_job "com.vorto.vortoone.$label" || return 1
      launchctl bootstrap "gui/$(id -u)" "$agents/com.vorto.vortoone.$label.plist" \
        || { WHY="launchd 没有启动 $label"; return 1; }
    done
  else
    command -v systemctl >/dev/null 2>&1 || { WHY="没有 systemd：加 --background 或 --no-service"; return 1; }
    units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    mkdir -p "$units" || return 1
    cat > "$units/vortoone.service" <<EOF || return 1
[Unit]
Description=VortoOne server
After=network-online.target

[Service]
ExecStart=$DIR/run.sh
Restart=on-failure
RestartSec=5
UMask=0077
StandardOutput=append:$DIR/server.log
StandardError=append:$DIR/server.log

[Install]
WantedBy=default.target
EOF
    cat > "$units/vortoone-backup.service" <<EOF || return 1
[Unit]
Description=VortoOne daily backup

[Service]
Type=oneshot
ExecStart=$DIR/backup.sh
UMask=0077
Nice=10
StandardOutput=append:$DIR/backup.log
StandardError=append:$DIR/backup.log
EOF
    cat > "$units/vortoone-backup.timer" <<EOF || return 1
[Unit]
Description=VortoOne daily backup

[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
    systemctl --user daemon-reload || { WHY="systemd 重载服务配置失败"; return 1; }
    systemctl --user enable --now vortoone-backup.timer >/dev/null || { WHY="systemd 登记备份定时器失败"; return 1; }
    systemctl --user enable vortoone.service >/dev/null || { WHY="systemd 登记服务失败"; return 1; }
    systemctl --user restart vortoone.service || { WHY="systemd 启动服务失败"; return 1; }
    if command -v loginctl >/dev/null 2>&1 && [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" != yes ]; then
      say "提示：要让它在你没登录时也运行，跑一次 sudo loginctl enable-linger $(id -un)"
    fi
  fi
}

main "$@"
