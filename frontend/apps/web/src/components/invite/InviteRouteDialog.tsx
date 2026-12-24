import { Link } from "@tanstack/react-router";
import { useAuthConfig, useRemoteAccess, useUpdateRemoteAccess } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Dialog, DialogBody, Icon, Input, Segmented } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { localRelay, useRelayAccess } from "@/components/devices/OfficialRelay";
import {
  canInviteDirect, canRegisterFromInvite, firstLinkAction, invitationActive, loginLink, selectedChannels,
} from "@/components/devices/official-relay";
import { useOrg } from "@/components/org-context";
import { useCopied } from "./copied";
import { addressForInvite, selfHostedOrigin } from "./direct-invitation";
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
  // Switching routes is a local choice only. Keep a live one-time invite and its expiry in this dialog.
  const access = useRelayAccess(relay);
  const { state, status, busy } = access;
  const [route, setRoute] = useState<"official" | "selfHosted">(scoped ? "selfHosted" : "official");
  const [address, setAddress] = useState("");
  const [saving, setSaving] = useState(false);
  const locked = saving || busy || access.update.isPending;
  const fallback = status.isError || (!!state && state.directReady !== true);
  return (
    <Dialog open title={t("shell.invite")} closeLabel={t("common.close")}
      onOpenChange={(next) => !next && !locked && onClose()} width={510}>
      <DialogBody>
        <div className="official-relay">
          <Segmented
            block
            label={t("invites.how")}
            value={route}
            onValueChange={setRoute}
            disabled={locked}
            options={[
              { value: "official", label: t("invites.quick.official"), mark: <Icon name="cloud" size={16} /> },
              { value: "selfHosted", label: t("invites.quick.selfHosted"), mark: <Icon name="computer" size={16} /> },
            ]}
          />
          {route === "official" ? (
            <>
              <QuickInvite access={access} scoped={scoped} locked={locked} />
              <details className="official-relay__advanced" open={fallback || scoped}>
                <summary>{t("invites.quick.advanced")}</summary>
                <section className="official-relay__group">
                  <h3>{t("invites.quick.approval")}</h3>
                  <p className="small muted">{t("invites.direct.relayHint")}</p>
                  {scoped && <p role="note">{t("invites.direct.relayReset")}</p>}
                  <Button size="sm" disabled={locked} onClick={onRelay}>{t("invites.quick.manage")}</Button>
                </section>
              </details>
            </>
          ) : (
            <>
              <section className="official-relay__group">
                <h3>{t("invites.direct.workspace")}</h3>
                <p>{t("invites.direct.workspaceHint")}</p>
                <p className="small muted">{t("invites.quick.directOnly")}</p>
              </section>
              <DirectAddress value={address} onChange={setAddress} locked={locked}
                onDirect={onDirect} onSaving={setSaving} />
              <div className="official-relay__group official-relay__device">
                {!locked && <Link to="/org/$orgId/settings/$section" params={{ orgId: org.id, section: "devices" }}
                  onClick={onClose}>{t("invites.quick.devices")}</Link>}
                <p className="small muted">{t("invites.quick.ddnsPreview")}</p>
              </div>
            </>
          )}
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
        <p>{t("invites.quick.tasks")}</p>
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

function DirectAddress({ value, onChange, locked, onDirect, onSaving }: {
  value: string; onChange: (value: string) => void; locked: boolean;
  onDirect: () => void; onSaving: (saving: boolean) => void;
}) {
  const { org } = useOrg();
  const { t, i18n } = useTranslation();
  const remote = useRemoteAccess(org.id);
  const config = useAuthConfig();
  const update = useUpdateRemoteAccess(org.id);
  const [error, setError] = useState("");
  if (remote.isError || config.isError) return <p role="alert">{t("invites.quick.addressError")}</p>;
  if (!remote.data || !config.data) return <span role="status">{t("invites.quick.addressLoading")}</span>;
  const target = addressForInvite(remote.data, config.data.hasPublicInviteOrigin);
  if (target.state === "check") return <p role="alert">{t("invites.quick.checkAddress")}</p>;
  if (target.state === "ready") {
    return (
      <>
        {target.origin && <code dir="ltr">{target.origin}</code>}
        {error && <p role="alert">{error}</p>}
        <Button variant="primary" disabled={locked} onClick={onDirect}>{t("invites.quick.useAddress")}</Button>
      </>
    );
  }
  const origin = selfHostedOrigin(value);
  const invalid = !!value.trim() && !origin;
  const save = async () => {
    if (!origin || locked) return;
    setError("");
    onSaving(true);
    try {
      const saved = await update.mutateAsync({
        mode: "custom", publicOrigin: origin, startTunnel: false, syncDirectory: false,
      });
      const current = await config.refetch();
      const result = addressForInvite(saved, current.data?.hasPublicInviteOrigin);
      if (current.isSuccess && current.data.hasPublicInviteOrigin && result.state === "ready" &&
        (!result.origin || result.origin === origin)) onDirect();
      else setError(t("invites.quick.checkAddress"));
    } catch (e) {
      setError(errorText(t, e, i18n.language) || t("invites.quick.checkAddress"));
    } finally {
      onSaving(false);
    }
  };
  return (
    <>
      <Input aria-label={t("invites.quick.enterAddress")} placeholder="https://team.example.com:8443"
        autoComplete="off" dir="ltr" spellCheck={false} value={value} disabled={locked}
        aria-invalid={invalid} onChange={(e) => { onChange(e.target.value); setError(""); }} />
      <p className="small muted">{t("invites.quick.addressHint")}</p>
      {remote.data.platformLinked && <p className="small muted">{t("invites.quick.syncNotice")}</p>}
      {invalid ? <p role="alert">{t("invites.quick.invalidAddress")}</p> : error && <p role="alert">{error}</p>}
      <Button variant="primary" disabled={!origin || locked} onClick={() => void save()}>
        {t("invites.quick.saveAddress")}
      </Button>
    </>
  );
}
