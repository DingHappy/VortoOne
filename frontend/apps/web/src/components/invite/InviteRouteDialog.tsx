import { Link } from "@tanstack/react-router";
import { useAuthConfig, useRemoteAccess, useUpdateRemoteAccess } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { inviteLinkDestination } from "@vortoone/client/lib/invite-start";
import { Button, Dialog, DialogBody, Input } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { localRelay, useRelayAccess } from "@/components/devices/OfficialRelay";
import {
  canInviteDirect, canRegisterFromInvite, firstLinkAction, invitationActive, loginLink, selectedChannels,
} from "@/components/devices/official-relay";
import { useOrg } from "@/components/org-context";
import { useCopied } from "./copied";
import "../devices/official-relay.css";

type Routes = {
  scoped: boolean; onDirect: () => void; onRelay: () => void; onClose: () => void;
};

export function InviteRouteDialog(props: Routes) {
  const { org } = useOrg();
  const relay = localRelay(org);
  return relay ? <InviteRoutes {...props} relay={relay} /> : null;
}

/** Opening the dialog only reads status. The owner explicitly links the Mac and issues each invitation. */
function InviteRoutes({ scoped, onDirect, onRelay, onClose, relay }: Routes & {
  relay: NonNullable<ReturnType<typeof localRelay>>;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const access = useRelayAccess(relay);
  const { state, status, busy } = access;
  const configured = useAuthConfig().data?.hasPublicInviteOrigin;
  const [direct, setDirect] = useState(false);
  const [saving, setSaving] = useState(false);
  const locked = saving || busy || access.update.isPending;
  const fallback = status.isError || (!!state && state.directReady !== true);
  return (
    <Dialog open title={t("shell.invite")} closeLabel={t("common.close")}
      onOpenChange={(next) => !next && !locked && onClose()} width={510}>
      <DialogBody>
        <div className="official-relay">
          <QuickInvite access={access} scoped={scoped} locked={locked} />
          <details className="official-relay__advanced" open={fallback || scoped}>
            <summary>{t("invites.quick.advanced")}</summary>
            <section className="official-relay__group">
              <h3>{t("invites.quick.approval")}</h3>
              <p className="small muted">{t("invites.direct.relayHint")}</p>
              {scoped && <p role="note">{t("invites.direct.relayReset")}</p>}
              <Button size="sm" disabled={locked} onClick={onRelay}>{t("invites.quick.manage")}</Button>
            </section>
            <section className="official-relay__group official-relay__device">
              <h3>{t("invites.quick.selfHosted")}</h3>
              <p className="small muted">{t("invites.direct.workspaceHint")}</p>
              {configured ? (
                <Button size="sm" disabled={locked} onClick={onDirect}>{t("invites.quick.useAddress")}</Button>
              ) : direct ? <DirectAddress onDirect={onDirect} onSaving={setSaving} /> :
                <Button size="sm" disabled={locked} onClick={() => setDirect(true)}>{t("invites.quick.enterAddress")}</Button>}
              {!locked && <Link to="/org/$orgId/settings/$section" params={{ orgId: org.id, section: "devices" }}
                onClick={onClose}>{t("invites.quick.devices")}</Link>}
            </section>
          </details>
        </div>
      </DialogBody>
    </Dialog>
  );
}

function QuickInvite({ access, scoped, locked }: {
  access: ReturnType<typeof useRelayAccess>; scoped: boolean; locked: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { state, status, update, chosen, setChosen, invite, currentInvite } = access;
  const [copied, copy] = useCopied();
  const [replace, setReplace] = useState<number | null>(null);
  const retry = <Button size="sm" disabled={locked || status.isFetching} onClick={() => void status.refetch()}>
    {t("common.retry")}
  </Button>;
  if (status.isError) return <div role="alert">{t("invites.quick.offline")} {retry}</div>;
  if (!state) return <span role="status">{t("invites.quick.checking")}</span>;
  if (state.directReady !== true) return <p role="status">{t("invites.quick.unsupported")}</p>;
  const selected = selectedChannels(state.channels, chosen);
  const expired = !state.enabled && state.error === "link_expired";
  const unlinked = !state.enabled && (state.status === "off" || expired);
  const shared = state.channels.filter((c) => state.channelIds.includes(c.id)).map((c) => "#" + c.name);
  const login = loginLink(state);
  const existing = state.inviteExpiresAt * 1000 > Date.now();
  const active = currentInvite && invite && canInviteDirect(state) ? invite : null;
  const cancel = (
    <Button size="sm" disabled={locked} onClick={() => {
      setReplace(null);
      update.mutate({ action: "cancel_invite" });
    }}>{t("invites.quick.revoke")}</Button>
  );
  const generate = () => {
    if (!canInviteDirect(state) || locked) return;
    if (existing && replace !== state.inviteExpiresAt) {
      setReplace(state.inviteExpiresAt);
      return;
    }
    setReplace(null);
    update.mutate({ action: "invite_direct", kind: "member", channelIds: state.channelIds });
  };
  return (
    <>
      <section className="official-relay__group">
        <h3>{t("invites.quick.title")}</h3>
        <p>{t("invites.quick.access")}</p>
        {canRegisterFromInvite(state) && <p>{t("invites.quick.signup")}</p>}
        {scoped && <p className="official-relay__warning" role="note">{t("invites.quick.scoped")}</p>}
        {shared.length > 0 && <p>{t("invites.quick.shared", { names: shared.join(" · ") })}</p>}
      </section>
      {unlinked ? (
        <>
          {expired && <p role="alert">{t("invites.quick.expired")}</p>}
          <p>{t("invites.quick.first")}</p>
          {state.channels.length > 0 && (
            <div className="official-relay__channels">
              {state.channels.map(({ id, name }) => (
                <label key={id}>
                  <input type="checkbox" checked={selected.includes(id)}
                    disabled={locked || (selected.length >= 100 && !selected.includes(id))}
                    onChange={(e) => setChosen(e.target.checked ? [...selected, id] : selected.filter((v) => v !== id))} />
                  <bdi>#{name}</bdi>
                </label>
              ))}
            </div>
          )}
          <Button variant="primary" disabled={locked} onClick={() => update.mutate(
            firstLinkAction(state.channels, chosen, t("invites.quick.welcome")),
          )}>
            {t(selected.length ? "invites.quick.linkMac" : "invites.quick.create")}
          </Button>
        </>
      ) : state.status === "linking" ? (
        <>
          <p>{t(login ? "invites.quick.confirmBinding" : "invites.quick.expired")}</p>
          {login && <code className="official-relay__code" dir="ltr">{state.linkCode}</code>}
          <div className="official-relay__row">
            {login && !locked && <Button variant="primary" asChild>
              <a href={login} target="_blank" rel="noopener noreferrer">{t("invites.quick.signIn")}</a>
            </Button>}
            <Button size="sm" disabled={locked} onClick={() => update.mutate({ action: "stop" })}>
              {t("common.cancel")}
            </Button>
          </div>
        </>
      ) : state.status === "connecting" ? (
        <p role="status">{t("invites.quick.checking")}</p>
      ) : !canInviteDirect(state) ? (
        <div role="alert" className="official-relay__row">
          <p>{t(state.status === "online" ? "invites.quick.checkChannel" : "invites.quick.offline")}</p>
          {retry}
          {existing && cancel}
        </div>
      ) : active ? (
        <>
          <p role="status">{t("invites.quick.expires", { time: new Date(active.localDeadline)
            .toLocaleTimeString(i18n.language, { hour: "2-digit", minute: "2-digit" }) })}</p>
          <div className="official-relay__row">
            <Input aria-label={t("invites.link")} value={active.url} readOnly dir="ltr"
              onFocus={(e) => e.currentTarget.select()} />
            <Button variant="primary" disabled={locked} onClick={() => {
              if (invitationActive(state, active)) void copy(String(active.expires), active.url);
            }}>{t(copied === String(active.expires) ? "common.copied" : "members.copyLink")}</Button>
            {import.meta.env.VITE_GUEST_PREVIEW === "1" && active.url.startsWith("https://vortoone.com/join/") && (
              <Button disabled={locked} onClick={() => {
                if (invitationActive(state, active))
                  void copy("desktop-" + active.expires, active.url.replace("https://vortoone.com/join/", "vortoone-preview://join/"));
              }}>{copied === "desktop-" + active.expires ? t("common.copied") :
                (i18n.language.startsWith("zh") ? "复制桌面体验版链接" : "Copy preview link")}</Button>
            )}
            {cancel}
          </div>
        </>
      ) : existing && replace === state.inviteExpiresAt ? (
        <>
          <p role="alert">{t("invites.quick.replaceHint")}</p>
          <div className="official-relay__row">
            <Button size="sm" disabled={locked} onClick={() => setReplace(null)}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={locked} onClick={generate}>{t("invites.quick.replace")}</Button>
          </div>
        </>
      ) : (
        <>
          {existing && <p>{t("invites.quick.existing")}</p>}
          <div className="official-relay__row">
            <Button variant="primary" disabled={locked} onClick={generate}>
              {t(scoped ? "invites.quick.unrestricted" : "invites.quick.generate")}
            </Button>
            {existing && cancel}
          </div>
        </>
      )}
      <p className="small muted">{t("invites.quick.transport")}</p>
    </>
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
