import type { RemoteAccessMode } from "@vortoone/client";
import { useRemoteAccess, useUpdateRemoteAccess } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  Chip,
  Input,
  Segmented,
} from "@vortoone/ui";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useComputerEdition } from "@/components/WorkspaceComputer";
import { useToast } from "@/lib/toast";
import { localDesktop } from "@/lib/desktop-guest";
import { DdnsPreview } from "./devices/DdnsPreview";
import { selfHostedOrigin } from "./invite/direct-invitation";

/**
 * Settings › Devices (Owner, self-hosted / personal Mac):
 * Configure zero-bandwidth-cost remote HTTPS access via Cloudflare Tunnel (Quick or Named),
 * Tailscale Funnel, or a custom HTTPS reverse proxy. The local DDNS trial is independent.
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
  const [domainSource, setDomainSource] = useState<"own" | "trial">("own");
  const [share, setShare] = useState(false);
  const [origin, setOrigin] = useState("");
  const [token, setToken] = useState("");
  const [clearToken, setClearToken] = useState(false);

  const data = remote.data;
  useEffect(() => {
    if (!data) return;
    setMode(data.mode);
    setShare(data.syncDirectory !== false);
    setOrigin(data.publicOrigin ?? "");
    setToken("");
    setClearToken(false);
  }, [data]);

  if (!eligible || !data) return null;

  const canTrial = import.meta.env.VITE_GUEST_PREVIEW === "1" && localDesktop();
  const trial = canTrial && mode === "custom" && domainSource === "trial";
  const validCustom = selfHostedOrigin(origin);
  const isRunning =
    data.mode !== "off" && Boolean(data.effectiveOrigin || data.tunnelRunning);
  const statusChip =
    data.tunnelStatus === "error"
      ? { tone: "waiting" as const, label: zh ? "隧道异常" : "Tunnel error" }
      : isRunning
        ? {
            tone: "done" as const,
            label: zh ? "已配置入口" : "Address configured",
          }
        : {
            tone: "neutral" as const,
            label: zh ? "仅本机局域网" : "Local network only",
          };

  const copyOrigin = async () => {
    if (!data.effectiveOrigin) return;
    try {
      await navigator.clipboard.writeText(data.effectiveOrigin);
      toast.show(zh ? "已复制公网 HTTPS 地址" : "Copied public HTTPS origin");
    } catch {
      toast.show(
        zh ? "复制失败，请手动复制" : "Could not copy origin",
        "error",
      );
    }
  };

  const submit = (overrideMode?: RemoteAccessMode) => {
    const nextMode = overrideMode ?? mode;
    if (trial || (nextMode === "custom" && !validCustom)) return;
    update.mutate(
      {
        mode: nextMode,
        publicOrigin:
          nextMode === "off"
            ? null
            : nextMode === "custom"
              ? validCustom
              : origin.trim() || null,
        syncDirectory: nextMode === "off" ? data.syncDirectory : share,
        cloudflareToken:
          nextMode === "cloudflare" && token.trim() ? token.trim() : null,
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
                ? "远程访问已更新"
                : "Remote access saved",
          );
        },
        onError: (err) => {
          toast.show(
            errorText(t, err, i18n.language) ||
              (zh ? "保存远程访问配置失败" : "Could not update remote access"),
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
        title={zh ? "自建直连与 DDNS" : "Self-hosting and DDNS"}
        action={<Chip tone={statusChip.tone}>{statusChip.label}</Chip>}
      />
      <div className="stack-4" style={{ gap: 12, padding: "4px 16px 16px" }}>
        <p className="small muted" style={{ margin: 0 }}>
          {zh
            ? "使用自建邀请时，成员通过你的地址登录工作区。连接失败时只重试原地址，不会自动使用官方中继。"
            : "Self-hosted invites use your address and workspace accounts. Reconnects stay on that address without switching to the official relay."}
        </p>

        {data.effectiveOrigin && (
          <div
            className="row"
            style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}
          >
            <span className="small muted">
              {zh ? "当前入口：" : "Active URL:"}
            </span>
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
          onValueChange={(v) => {
            setMode(v);
            setDomainSource("own");
            setOrigin(data.mode === v ? (data.publicOrigin ?? "") : "");
            setShare(
              v === "custom" && data.mode !== "custom"
                ? false
                : data.syncDirectory !== false,
            );
          }}
          options={[
            { value: "off" as const, label: zh ? "关闭" : "Off" },
            {
              value: "custom" as const,
              label: zh ? "域名 / DDNS" : "Domain / DDNS",
            },
            { value: "cloudflare" as const, label: "Cloudflare" },
            { value: "tailscale" as const, label: "Tailscale" },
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
              placeholder={
                zh
                  ? "可选：固定域名（如 https://home.yourdomain.com）"
                  : "Optional fixed URL (https://home.yourdomain.com)"
              }
              aria-label={
                zh
                  ? "Cloudflare 固定 HTTPS 域名"
                  : "Cloudflare fixed HTTPS origin"
              }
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
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setClearToken(true)}
                >
                  {zh
                    ? "清除已保存的 Tunnel Token（切回 Quick Tunnel）"
                    : "Clear saved token (use Quick Tunnel)"}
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
            {data.tools.tailscaleOrigin &&
              origin !== data.tools.tailscaleOrigin && (
                <div
                  className="row"
                  style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}
                >
                  <span className="small muted">
                    {zh
                      ? "检测到本机 Tailscale 域名："
                      : "Detected Tailscale origin:"}{" "}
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
              aria-label={
                zh
                  ? "Tailscale Funnel HTTPS 地址"
                  : "Tailscale Funnel HTTPS origin"
              }
            />
          </div>
        )}

        {mode === "custom" && canTrial && (
          <Segmented
            label={zh ? "域名来源" : "Domain source"}
            value={domainSource}
            onValueChange={setDomainSource}
            options={[
              { value: "own" as const, label: zh ? "已有域名" : "My domain" },
              {
                value: "trial" as const,
                label: zh
                  ? "VortoOne 分配 · 本机体验"
                  : "VortoOne · Local trial",
              },
            ]}
          />
        )}
        {trial && <DdnsPreview key={org.id} zh={zh} />}
        {mode === "custom" && !trial && (
          <div className="stack-4" style={{ gap: 8 }}>
            <p className="small muted" style={{ margin: 0 }}>
              {zh
                ? "填入已指向工作区的 HTTPS 地址，可带端口。动态公网 IP 由路由器或你的 DDNS 服务更新。反向代理需支持 WebSocket，保存不会开放端口或签发证书。"
                : "Use a working HTTPS address with WebSocket support. Your router or DDNS provider updates the IP. Saving does not open ports or issue certificates."}
            </p>
            <Input
              value={origin}
              onChange={(e) => setOrigin(e.target.value)}
              placeholder="https://team.example.com:8443"
              aria-invalid={!!origin.trim() && !validCustom}
              aria-label={zh ? "自定义 HTTPS 地址" : "Custom HTTPS origin"}
            />
            {origin.trim() && !validCustom && (
              <p className="small" role="alert">
                {zh
                  ? "请填写公网 HTTPS 地址，不含路径、邀请凭证或本机测试域名。"
                  : "Use a public HTTPS origin without a path, invite or local trial name."}
              </p>
            )}
            {data.inviteOrigin &&
              data.mode === "custom" &&
              data.inviteOrigin !== data.publicOrigin && (
                <Alert>
                  {zh
                    ? "服务配置优先，当前邀请使用 "
                    : "Server settings override the invite address. Current origin "}
                  {data.inviteOrigin}
                </Alert>
              )}
          </div>
        )}

        {!trial &&
          mode !== "off" &&
          (mode === "custom" ||
            data.platformLinked ||
            data.syncDirectory === false) && (
            <div className="stack-4" style={{ gap: 4 }}>
              <label className="row" style={{ gap: 8, alignItems: "center" }}>
                <input
                  type="checkbox"
                  checked={share}
                  onChange={(event) => setShare(event.target.checked)}
                />
                {zh ? "同步到手机工作区目录" : "Sync to the mobile directory"}
              </label>
              <span className="small muted">
                {share
                  ? zh
                    ? "绑定后会同步地址、邀请和成员状态。"
                    : "Shares your address, invites and membership status when linked."
                  : zh
                    ? "停止同步新地址、邀请和成员状态。已同步的数据和独立推送设置会保留。"
                    : "Stops new address, invite and member updates. Existing data and separate push settings are kept."}
              </span>
            </div>
          )}
        {!trial && (
          <div
            className="row"
            style={{ gap: 8, justifyContent: "flex-end", flexWrap: "wrap" }}
          >
            {data.tunnelRunning && (
              <Button
                size="sm"
                variant="ghost"
                disabled={update.isPending}
                onClick={() => submit("off")}
              >
                {zh ? "停止隧道" : "Stop tunnel"}
              </Button>
            )}
            <Button
              size="sm"
              variant="primary"
              loading={update.isPending}
              disabled={
                (mode === "cloudflare" && !data.tools.cloudflared) ||
                (mode === "custom" && !validCustom)
              }
              onClick={() => submit()}
            >
              {mode === "off"
                ? zh
                  ? "保存并关闭"
                  : "Save & turn off"
                : mode === "cloudflare"
                  ? zh
                    ? data.tunnelRunning
                      ? "重启隧道"
                      : "启动隧道"
                    : data.tunnelRunning
                      ? "Restart tunnel"
                      : "Start tunnel"
                  : zh
                    ? "保存设置"
                    : "Save settings"}
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}
