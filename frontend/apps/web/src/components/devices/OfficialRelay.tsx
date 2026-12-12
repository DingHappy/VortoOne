import { keys, type OrgSummary } from "@vortoone/client";
import { Button, Card, CardHeader, Dialog, DialogBody, Input } from "@vortoone/ui";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { desktopPlatform } from "@/lib/desktop";
import { useToast } from "@/lib/toast";
import {
  type Invitation, invitationActive, loginLink, type Pairing, pairingMatches,
  type RelayAction, relayClient, relayPoll, relayTitle, selectedChannels,
} from "./official-relay";
import "./official-relay.css";

export function localRelay(org: OrgSummary) {
  return typeof window === "undefined" ? null : relayClient(org, desktopPlatform(), window.location.origin);
}

export function OfficialRelay({ onClose }: { onClose?: () => void }) {
  const { org, me } = useOrg();
  const { t, i18n } = useTranslation();
  const relay = localRelay(org);
  if (!relay) return null;
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const title = relayTitle(zh);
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

type Action = RelayAction | { action: "create"; name: string };

function RelayControls({ relay, zh }: { relay: NonNullable<ReturnType<typeof relayClient>>; zh: boolean }) {
  const { org, me } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const [chosen, setChosen] = useState<string[]>([]);
  const [name, setName] = useState(zh ? "跨端消息" : "Cross-device messages");
  const [checked, setChecked] = useState<Pairing | null>(null);
  const [invite, setInvite] = useState<Invitation | null>(null);
  const [remove, setRemove] = useState<string | null>(null);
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
        return null;
      }
      if (input.action === "stop" || input.action === "invite") setInvite(null);
      return relay(input, undefined, setInvite);
    },
    onSuccess: (next) => {
      if (!next) return void status.refetch();
      qc.setQueryData(queryKey, next);
      if (next.status === "off") setChosen([]);
      setChecked(null);
      setRemove(null);
    },
    onError: (_, input) => {
      toast.show(input.action === "create"
        ? (zh ? "未能创建频道，请检查名称后重试" : "Could not create the channel. Check its name and try again.")
        : (zh ? "操作未确认，请刷新后核对" : "Action not confirmed. Refresh to check its status."), "error");
      void status.refetch();
    },
  });

  const state = status.data;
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

  const refresh = (
    <Button size="sm" disabled={busy || status.isFetching} onClick={() => void status.refetch()}>
      {zh ? "刷新状态" : "Refresh status"}
    </Button>
  );
  const active = state && (state.enabled || state.status !== "off");
  const stop = active && (
    <Button size="sm" disabled={busy} onClick={() => update.mutate({ action: "stop" })}>
      {state.status === "linking" ? (zh ? "取消绑定" : "Cancel linking") : (zh ? "关闭连接" : "Turn off access")}
    </Button>
  );
  if (status.isError) return (
    <div className="official-relay__row" role="alert">
      {zh ? "无法读取本机连接状态" : "Could not check the local connection."} {refresh} {stop}
    </div>
  );
  if (!state) return <span role="status">{zh ? "正在读取连接状态…" : "Checking connection…"}</span>;
  const linking = state.status === "linking";
  const online = state.status === "online";
  const channels = selectedChannels(state.channels, chosen);
  const shared = linking && !state.channelIds.length ? channels : state.channelIds;
  const login = loginLink(state);
  const failed = state.status === "error" || !!state.error || (linking && !login);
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
          {failed ? (zh ? "连接异常，请重新检查" : "Connection error. Check again.")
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
        {(failed || state.status === "offline") && refresh}
      </div>
      {!active && (
        <>
          <p className="small muted">{zh
            ? "这台电脑需保持在线。通过 VortoOne 官方中转，受邀客户端只能在已授权频道收发文字和标为已读，不能调用智能体。"
            : "Keep this Mac online. Invited clients can read, send and mark text messages as read in selected channels via the VortoOne relay. They cannot run agents."}</p>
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
                {zh ? "开启连接并绑定账号" : "Start and link account"}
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
          <p>{zh ? "在浏览器登录 VortoOne 账号，手动输入下方绑定码。请勿把绑定码发给他人。"
            : "Sign in to VortoOne in your browser and enter this code manually. Keep it private."}</p>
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
          <p>{zh ? "在另一台设备打开邀请链接，再登录 VortoOne。本人设备请使用同一账号。新成员须先同意邀请，再由你核对配对码。"
            : "Open the invitation on the other device and sign in to VortoOne. Use the same account for your own devices. New members must accept before you verify their code."}</p>
          <div className="official-relay__row">
            <Button size="sm" disabled={busy} onClick={() => update.mutate({ action: "invite", kind: "self" })}>
              {zh ? "邀请本人设备" : "Invite my device"}
            </Button>
            <Button size="sm" disabled={busy} onClick={() => update.mutate({ action: "invite", kind: "member" })}>
              {zh ? "邀请成员" : "Invite a member"}
            </Button>
          </div>
          {currentInvite && invite && (
            <div className="official-relay__row">
              <strong>{invite.kind === "member" ? (zh ? "成员邀请" : "Member invitation")
                : (zh ? "本人设备邀请" : "Personal device invitation")}</strong>
              <Button size="sm" variant="primary" disabled={busy} onClick={() => void copy()}>
                {zh ? "复制邀请链接" : "Copy invite link"}
              </Button>
            </div>
          )}
          <p className="small muted">{zh ? "链接仅可使用一次，最多有效 10 分钟。生成新邀请会让旧链接失效。"
            : "Each invitation works once for up to 10 minutes. A new invitation replaces the previous link."}</p>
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
              {zh ? "我已核对另一台设备显示的配对码" : "I verified the code on the other device"}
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
