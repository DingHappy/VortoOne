import type { RemoteAccessMode } from "@vortoone/client";
import { useRemoteAccess, useUpdateRemoteAccess } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Card, CardHeader, Chip, Input, Segmented } from "@vortoone/ui";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useComputerEdition } from "@/components/WorkspaceComputer";
import { useToast } from "@/lib/toast";

/**
 * Settings › Devices (Owner, self-hosted / personal Mac):
 * Configure zero-bandwidth-cost remote HTTPS access via Cloudflare Tunnel (Quick or Named),
 * Tailscale Funnel, or a custom HTTPS reverse proxy. Updates `phoneSignIn` and syncs the
 * live HTTPS endpoint to the thin login platform automatically.
 */
export function RemoteAccessCard() {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const edition = useComputerEdition(org.id);
  const toast = useToast();
  const eligible = org.role === "owner" && edition !== "cloud";
  const remote = useRemoteAccess(org.id, eligible);
  const update = useUpdateRemoteAccess(org.id);

  const [mode, setMode] = useState<RemoteAccessMode>("off");
  const [origin, setOrigin] = useState("");
  const [token, setToken] = useState("");
  const [clearToken, setClearToken] = useState(false);

  const data = remote.data;
  useEffect(() => {
    if (!data) return;
    setMode(data.mode);
    setOrigin(data.publicOrigin ?? "");
    setToken("");
    setClearToken(false);
  }, [data]);

  if (!eligible || !data) return null;

  const isRunning = data.mode !== "off" && Boolean(data.effectiveOrigin || data.tunnelRunning);
  const statusChip =
    data.tunnelStatus === "error"
      ? { tone: "waiting" as const, label: zh ? "隧道异常" : "Tunnel error" }
      : isRunning
        ? { tone: "done" as const, label: zh ? "远程访问已开启" : "Remote access active" }
        : { tone: "neutral" as const, label: zh ? "仅本机局域网" : "Local network only" };

  const copyOrigin = async () => {
    if (!data.effectiveOrigin) return;
    try {
      await navigator.clipboard.writeText(data.effectiveOrigin);
      toast.show(zh ? "已复制公网 HTTPS 地址" : "Copied public HTTPS origin");
    } catch {
      toast.show(zh ? "复制失败，请手动复制" : "Could not copy origin", "error");
    }
  };

  const submit = (overrideMode?: RemoteAccessMode) => {
    const nextMode = overrideMode ?? mode;
    update.mutate(
      {
        mode: nextMode,
        publicOrigin: nextMode === "off" ? null : origin.trim() || null,
        cloudflareToken: nextMode === "cloudflare" && token.trim() ? token.trim() : null,
        clearCloudflareToken: clearToken,
        startTunnel: nextMode === "cloudflare",
      },
      {
        onSuccess: (next) => {
          setToken("");
          setClearToken(false);
          toast.show(
            next.mode === "off"
              ? zh
                ? "已关闭远程访问"
                : "Remote access turned off"
              : zh
                ? "远程访问已更新并同步至手机目录"
                : "Remote access saved and synced",
          );
        },
        onError: (err) => {
          toast.show(
            errorText(t, err, i18n.language) || (zh ? "保存远程访问配置失败" : "Could not update remote access"),
            "error",
          );
        },
      },
    );
  };

  return (
    <Card aria-labelledby="remote-access-title">
      <CardHeader
        id="remote-access-title"
        icon="link"
        title={zh ? "外网与手机远程访问" : "Remote & Mobile HTTPS Access"}
        action={<Chip tone={statusChip.tone}>{statusChip.label}</Chip>}
      />
      <div className="stack-4" style={{ gap: 12, padding: "4px 16px 16px" }}>
        <p className="small muted" style={{ margin: 0 }}>
          {zh
            ? "离开家里 Wi-Fi 后，让手机 App 通过公网 HTTPS 直连这台电脑或 VPS。数据始终保留在本地，不经过官方中转。"
            : "Reach this Home over HTTPS from your iPhone outside local Wi-Fi. Data stays on your machine with zero official bandwidth relay."}
        </p>

        {data.effectiveOrigin && (
          <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <span className="small muted">{zh ? "当前入口：" : "Active URL:"}</span>
            <code style={{ fontSize: 12.5 }}>{data.effectiveOrigin}</code>
            <Button size="sm" variant="ghost" onClick={() => void copyOrigin()}>
              {zh ? "复制" : "Copy"}
            </Button>
          </div>
        )}

        {data.tunnelError && <Alert>{data.tunnelError}</Alert>}

        <Segmented
          label={zh ? "远程访问模式" : "Remote access mode"}
          value={mode}
          onValueChange={(v) => setMode(v)}
          options={[
            { value: "off" as const, label: zh ? "关闭" : "Off" },
            { value: "cloudflare" as const, label: "Cloudflare" },
            { value: "tailscale" as const, label: "Tailscale" },
            { value: "custom" as const, label: zh ? "自定义 HTTPS" : "Custom HTTPS" },
          ]}
        />

        {mode === "cloudflare" && (
          <div className="stack-4" style={{ gap: 10 }}>
            {!data.tools.cloudflared && (
              <Alert>
                {zh
                  ? "未检测到本机 cloudflared。macOS 请先在终端运行 brew install cloudflared，再回来一键启动。"
                  : "cloudflared was not found on this machine. Install it first (e.g. brew install cloudflared), then start the tunnel here."}
              </Alert>
            )}
            <p className="small muted" style={{ margin: 0 }}>
              {zh
                ? "留空域名与令牌即可一键启动免费 Quick Tunnel（自动分配 https://*.trycloudflare.com）；若已绑定自有域名，填入 Named Tunnel 域名和令牌即可固定地址。"
                : "Leave domain and token empty for a zero-config Quick Tunnel, or enter your Named Tunnel HTTPS domain and token for a fixed URL."}
            </p>
            <Input
              value={origin}
              onChange={(e) => setOrigin(e.target.value)}
              placeholder={zh ? "可选：固定域名（如 https://home.yourdomain.com）" : "Optional fixed URL (https://home.yourdomain.com)"}
              aria-label={zh ? "Cloudflare 固定 HTTPS 域名" : "Cloudflare fixed HTTPS origin"}
            />
            <Input
              type="password"
              value={token}
              onChange={(e) => {
                setToken(e.target.value);
                if (e.target.value) setClearToken(false);
              }}
              placeholder={
                data.hasCloudflareToken && !clearToken
                  ? zh
                    ? "已安全保存 Tunnel Token（留空保持不变）"
                    : "Tunnel token saved (leave empty to keep)"
                  : zh
                    ? "可选：Cloudflare Named Tunnel Token"
                    : "Optional Cloudflare Named Tunnel token"
              }
              aria-label="Cloudflare Tunnel Token"
            />
            {data.hasCloudflareToken && !clearToken && (
              <div className="row">
                <Button size="sm" variant="ghost" onClick={() => setClearToken(true)}>
                  {zh ? "清除已保存的 Tunnel Token（切回 Quick Tunnel）" : "Clear saved token (use Quick Tunnel)"}
                </Button>
              </div>
            )}
          </div>
        )}

        {mode === "tailscale" && (
          <div className="stack-4" style={{ gap: 10 }}>
            <p className="small muted" style={{ margin: 0 }}>
              {zh
                ? "在本机开启 tailscale funnel 8080 后，填入 Tailscale 分配的 *.ts.net HTTPS 地址即可。"
                : "Enable `tailscale funnel 8080` on this machine, then save your *.ts.net HTTPS origin below."}
            </p>
            {data.tools.tailscaleOrigin && origin !== data.tools.tailscaleOrigin && (
              <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <span className="small muted">
                  {zh ? "检测到本机 Tailscale 域名：" : "Detected Tailscale origin:"}{" "}
                  <code>{data.tools.tailscaleOrigin}</code>
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setOrigin(data.tools.tailscaleOrigin ?? "")}
                >
                  {zh ? "一键填入" : "Use detected"}
                </Button>
              </div>
            )}
            <Input
              value={origin}
              onChange={(e) => setOrigin(e.target.value)}
              placeholder="https://my-mac.tail1234.ts.net"
              aria-label={zh ? "Tailscale Funnel HTTPS 地址" : "Tailscale Funnel HTTPS origin"}
            />
          </div>
        )}

        {mode === "custom" && (
          <div className="stack-4" style={{ gap: 8 }}>
            <p className="small muted" style={{ margin: 0 }}>
              {zh
                ? "适用于云服务器 VPS（Caddy / Nginx / FRP）场景：填入对外提供 HTTPS 的完整域名。"
                : "For VPS or reverse-proxy setups (Caddy / Nginx / FRP): enter the public HTTPS origin."}
            </p>
            <Input
              value={origin}
              onChange={(e) => setOrigin(e.target.value)}
              placeholder="https://team.yourdomain.com"
              aria-label={zh ? "自定义 HTTPS 地址" : "Custom HTTPS origin"}
            />
          </div>
        )}

        <div className="row" style={{ gap: 8, justifyContent: "flex-end", flexWrap: "wrap" }}>
          {data.tunnelRunning && (
            <Button size="sm" variant="ghost" disabled={update.isPending} onClick={() => submit("off")}>
              {zh ? "停止隧道" : "Stop tunnel"}
            </Button>
          )}
          <Button
            size="sm"
            variant="primary"
            loading={update.isPending}
            disabled={mode === "cloudflare" && !data.tools.cloudflared}
            onClick={() => submit()}
          >
            {mode === "off"
              ? zh
                ? "保存并关闭"
                : "Save & turn off"
              : mode === "cloudflare"
                ? zh
                  ? data.tunnelRunning
                    ? "重启隧道并同步"
                    : "启动隧道并同步"
                  : data.tunnelRunning
                    ? "Restart tunnel"
                    : "Start tunnel"
                : zh
                  ? "保存并同步到手机"
                  : "Save & sync"}
          </Button>
        </div>
      </div>
    </Card>
  );
}
