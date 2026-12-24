import { keys, type OrgSummary } from "@vortoone/client";
import { Button, Card, CardHeader, Dialog, DialogBody, Input } from "@vortoone/ui";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { desktopPlatform } from "@/lib/desktop";
import { useToast } from "@/lib/toast";
import {
  type Invitation, invitationActive, loginLink, type Pairing, pairingMatches,
  type RelayAction, relayClient, relayPoll, relayTitle, selectedChannels, OFFICIAL_ACCOUNT, OFFICIAL_REGISTER,
} from "./official-relay";
import "./official-relay.css";

export function localRelay(org: OrgSummary) {
  return typeof window === "undefined" ? null : relayClient(org, desktopPlatform(), window.location.origin);
}

export function OfficialRelay({ onClose, membersFirst = false }: { onClose?: () => void; membersFirst?: boolean }) {
  const { org, me } = useOrg();
  const { t, i18n } = useTranslation();
  const relay = localRelay(org);
  if (!relay) return null;
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const title = membersFirst ? (zh ? "通过官方中继邀请" : "Invite via official relay")
    : onClose ? relayTitle(zh) : zh ? "官方中继（可选）" : "Official relay (optional)";
  const content = <RelayControls key={`${org.id}/${me.user.id}`} relay={relay} zh={zh} />;
  return onClose ? (
    <Dialog open title={title} closeLabel={t("common.close")} onOpenChange={(open) => !open && onClose()}>
      <DialogBody>{content}</DialogBody>
    </Dialog>
  ) : (
    <Card aria-labelledby="official-relay-title">
      <CardHeader id="official-relay-title" icon="link" title={title} />
      <div className="official-relay-card">{content}</div>
    </Card>
  );
}

type Action = RelayAction | { action: "create"; name: string; link?: boolean };
type Relay = NonNullable<ReturnType<typeof relayClient>>;

/** Both invitation modes share the host status and mutation lock. The secret stays local to the open panel. */
export function useRelayAccess(relay: Relay, onUpdated?: () => void) {
  const { org, me } = useOrg();
  const { t, i18n } = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const [chosen, setChosen] = useState<string[]>([]);
  const [invite, setInvite] = useState<Invitation | null>(null);
  const queryKey = [...keys.org(org.id), "official-relay", me.user.id];
  const busy = useIsMutating({ mutationKey: queryKey }) > 0;
  const status = useQuery({
    queryKey,
    queryFn: ({ signal }) => relay(undefined, signal),
    enabled: !busy,
    gcTime: 0,
    staleTime: 1000,
    retry: false,
    meta: { quiet: true },
    refetchInterval: (query) => query.state.status === "error" ? false : relayPoll(query.state.data),
  });
  const update = useMutation({
    mutationKey: queryKey,
    retry: false,
    gcTime: 0,
    meta: { silent: true },
    mutationFn: async (input: Action) => {
      await qc.cancelQueries({ queryKey });
      if (input.action === "create") {
        const channel = await api.chat.createChannel(org.id, {
          name: input.name, visibility: "private", audienceRoleIds: [], userIds: [],
        });
        void qc.invalidateQueries({ queryKey: keys.channels(org.id) });
        setChosen([channel.id]);
        if (input.link) return relay({ action: "start", channelIds: [channel.id] });
        return null;
      }
      if (["stop", "invite", "invite_direct", "cancel_invite"].includes(input.action)) setInvite(null);
      return relay(input, undefined, setInvite);
    },
    onSuccess: (next) => {
      if (!next) return void status.refetch();
      qc.setQueryData(queryKey, next);
      if (next.status === "off") setChosen([]);
      onUpdated?.();
    },
    onError: (_, input) => {
      toast.show(input.action === "create" && input.link ? t("invites.quick.checkChannel") : input.action === "create"
        ? (zh ? "未能创建频道，请检查名称后重试" : "Could not create the channel. Check its name and try again.")
        : (zh ? "操作未确认，请刷新后核对" : "Action not confirmed. Refresh to check its status."), "error");
      void status.refetch();
    },
  });

  const state = status.data;
  // Instant invitations complete on the member's device. The next host
  // snapshot reports the new pairing even without a local approval click.
  const pairedMembers = useRef<{ orgId: string; ids: Set<string> } | null>(null);
  useEffect(() => {
    if (!state) return;
    const devices = state.devices.filter((device) => device.kind === "member").map((device) => device.id);
    const previous = pairedMembers.current;
    pairedMembers.current = { orgId: org.id, ids: new Set(devices) };
    if (previous?.orgId === org.id && devices.some((id) => !previous.ids.has(id))) {
      for (const queryKey of [keys.members(org.id), keys.team(org.id), keys.people(org.id), keys.channels(org.id)]) {
        void qc.invalidateQueries({ queryKey });
      }
      toast.show(t("invites.quick.paired"));
    }
  }, [org.id, qc, state, t, toast]);
  const currentInvite = !status.isError && invitationActive(state, invite);
  useEffect(() => {
    if (!invite) return;
    if (!busy && !currentInvite) {
      setInvite(null);
      return;
    }
    const timer = window.setTimeout(() => setInvite(null), Math.max(0, invite.localDeadline - Date.now()));
    return () => window.clearTimeout(timer);
  }, [invite, currentInvite, busy]);

  return { state, status, busy, update, chosen, setChosen, invite, currentInvite };
}

function RelayControls({ relay, zh }: { relay: Relay; zh: boolean }) {
  const { t } = useTranslation();
  const toast = useToast();
  const [name, setName] = useState(zh ? "跨端消息" : "Cross-device messages");
  const [checked, setChecked] = useState<Pairing | null>(null);
  const [confirmStop, setConfirmStop] = useState(false);
  const [replacement, setReplacement] = useState<Invitation["kind"] | null>(null);
  const [remove, setRemove] = useState<string | null>(null);
  const { state, status, busy, update, chosen, setChosen, invite, currentInvite } = useRelayAccess(relay, () => {
    setChecked(null);
    setRemove(null);
    setConfirmStop(false);
    setReplacement(null);
  });

  const refresh = (
    <Button size="sm" disabled={busy || status.isFetching} onClick={() => void status.refetch()}>
      {zh ? "刷新状态" : "Refresh status"}
    </Button>
  );
  const expired = state?.error === "link_expired" && !state.enabled;
  const active = state && !expired && (state.enabled || state.status !== "off");
  const stop = active && (
    <Button size="sm" disabled={busy} onClick={() => {
      if (state.enabled && state.status !== "linking") setConfirmStop(true);
      else update.mutate({ action: "stop" });
    }}>
      {state.status === "linking" ? (zh ? "取消绑定" : "Cancel linking") : (zh ? "关闭连接" : "Turn off access")}
    </Button>
  );
  if (status.isError) return (
    <div className="official-relay__row" role="alert">
      {zh ? "无法读取本机连接状态" : "Could not check the local connection."} {refresh}
    </div>
  );
  if (!state) return <span role="status">{zh ? "正在读取连接状态…" : "Checking connection…"}</span>;
  const linking = state.status === "linking";
  const online = state.status === "online";
  const channels = selectedChannels(state.channels, chosen);
  const shared = linking && !state.channelIds.length ? channels : state.channelIds;
  const login = loginLink(state);
  const failed = state.status === "error" || !!state.error || (linking && !login);
  const issue = (kind: Invitation["kind"]) => {
    if (state.inviteExpiresAt * 1000 > Date.now()) setReplacement(kind);
    else update.mutate({ action: "invite", kind });
  };
  const copy = async () => {
    if (!invite || !invitationActive(state, invite)) return;
    try {
      await navigator.clipboard.writeText(invite.url);
      toast.show(zh ? "已复制一次性邀请链接" : "One-time invite copied");
    } catch {
      toast.show(zh ? "无法写入剪贴板，请重试" : "Could not write to the clipboard. Try again.", "error");
    }
  };
  return (
    <div className="official-relay">
      <div className="official-relay__row">
        <strong role="status">
          {expired ? (zh ? "绑定码已失效，请重新绑定" : "Linking code expired. Link this computer again.")
            : failed ? (zh ? "连接异常，请重新检查" : "Connection error. Check again.")
            : ({
                off: zh ? "尚未开启" : "Off",
                linking: zh ? "等待绑定账号" : "Waiting for account sign-in",
                connecting: zh ? "正在连接…" : "Connecting…",
                online: zh ? "已连接" : "Online",
                offline: zh ? "暂时离线" : "Offline",
                error: "",
              })[state.status]}
        </strong>
        {stop}
        {!expired && (failed || state.status === "offline") && refresh}
      </div>
      {active && !linking && (
        <div className="official-relay__links">
          <a href="https://account.vortoone.com/connect/relay" target="_blank" rel="noopener noreferrer">
            {zh ? "查看连接、流量与直连成功率" : "View connections, traffic and direct success rate"}
          </a>
        </div>
      )}
      {confirmStop && active && (
        <div className="official-relay__device" role="alert">
          <p>{zh ? `关闭后将撤销全部 ${state.devices.length} 台设备的授权，重新开启需要重新配对。团队成员身份会保留。已购中继月包不会自动迁移，关闭连接也不会取消续订。`
            : `Turning off access unpairs all ${state.devices.length} devices. Members stay in the team. Relay passes do not transfer automatically. Turning off access does not cancel renewals.`}</p>
          <div className="official-relay__row">
            <Button size="sm" disabled={busy} onClick={() => setConfirmStop(false)}>{zh ? "取消" : "Cancel"}</Button>
            <Button size="sm" disabled={busy} onClick={() => update.mutate({ action: "stop" })}>
              {zh ? "确认关闭" : "Turn off and unpair"}
            </Button>
          </div>
        </div>
      )}
      {!active && (
        <>
          <div className="official-relay__intro">
            <strong>{zh ? "用 VortoOne 账号邀请成员" : "Invite people with your VortoOne account"}</strong>
            <p>{zh ? "双方各用自己的账号。选好频道后，登录并绑定这台电脑，就可以复制邀请链接。"
              : "Use separate accounts. Select channels, sign in and link this computer to create an invitation."}</p>
            <div className="official-relay__links">
              <a href={OFFICIAL_ACCOUNT} target="_blank" rel="noopener noreferrer">
                {zh ? "登录或查看账号" : "Sign in or view account"}
              </a>
              <a href={OFFICIAL_REGISTER} target="_blank" rel="noopener noreferrer">
                {zh ? "注册账号（需注册邀请码）" : "Register with a signup code"}
              </a>
            </div>
          </div>
          <p className="small muted">{t("invites.direct.relayHint")}</p>
          {state.channels.length ? (
            <>
              <div className="official-relay__channels">
                {state.channels.map(({ id, name }) => (
                  <label key={id}>
                    <input type="checkbox" checked={channels.includes(id)}
                      disabled={busy || (channels.length >= 100 && !channels.includes(id))}
                      onChange={(e) => setChosen(e.target.checked ? [...channels, id] : channels.filter((v) => v !== id))} />
                    <span dir="auto">#{name}</span>
                  </label>
                ))}
              </div>
              {channels.length >= 100 && (
                <p className="small muted">{zh ? "最多可选择 100 个频道" : "Select up to 100 channels."}</p>
              )}
              <Button size="sm" variant="primary" disabled={busy || !channels.length}
                onClick={() => update.mutate({ action: "start", channelIds: channels })}>
                {zh ? "登录并绑定这台电脑" : "Sign in and link this computer"}
              </Button>
            </>
          ) : (
            <>
              <p>{zh ? "还没有可选的普通频道。新建的私密频道只有你一人，创建后再确认开启连接。"
                : "No eligible channels. Create a private channel with only you in it, then confirm access."}</p>
              <div className="official-relay__row">
                <Input aria-label={zh ? "频道名称" : "Channel name"} value={name} maxLength={80} disabled={busy}
                  onChange={(e) => setName(e.target.value)} />
                <Button size="sm" disabled={busy || !name.trim()}
                  onClick={() => update.mutate({ action: "create", name: name.trim() })}>
                  {zh ? "创建私密频道" : "Create private channel"}
                </Button>
                {refresh}
              </div>
            </>
          )}
        </>
      )}
      {active && shared.length > 0 && (
        <p className="small muted">{zh ? "已选频道" : "Selected channels"} · {state.channels
          .filter(({ id }) => shared.includes(id)).map(({ name }) => "#" + name).join(" · ") || "—"}</p>
      )}
      {login && (
        <>
          <p>{t("invites.quick.confirmBinding")}</p>
          <div className="official-relay__row">
            <code className="official-relay__code" dir="ltr">{state.linkCode}</code>
            <Button size="sm" variant="primary" asChild>
              <a href={login} target="_blank" rel="noopener noreferrer">{zh ? "打开浏览器登录" : "Sign in with browser"}</a>
            </Button>
          </div>
        </>
      )}
      {online && !failed && (
        <>
          <section className="official-relay__group">
            <h3>{zh ? "邀请成员" : "Invite a member"}</h3>
            <p>{zh ? "请对方用自己的 VortoOne 账号接受邀请，再由你核对对方的邮箱和配对码后批准。"
              : "Ask your colleague to accept using their own VortoOne account. Then verify their email and pairing code before approving."}</p>
            <p className="small muted">{t("invites.direct.relayHint")}</p>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => issue("member")}>
              {zh ? "生成成员邀请链接" : "Generate member invite link"}
            </Button>
            {currentInvite && invite?.kind === "member" && (
              <div className="official-relay__row">
                <p>{zh ? "复制此成员邀请链接并发给同事。" : "Copy this member invite link and send it to your colleague."}</p>
                <Button size="sm" disabled={busy} onClick={() => void copy()}>
                  {zh ? "复制成员邀请链接" : "Copy member invite link"}
                </Button>
              </div>
            )}
          </section>
          <section className="official-relay__group">
            <h3>{zh ? "连接本人设备" : "Connect my device"}</h3>
            <p>{zh ? "在你的另一台设备上打开本人设备链接，并登录同一个 VortoOne 账号。"
              : "Open the device link on your other device and sign in with the same VortoOne account."}</p>
            <Button size="sm" disabled={busy} onClick={() => issue("self")}>
              {zh ? "生成本人设备链接" : "Generate my device link"}
            </Button>
            {currentInvite && invite?.kind === "self" && (
              <Button size="sm" disabled={busy} onClick={() => void copy()}>
                {zh ? "复制本人设备链接" : "Copy my device link"}
              </Button>
            )}
          </section>
          {replacement && state.inviteExpiresAt * 1000 > Date.now() && (
            <div className="official-relay__device" role="alert">
              <p>{zh ? "新链接会让之前发出的邀请立即失效。确定要替换吗？"
                : "A new link will invalidate the invitation you sent. Replace it?"}</p>
              <div className="official-relay__row">
                <Button size="sm" disabled={busy} onClick={() => setReplacement(null)}>{zh ? "取消" : "Cancel"}</Button>
                <Button size="sm" disabled={busy} onClick={() => update.mutate({ action: "invite", kind: replacement })}>
                  {replacement === "member" ? (zh ? "替换为成员邀请" : "Use a member invite") : (zh ? "替换为本人设备邀请" : "Use a device invite")}
                </Button>
              </div>
            </div>
          )}
          <p className="small muted">{zh ? "链接仅可使用一次，最多有效 10 分钟。生成新邀请会让旧链接失效。"
            : "Each invitation works once for up to 10 minutes. A new invitation replaces the previous link."}</p>
          {!busy && !currentInvite && (
            <p className="small muted" role="status">{state.inviteExpiresAt * 1000 > Date.now()
              ? (zh ? "已有邀请链接。重新打开面板后无法再复制原链接，已发出的链接在使用或过期前仍可用。"
                : "An invite link already exists. Reopening this panel won’t restore it for copying. A link you sent still works until used or expired.")
              : state.pending.length > 0
                ? (zh ? "已有待批准的配对申请，请在下方核对并处理，无需重新生成链接。"
                  : "A pairing request is awaiting approval below. Verify it there. You don’t need a new link.")
                : (zh ? "目前没有可复制的链接。已使用或过期的链接不会显示。如需邀请，请生成新链接。"
                  : "There’s no link to copy right now. Used or expired links are hidden. Generate a new link if you need to invite someone.")}</p>
          )}
        </>
      )}
      {state.pending.map((item) => {
        const matched = pairingMatches(item, checked);
        return (
          <div className="official-relay__device" key={item.id}>
            <strong>{item.kind === "member" ? (zh ? "成员申请" : "Member request") : (zh ? "本人设备" : "My device")} · <bdi>{item.name}</bdi></strong>
            <p><bdi>{item.email}</bdi></p>
            {item.kind === "member" && (
              <p className="small muted">{zh ? "批准后，新成员将以普通成员身份加入团队，获得团队现有的默认成员权限，并加入你选定且允许邀请的频道。"
                : "Approving adds new members to your team with its default member permissions and to the selected channels where invitations are allowed."}</p>
            )}
            <label>
              <input type="checkbox" checked={matched} disabled={busy || !online || failed || !item.code.trim()}
                onChange={(e) => setChecked(e.target.checked ? item : null)} />
              {item.kind === "member"
                ? (zh ? "我已核对对方的账号邮箱和设备上显示的配对码" : "I verified their account email and the pairing code shown on their device")
                : (zh ? "我已核对另一台设备显示的配对码" : "I verified the code on the other device")}
              <code className="official-relay__code" dir="ltr">{item.code}</code>
            </label>
            <div className="official-relay__row">
              <Button size="sm" variant="primary" disabled={busy || !online || failed || !matched}
                onClick={() => update.mutate({ action: "approve", id: item.id })}>
                {item.kind === "member" ? (zh ? "批准成员并配对" : "Approve member and pair") : (zh ? "允许配对" : "Allow pairing")}
              </Button>
              <Button size="sm" disabled={busy} onClick={() => update.mutate({ action: "reject", id: item.id })}>
                {zh ? "拒绝" : "Reject"}
              </Button>
            </div>
          </div>
        );
      })}
      {state.devices.map((device) => (
        <div className="official-relay__row official-relay__device" key={device.id}>
          <span>
            {device.kind === "member" ? (zh ? "成员设备" : "Member device") : (zh ? "本人设备" : "My device")}
            {" · "}<bdi>{device.name}</bdi><br /><bdi className="small muted">{device.email}</bdi>
          </span>
          {remove === device.id ? (
            <>
              <p className="small muted">{zh ? "只撤销这台设备的访问权，保留团队成员及频道权限。"
                : "Only this device loses access. Team membership and channel permissions stay in place."}</p>
              <Button size="sm" variant="danger" disabled={busy}
                onClick={() => update.mutate({ action: "revoke", id: device.id })}>
                {zh ? "确认移除设备" : "Confirm removal"}
              </Button>
              <Button size="sm" disabled={busy} onClick={() => setRemove(null)}>{zh ? "取消" : "Cancel"}</Button>
            </>
          ) : (
            <Button size="sm" disabled={busy} onClick={() => setRemove(device.id)}>{zh ? "移除" : "Remove"}</Button>
          )}
        </div>
      ))}
    </div>
  );
}
