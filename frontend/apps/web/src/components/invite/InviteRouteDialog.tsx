import { useAuthConfig, useRemoteAccess, useUpdateRemoteAccess } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { inviteLinkDestination } from "@vortoone/client/lib/invite-start";
import { Button, Dialog, DialogBody, Input } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import "../devices/official-relay.css";

/** A loopback address cannot be handed to a colleague. Neither option connects until explicitly chosen. */
export function InviteRouteDialog({ scoped, onDirect, onRelay, onClose }: {
  scoped: boolean; onDirect: () => void; onRelay: () => void; onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const [direct, setDirect] = useState(false);
  const [saving, setSaving] = useState(false);
  return (
    <Dialog open title={zh ? "邀请成员" : "Invite a member"} closeLabel={t("common.close")}
      onOpenChange={(next) => !next && !saving && onClose()} width={500}>
      <DialogBody>
        <div className="official-relay">
          <p>{zh ? "当前地址只能在这台 Mac 上使用。请选择对方的连接方式。"
            : "This Mac’s local address only works here. Choose how others should connect."}</p>
          <section className="official-relay__group">
            <h3>{zh ? "直连我的服务器" : "Connect directly"}</h3>
            <p className="small muted">{zh ? "已有可访问的公网 IP 或域名？成员使用工作空间账号，无需官网账号。"
              : "Already reachable by IP or domain? Members use workspace accounts. No VortoOne account is needed."}</p>
            {direct ? <DirectAddress onDirect={onDirect} onSaving={setSaving} /> :
              <Button size="sm" onClick={() => setDirect(true)}>{zh ? "填写直连地址" : "Enter my address"}</Button>}
          </section>
          <section className="official-relay__group official-relay__device">
            <h3>{zh ? "使用官方中继" : "Use the official relay"}</h3>
            <p className="small muted">{zh ? "没有公网地址时，双方用各自的 VortoOne 账号连接。仅支持指定频道的文字交流。"
              : "Without a public address, each person signs in with their own VortoOne account for text in selected channels."}</p>
            {scoped && <p role="note">{zh ? "改用普通成员邀请将不保留这次指定的邮箱、角色、频道或智能体。"
              : "A regular invitation will not carry over selected email, role, channel or agent assignments."}</p>}
            <Button size="sm" disabled={saving} onClick={onRelay}>{scoped
              ? (zh ? "改用普通成员邀请" : "Invite as a regular member")
              : (zh ? "通过官方中继邀请" : "Invite via relay")}</Button>
          </section>
        </div>
      </DialogBody>
    </Dialog>
  );
}

function DirectAddress({ onDirect, onSaving }: { onDirect: () => void; onSaving: (saving: boolean) => void }) {
  const { org } = useOrg();
  const { t, i18n } = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const remote = useRemoteAccess(org.id);
  const config = useAuthConfig();
  const update = useUpdateRemoteAccess(org.id);
  const [origin, setOrigin] = useState("");
  const [error, setError] = useState("");
  if (config.data?.hasPublicInviteOrigin) {
    return <Button size="sm" onClick={onDirect}>{zh ? "继续直连邀请" : "Continue with a direct invite"}</Button>;
  }
  if (remote.isError) return <p role="alert">{zh ? "无法读取远程访问配置，请在设置中检查。" : "Check remote access in Settings."}</p>;
  if (!remote.data) return <span role="status">{zh ? "读取地址设置…" : "Checking settings…"}</span>;
  if (remote.data.mode !== "off" && remote.data.mode !== "custom") {
    return <p role="alert">{zh ? "已有隧道配置。请先在「设置 → 设备」检查，避免替换现有隧道。"
      : "A tunnel is configured. Check Settings → Devices before replacing it."}</p>;
  }
  const address = origin.trim();
  // Parse bare hosts for the local-address hint without changing what gets saved.
  const bareHost = /^[\da-f.]*:[\da-f.:]*:[\da-f.:]*$/i.test(address) ? `[${address}]` : address;
  const destination = inviteLinkDestination(address) ??
    inviteLinkDestination(`https://${bareHost}`);
  const local = destination?.local === true;
  const save = async () => {
    if (!address || local) return;
    setError("");
    onSaving(true);
    try {
      await update.mutateAsync({ mode: "custom", publicOrigin: address, startTunnel: false });
      const current = await config.refetch();
      if (current.isSuccess && current.data.hasPublicInviteOrigin) onDirect();
      else setError(zh ? "请在「设置 → 设备」核对当前直连地址。" : "Check the direct address in Settings → Devices.");
    } catch (e) {
      setError(errorText(t, e, i18n.language) || (zh ? "保存失败，请核对地址" : "Could not save this address."));
    } finally {
      onSaving(false);
    }
  };
  return (
    <>
      <Input aria-label={zh ? "工作空间 HTTPS 地址" : "Workspace HTTPS address"}
        placeholder="https://team.example.com" value={origin} disabled={update.isPending}
        aria-invalid={local} onChange={(e) => { setOrigin(e.target.value); setError(""); }} />
      <p className="small muted">{zh ? "仅填写由你控制、已能访问此工作空间的 HTTPS 地址，可含端口。保存后将用于后续邀请，不会自动配置网络。"
        : "Use a working HTTPS origin you control, optionally with a port. Saving sets future invite links and does not configure your network."}</p>
      {remote.data.platformLinked && <p className="small muted">{zh ? "此工作空间已单独绑定手机目录，保存时也会更新目录地址。"
        : "The existing mobile directory binding will also be updated."}</p>}
      {local ? <p role="alert">{zh ? "这个地址只能在本机使用，请填写对方可访问的 HTTPS 地址"
        : "This address only works on this device. Enter an HTTPS address the other person can reach."}</p>
        : error && <p role="alert">{error}</p>}
      <Button size="sm" variant="primary" disabled={!address || local || update.isPending} onClick={() => void save()}>
        {zh ? "保存地址并继续邀请" : "Save and continue"}
      </Button>
    </>
  );
}
