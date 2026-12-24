import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "@vortoone/ui";
import {
  exchange,
  guest,
  localDesktop,
  parseGuestInvitation,
  type Invitation,
  type Item,
  type Message,
  type Pending,
  type OutboxView,
  type Snapshot,
  type Workspace,
} from "@/lib/desktop-guest";
import {
  mergePage,
  type Receipts,
  updateReceipts,
  receiptLabel,
  prepareSend,
  pushedPage,
  validPage,
  type Notice,
  type Outgoing,
  type Page,
} from "@/lib/desktop-sync";
import { useDesktopReceipts } from "@/hooks/useDesktopReceipts";
import { DesktopGuestTasks } from "./DesktopGuestTasks";
import "../components/workbench/task-workspace.css";
import "./DesktopJoinPage.css";

type Words = (zh: string, en: string) => string;
const errorText = (code: string, t: Words) =>
  (
    ({
      storage: t(
        "无法写入本机发件箱，请检查可用空间和文件权限。",
        "Cannot write to the local outbox. Check disk space and permissions.",
      ),
      full: t(
        "发件箱已满，草稿已保留。请先处理待发消息。",
        "Outbox full. Resolve pending messages first. Your draft is preserved.",
      ),
      conflict: t(
        "消息编号冲突，草稿已保留。请检查发件箱。",
        "Message ID conflict. Check your outbox. Your draft is preserved.",
      ),
      sending: t(
        "消息正在传输，请等待主机确认。",
        "Message in transit. Waiting for the host.",
      ),
      forbidden: t(
        "此对话暂不可发送，请核对最新访问权限。",
        "Check whether you still have access to this conversation.",
      ),
      paired: t(
        "此工作区已配对。可从顶部切换进入。如需更换账号或重新配对，请先移除旧连接。",
        "Already paired. Open this workspace above, or remove it before pairing again.",
      ),
      login: t(
        "登录已过期，请用原账号重新登录。",
        "Sign in again with your original account.",
      ),
      credentials: t(
        "邮箱或密码有误，请重新输入。",
        "Check your email and password.",
      ),
      limited: t(
        "尝试过于频繁，稍后再试。",
        "Too many attempts. Try again later.",
      ),
      other: t(
        "这个工作区使用另一个账号，请用原账号登录。",
        "Use the account already linked to this workspace.",
      ),
      account_exists: t(
        "这个邮箱已有账号，请改用登录。",
        "This email is registered. Sign in instead.",
      ),
      signup: t(
        "注册未完成，请检查验证码、密码和邀请有效期。",
        "Check the code, password and invitation expiry.",
      ),
      invalid: t(
        "请粘贴完整的 VortoOne 邀请链接。",
        "Paste a complete VortoOne invitation link.",
      ),
      denied: t(
        "主机未授权，请向主人索取新邀请。",
        "Access denied. Ask the owner for a new invitation.",
      ),
      expired: t(
        "配对已超时，请重新邀请。",
        "Pairing timed out. Request a new invitation.",
      ),
      revoked: t(
        "此设备的访问权限已撤销。",
        "Access for this device was revoked.",
      ),
      busy: t(
        "工作区的中继名额暂时已满。可重新尝试直连，或等其他设备断开后重试。",
        "All relay connections are in use. Retry direct connection or wait for a relay slot.",
      ),
      unavailable: t(
        "主机暂不可用，或邀请已失效。",
        "Host unavailable or invitation expired.",
      ),
      payment: t(
        "直连未建立。继续使用官方中继需要工作区主人开通月包。",
        "Direct connection unavailable. The owner needs a relay pass for continued relay use.",
      ),
      offline: t("连接已断开，正在自动重连…", "Disconnected. Reconnecting…"),
      connecting: t("正在连接工作区…", "Connecting to the workspace…"),
      pairing: t(
        "请让主人核对下方配对码并批准。",
        "Ask the owner to verify this code and approve.",
      ),
    }) as Record<string, string>
  )[code] ??
  t("连接暂时不可用，请稍后重试。", "Connection unavailable. Try again later.");

const ready = (w?: Workspace) => w?.state === "direct" || w?.state === "relay";
const workspaceName = (w: Workspace, t: Words) =>
  w.name || t("工作区 ", "Workspace ") + w.route.slice(-8);
const timeOf = (s: string) => {
  const d = new Date(s);
  return Number.isNaN(d.valueOf())
    ? ""
    : d.toLocaleString(undefined, {
        ...(d.toDateString() !== new Date().toDateString()
          ? { month: "short", day: "numeric" }
          : {}),
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });
};

function JoinForm({
  t,
  initial,
  signin,
  joined,
}: {
  t: Words;
  initial?: Invitation;
  signin?: Workspace;
  joined: (view: Snapshot) => void;
}) {
  const [input, setInput] = useState("");
  const [email, setEmail] = useState("");
  const [register, setRegister] = useState(false);
  const [challenge, setChallenge] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const link = initial ?? parseGuestInvitation(input);
  const sendCode = async () => {
    if (pending || !link) return;
    setPending(true);
    setError("");
    try {
      setChallenge(
        (await guest<{ challenge: string }>("code", { ...link, email }))
          .challenge,
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  };
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending) return;
    if (!signin && !link) return setError("invalid");
    const data = new FormData(event.currentTarget);
    setPending(true);
    setError("");
    try {
      const result = await guest(register ? "register" : "login", {
        ...(signin ? { route: signin.route } : link),
        email,
        password: data.get("password"),
        ...(register
          ? { challenge, code: data.get("code"), agree: data.has("consent") }
          : {}),
      });
      joined(result);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  };
  return (
    <form className="guest-form" onSubmit={submit}>
      <span className="guest-tag">VortoOne</span>
      <h1>
        {signin
          ? t("重新登录工作区", "Sign in again")
          : t("加入工作区", "Join a workspace")}
      </h1>
      {signin ? (
        <p>{workspaceName(signin, t)}</p>
      ) : initial ? (
        <p>
          {t(
            "已收到邀请，核对后登录加入。",
            "Invitation received. Sign in to accept.",
          )}{" "}
          · {initial.route.slice(-8)}
        </p>
      ) : (
        <label>
          {t("邀请链接", "Invitation link")}
          <input
            type="password"
            autoComplete="off"
            value={input}
            required
            placeholder="https://vortoone.com/join/…"
            onChange={(e) => {
              setInput(e.target.value);
              setChallenge("");
            }}
          />
        </label>
      )}
      <label>
        {t("VortoOne 账号邮箱", "VortoOne account email")}
        <input
          type="email"
          value={email}
          autoComplete="username"
          required
          onChange={(e) => {
            setEmail(e.target.value);
            setChallenge("");
          }}
          placeholder="name@example.com"
        />
      </label>
      {register && (
        <div className="guest-actions">
          <input
            aria-label={t("邮箱验证码", "Email code")}
            name="code"
            required
            maxLength={6}
            pattern="[0-9]{6}"
            autoComplete="one-time-code"
            placeholder={t("6 位验证码", "6-digit code")}
          />
          <button
            type="button"
            disabled={pending || !link || !email}
            onClick={() => void sendCode()}
          >
            {challenge
              ? t("重发验证码", "Resend code")
              : t("获取验证码", "Send code")}
          </button>
        </div>
      )}
      <label>
        {register ? t("设置密码", "Create password") : t("密码", "Password")}
        <input
          name="password"
          type="password"
          autoComplete={register ? "new-password" : "current-password"}
          required
          maxLength={512}
        />
      </label>
      {register && (
        <label className="guest-terms">
          <input type="checkbox" name="consent" required />
          <span>
            {t("我同意", "I agree to the ")}
            <a
              target="_blank"
              rel="noreferrer"
              href="https://account.vortoone.com/terms"
            >
              {t("用户协议", "Terms")}
            </a>
            {t("和", " and ")}
            <a
              target="_blank"
              rel="noreferrer"
              href="https://account.vortoone.com/privacy"
            >
              {t("隐私政策", "Privacy Policy")}
            </a>
          </span>
        </label>
      )}
      <p>
        {t(
          "工作区主人可看到你的账号邮箱。消息保存在工作区主机上，这台电脑会自动重连。",
          "The owner can see your account email. Messages are stored on the host. This device reconnects automatically.",
        )}
      </p>
      {error && <p role="alert">{errorText(error, t)}</p>}
      <button
        className="guest-primary"
        disabled={pending || (register && !challenge)}
      >
        {pending
          ? t("请稍候…", "Please wait…")
          : register
            ? t("注册并加入", "Register and join")
            : signin
              ? t("登录", "Sign in")
              : t("登录并接受邀请", "Sign in and accept")}
      </button>
      {!signin && (
        <button
          type="button"
          disabled={pending}
          onClick={() => {
            setError("");
            setRegister(!register);
          }}
        >
          {register
            ? t("已有账号，返回登录", "Already registered? Sign in")
            : t(
                "没有账号？使用邀请注册",
                "New here? Register with this invitation",
              )}
        </button>
      )}
    </form>
  );
}

type GuestProps = {
  t: Words;
  workspace: Workspace;
  version: string;
  notice?: Notice;
  retry: () => void;
};

function GuestWorkspace(props: GuestProps) {
  const { workspace, t, retry } = props;
  const connected = ready(workspace);
  const [supported, setSupported] = useState(!!workspace.tasks);
  const [messages, showMessages] = useState(false);
  useEffect(() => {
    if (connected) setSupported(!!workspace.tasks);
  }, [connected, workspace.tasks]);
  // Retain the current tab through a reconnect, but never offer writes
  // until the new connection has advertised support for tasks.
  const available = workspace.paired && (connected ? workspace.tasks : supported);
  const tasks = !!available && !messages;
  return (
    <div className="guest-room">
      {available && (
        <div className="guest-tabs task-tabs" role="group" aria-label={t("工作区视图", "Workspace view")}>
          <button aria-pressed={tasks} onClick={() => showMessages(false)}>
            <Icon name="issues" size={16} />
            {t("团队协作台", "Team workspace")}
          </button>
          <button aria-pressed={!tasks} onClick={() => showMessages(true)}>
            <Icon name="members" size={16} />
            {t("消息", "Messages")}
            {!!workspace.pending && <small>{workspace.pending}</small>}
          </button>
        </div>
      )}
      <div className="guest-room-content">
        {available && (
          <DesktopGuestTasks
            workspace={workspace}
            active={tasks}
            online={connected}
            t={t}
            retry={retry}
            offlineReason={["busy", "payment"].includes(workspace.state) ? errorText(workspace.state, t) : undefined}
          />
        )}
        <Conversations {...props} active={!tasks} />
      </div>
    </div>
  );
}

function Conversations({
  t,
  workspace,
  version,
  notice,
  retry,
  active,
}: GuestProps & { active: boolean }) {
  const { route, dm, state, code, delta, generation, receipts } = workspace;
  // Keep unsent drafts when switching tabs. A hidden conversation must
  // neither fetch messages nor acknowledge them as read.
  const online = active && ready(workspace);
  const [channels, setChannels] = useState<Item[]>([]);
  const [channel, setChannel] = useState("");
  const [people, setPeople] = useState<(Item & { unread?: number })[]>([]);
  const [peer, setPeer] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [more, setMore] = useState(false);
  const [sending, setSending] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [warning, setWarning] = useState("");
  const [refresh, setRefresh] = useState(0);
  const timeline = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const cursor = useRef(0);
  const draftKey = JSON.stringify([channel, peer]);
  const draft = drafts[draftKey] ?? "";
  const outgoing = useRef(new Map<string, Outgoing>());
  const [delivery, setDelivery] = useState<Receipts>({});
  const [box, setBox] = useState<OutboxView>();
  const [boxProblem, setBoxProblem] = useState("");
  const [confirmDiscard, setConfirmDiscard] = useState("");
  const applyBox = (next: OutboxView) =>
    setBox((old) => (old && old.version > next.version ? old : next));
  const canQueue = workspace.paired && !workspace.storageError;
  const cached = active && !online && workspace.paired;
  const showRoom = online || (cached && channels.length > 0);
  const pending = (box?.items ?? []).filter(
    (item) =>
      item.channelId === channel &&
      (item.memberId ?? "") === peer &&
      !messages.some((m) => m.mine && m.clientId === item.clientId),
  );
  const stranded = (box?.items ?? []).filter(
    (item) => item.failed && !pending.includes(item),
  );
  useEffect(() => {
    if (!active || !workspace.paired) {
      setBox(undefined);
      return;
    }
    let done = false;
    void guest<OutboxView>("outbox", { route })
      .then((next) => {
        if (!done) {
          applyBox(next);
          setBoxProblem("");
        }
      })
      .catch(() => {
        if (!done)
          setBoxProblem(
            t("暂时无法读取本机发件箱。", "Unable to open the local outbox."),
          );
      });
    return () => {
      done = true;
    };
  }, [route, workspace.paired, workspace.outboxVersion, online, generation, active]);
  useEffect(() => {
    if (!cached || !box) return;
    const next = box.channels.some((c) => c.id === channel)
      ? channel
      : (box.items.find((row) =>
          box.channels.some((c) => c.id === row.channelId),
        )?.channelId ??
        box.channels[0]?.id ??
        "");
    const roster = (box.members[next] ?? []).filter((p) => !p.mine);
    setChannels(box.channels);
    setPeople(roster);
    if (next !== channel) {
      setChannel(next);
      const queued = box.items.find((row) => row.channelId === next);
      setPeer(roster.find((p) => p.id === queued?.memberId)?.id ?? "");
    } else if (peer && !roster.some((p) => p.id === peer)) {
      setPeer("");
    }
  }, [cached, box, channel, peer]);
  useDesktopReceipts(
    timeline,
    messages,
    route,
    generation,
    channel,
    peer,
    online && receipts,
  );
  async function manageDraft(action: "resend" | "discard", clientId: string) {
    setWarning("");
    try {
      const result = await guest<OutboxView>(action, { route, clientId });
      applyBox(result);
      setConfirmDiscard("");
    } catch (error) {
      setWarning(errorText((error as Error).message, t));
    }
  }
  const actions = (item: Pending) => (
    <span className="guest-outbox-controls">
      {item.failed && (
        <button onClick={() => void manageDraft("resend", item.clientId)}>
          {t("重试", "Retry")}
        </button>
      )}
      {confirmDiscard === item.clientId ? (
        <>
          <button onClick={() => void manageDraft("discard", item.clientId)}>
            {t("确认停止补发", "Confirm stop")}
          </button>
          <button onClick={() => setConfirmDiscard("")}>
            {t("取消", "Cancel")}
          </button>
        </>
      ) : (
        <button onClick={() => setConfirmDiscard(item.clientId)}>
          {t("停止补发", "Stop retrying")}
        </button>
      )}
    </span>
  );
  const selected = (peer ? people : channels).find(
    (item) => item.id === (peer || channel),
  );
  const room: Record<string, string> = peer
    ? { channelId: channel, memberId: peer }
    : { channelId: channel };
  const op = (verb: string) => (peer ? "dm_" + verb : verb);
  const select = (next: string, person = "") => {
    if (channel === next && person === peer) return;
    cursor.current++;
    setMessages([]);
    setMore(false);
    setWarning("");
    if (next !== channel) setPeople([]);
    setChannel(next);
    setPeer(person);
  };
  useEffect(() => {
    if (!online) {
      cursor.current++;
      setMessages([]);
      setDelivery({});
      if (!cached) {
        setPeople([]);
        setChannels([]);
      }
      return;
    }
    let done = false;
    async function load() {
      const result = await exchange<{ channels: Item[] }>(route, "channels");
      if (done) return;
      setChannels(result.channels);
      if (!result.channels.some((c) => c.id === channel)) {
        setChannel(result.channels[0]?.id ?? "");
        setPeer("");
        setMessages([]);
        return;
      }
      if (dm) {
        const roster = await exchange<{
          members: (Item & { unread?: number })[];
        }>(route, "members", { channelId: channel });
        if (done) return;
        setPeople(roster.members.filter((p) => !p.mine));
        if (peer && !roster.members.some((p) => p.id === peer)) {
          setPeer("");
          setMessages([]);
        }
      }
    }
    void load().catch(() => {
      if (!done) {
        setPeople([]);
        sync.current?.reset();
        setMessages([]);
        setWarning(
          t("无法读取成员或频道，请刷新。", "Refresh to check access."),
        );
      }
    });
    return () => {
      done = true;
    };
  }, [route, channel, peer, online, dm, refresh, state, generation]);

  // One outstanding snapshot per room. A watch event during the request
  // schedules a single cursor catch-up instead of racing two snapshots.
  const sync = useRef<{
    run: (change?: Notice) => void;
    reset: () => void;
  } | null>(null);
  useEffect(() => {
    if (!online || !channel) return;
    const pos = ++cursor.current;
    let token = "",
      last = "",
      seen = "",
      busy = false,
      queued = false,
      stopped = false;
    let epoch = 0;
    const current = () => !stopped && cursor.current === pos;
    function reset() {
      epoch++;
      token = last = seen = "";
      setDelivery({});
      setMessages([]);
      setMore(false);
    }
    reset();
    async function load(change?: Notice) {
      if (!current()) return;
      if (busy) {
        queued = true;
        return;
      }
      busy = true;
      const revision = epoch;
      try {
        const pushed =
          delta &&
          pushedPage({ route, generation, channel, peer }, token, change);
        const page =
          pushed ||
          (await exchange<Page>(route, op("messages"), {
            ...room,
            ...(delta ? { cursor: token } : {}),
            ...(receipts ? { receipts: "1" } : {}),
          }));
        if (!current() || revision !== epoch) return;
        if (delta && (!validPage(page) || (page.delta && !token)))
          throw Error("cursor");
        token = delta ? page.cursor! : "";
        if (!page.delta) {
          setMore(page.more);
          last = "";
        }
        const el = timeline.current;
        const atEnd =
          !el || el.scrollHeight - el.scrollTop - el.clientHeight < 100;
        setMessages((old) => mergePage(old, page));
        if (receipts) setDelivery((old) => updateReceipts(old, page));
        if (page.messages.length && atEnd)
          requestAnimationFrame(() => {
            if (el && current()) el.scrollTop = el.scrollHeight;
          });
        last = page.messages.at(-1)?.id ?? last;
        if (
          !receipts &&
          last &&
          last !== seen &&
          !document.hidden &&
          document.hasFocus() &&
          atEnd
        ) {
          const messageId = (seen = last);
          void exchange(route, op("read"), { ...room, messageId }).catch(() => {
            if (seen === messageId) seen = "";
          });
        }
      } catch {
        if (current() && revision === epoch) {
          reset();
          setWarning(
            t(
              "暂时无法读取对话，请确认主机和访问权限。",
              "Check the host and your access.",
            ),
          );
        }
      } finally {
        busy = false;
        if (queued && current()) {
          queued = false;
          void load();
        }
      }
    }
    sync.current = { run: load, reset };
    return () => {
      stopped = true;
      sync.current = null;
      cursor.current++;
    };
  }, [route, channel, peer, online, generation, delta, receipts]);
  useEffect(() => {
    sync.current?.run(notice);
    // A watch timeout returns the same version without the transient notice.
    // Only a new version or a refresh is a reason to synchronize.
  }, [
    route,
    channel,
    peer,
    online,
    generation,
    delta,
    receipts,
    version,
    refresh,
  ]);
  useEffect(() => {
    if (!online) return;
    const check = () => {
      if (!document.hidden) setRefresh((i) => i + 1);
    };
    const timer = setInterval(check, 60000);
    document.addEventListener("visibilitychange", check);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [online]);

  const earlier = async () => {
    const before = messages[0]?.id,
      pos = cursor.current;
    if (!online || !before) return;
    try {
      const page = await exchange<Page>(route, op("messages"), {
        ...room,
        before,
        ...(receipts ? { receipts: "1" } : {}),
      });
      if (pos !== cursor.current) return;
      const el = timeline.current,
        height = el?.scrollHeight ?? 0;
      setMessages((old) =>
        old[0]?.id === before ? [...page.messages, ...old] : old,
      );
      if (receipts) setDelivery((old) => updateReceipts(old, page));
      setMore(page.more);
      requestAnimationFrame(() => {
        if (el && cursor.current === pos)
          el.scrollTop += el.scrollHeight - height;
      });
    } catch {
      if (cursor.current === pos)
        setWarning(t("未能加载更早的消息。", "Earlier messages unavailable."));
    }
  };
  const post = async () => {
    if (sending || !canQueue || !draft.trim() || !selected) return;
    const pos = cursor.current;
    const attempt = prepareSend(outgoing.current.get(draftKey), draft);
    outgoing.current.set(draftKey, attempt);
    setSending(true);
    setWarning("");
    try {
      // Resolves only after encrypted local commit. Delivery is owned by the
      // desktop runtime and survives a closed window, route switch or restart.
      const result = await guest<OutboxView>("enqueue", {
        route,
        request: { op: op("send"), ...room, ...attempt },
      });
      applyBox(result);
      outgoing.current.delete(draftKey);
      setDrafts((all) =>
        all[draftKey] === draft ? { ...all, [draftKey]: "" } : all,
      );
      requestAnimationFrame(() => {
        if (pos !== cursor.current) return;
        if (timeline.current)
          timeline.current.scrollTop = timeline.current.scrollHeight;
        input.current?.focus();
      });
    } catch (error) {
      const reason = (error as Error).message;
      setWarning(
        reason === "invalid"
          ? t(
              "请发送纯文字，避开链接、命令、凭据和 @ 提及。",
              "Use plain text without links, commands, credentials or mentions.",
            )
          : ["storage", "full", "forbidden", "conflict"].includes(reason)
            ? errorText(reason, t)
            : t(
                "未确认写入发件箱，草稿已保留。请核对后重试。",
                "Could not confirm local storage. Check the outbox before retrying.",
              ),
      );
    } finally {
      setSending(false);
    }
  };
  if (!active) return null;
  return (
    <>
      <aside className="guest-sidebar">
        <h3>{t("频道", "Channels")}</h3>
        {channels.map((c) => (
          <button
            key={c.id}
            aria-pressed={c.id === channel && !peer}
            onClick={() => select(c.id)}
          >
            <span className="guest-hash">#</span>
            {c.name}
          </button>
        ))}
        {dm && (
          <>
            <h3>{t("频道成员 · 私聊", "Channel members · DM")}</h3>
            {people.map((person) => (
              <button
                key={person.id}
                aria-pressed={person.id === peer}
                onClick={() => select(channel, person.id)}
              >
                <span className="guest-avatar">{person.name.slice(0, 1)}</span>
                {person.name}
                {!!person.unread && (
                  <small>{person.unread >= 100 ? "100+" : person.unread}</small>
                )}
              </button>
            ))}
            {!people.length && online && (
              <p>{t("暂无其他成员", "No other members")}</p>
            )}
          </>
        )}
        {!dm && online && (
          <p>
            {t(
              "当前主机仅开放频道。成员私聊需要新版主机。",
              "Update the host for direct messages.",
            )}
          </p>
        )}
      </aside>
      <main className="guest-conversation">
        {!showRoom ? (
          <div className="guest-center">
            <p>{errorText(state, t)}</p>
            {code && <strong>{code}</strong>}
            {["offline", "unavailable", "busy", "payment"].includes(state) && (
              <button onClick={retry}>{t("重新连接", "Reconnect")}</button>
            )}
          </div>
        ) : (
          <>
            <header>
              <div>
                <h2>
                  {peer ? "" : "# "}
                  {selected?.name ?? t("正在同步…", "Syncing…")}
                </h2>
                <span>
                  {peer
                    ? t(
                        "私聊 · 不会发到频道",
                        "Private message · not posted to the channel",
                      )
                    : t("频道消息", "Channel messages")}
                </span>
              </div>
              <button
                disabled={!online}
                aria-label={t("刷新", "Refresh")}
                onClick={() => {
                  setWarning("");
                  setRefresh((v) => v + 1);
                }}
              >
                <Icon name="refresh" size={16} />
              </button>
            </header>
            {!online && (
              <div className="guest-offline" role="status">
                <span>
                  {state === "payment" || state === "busy"
                    ? errorText(state, t)
                    : t(
                        "当前离线，消息会先保存到这台电脑，重连后自动发送。",
                        "Offline. Messages are saved here and sent automatically after reconnecting.",
                      )}
                </span>
                <button onClick={retry}>{t("重新连接", "Reconnect")}</button>
              </div>
            )}
            <div className="guest-log" role="log" ref={timeline}>
              {online && more && (
                <button onClick={() => void earlier()}>
                  {t("查看更早的消息", "Earlier messages")}
                </button>
              )}
              {!messages.length && !pending.length && online && selected && (
                <p>
                  {t(
                    "还没有消息，发一句问候吧。",
                    "No messages yet. Say hello.",
                  )}
                </p>
              )}
              {messages.map((m) => (
                <article key={m.id} data-own={m.mine} data-saved-id={m.id}>
                  <small>
                    {m.mine ? t("我", "You") : m.author} · {timeOf(m.createdAt)}
                    {m.mine && (
                      <span
                        className="guest-receipt"
                        data-read={!!delivery[m.id]?.read}
                      >
                        {" "}
                        · {receiptLabel(delivery[m.id], !!peer, t)}
                      </span>
                    )}
                  </small>
                  <div>{m.text}</div>
                </article>
              ))}
              {pending.map((item) => (
                <article
                  key={item.clientId}
                  data-own="true"
                  data-pending={item.failed ? "failed" : "queued"}
                >
                  <small>
                    {t("我", "You")} · {timeOf(item.createdAt)} ·{" "}
                    {item.failed
                      ? t("发送失败 · 已存本机", "Send failed · Saved locally")
                      : online
                        ? t("等待主机确认", "Awaiting host confirmation")
                        : t("待发送 · 已存本机", "Queued · Saved locally")}
                  </small>
                  <div>{item.text}</div>
                  {(item.failed || !online) && actions(item)}
                </article>
              ))}
            </div>
            {stranded.length > 0 && (
              <details className="guest-stranded">
                <summary>
                  {t(
                    `其他会话有 ${stranded.length} 条发送失败`,
                    `${stranded.length} failed in other conversations`,
                  )}
                </summary>
                {stranded.map((item) => (
                  <p key={item.clientId}>
                    {item.text} {actions(item)}
                  </p>
                ))}
              </details>
            )}
            {(boxProblem || workspace.storageError) && (
              <p role="alert">{boxProblem || errorText("storage", t)}</p>
            )}
            {warning && <p role="alert">{warning}</p>}
            <footer>
              <textarea
                key={draftKey}
                ref={input}
                aria-label={t("发消息", "Message")}
                rows={2}
                maxLength={2000}
                value={draft}
                onChange={(e) =>
                  setDrafts({ ...drafts, [draftKey]: e.target.value })
                }
                placeholder={
                  (peer ? t("私信 ", "Message ") : t("发到 #", "Post to #")) +
                  (selected?.name ?? "")
                }
                onKeyDown={(e) => {
                  if (
                    e.key === "Enter" &&
                    !e.shiftKey &&
                    !e.nativeEvent.isComposing &&
                    e.keyCode !== 229
                  ) {
                    e.preventDefault();
                    void post();
                  }
                }}
              />
              <button
                className="guest-primary"
                onClick={() => void post()}
                disabled={sending || !canQueue || !selected || !draft.trim()}
              >
                {online ? t("发送", "Send") : t("加入待发", "Queue")}
              </button>
            </footer>
          </>
        )}
      </main>
    </>
  );
}

export function DesktopJoinPage() {
  const { i18n } = useTranslation();
  const t: Words = (zh, en) => (i18n.language.startsWith("zh") ? zh : en);
  const [data, setData] = useState<Snapshot>();
  const [invitation, setInvitation] = useState<Invitation>();
  const [joining, setJoining] = useState(
    () => new URLSearchParams(location.search).get("add") === "true",
  );
  const [problem, setProblem] = useState("");
  const [forget, setForget] = useState(false);
  const [restart, setRestart] = useState(0);
  const selected = data?.workspaces.find((w) => w.route === data.active);
  const update = (view: Snapshot) => {
    if (location.search)
      history.replaceState(history.state, "", location.pathname);
    setData(view);
    setInvitation(undefined);
    setJoining(false);
    setProblem("");
    setForget(false);
    setRestart((n) => n + 1);
  };
  useEffect(() => {
    function take() {
      if (!location.hash) return;
      const values = new URLSearchParams(location.hash.slice(1));
      history.replaceState(history.state, "", location.pathname);
      const candidate = parseGuestInvitation(
        "https://vortoone.com/join/" +
          values.get("route") +
          "#invite=" +
          values.get("invite"),
      );
      if (candidate && localDesktop()) {
        setInvitation(candidate);
        setJoining(true);
        setForget(false);
        setProblem("");
      } else setProblem("invalid");
    }
    take();
    window.addEventListener("hashchange", take);
    return () => window.removeEventListener("hashchange", take);
  }, []);
  useEffect(() => {
    if (!localDesktop()) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function follow() {
      let version = "";
      while (!signal.aborted) {
        try {
          const next = await guest(
            version ? "watch" : "list",
            { version },
            signal,
          );
          if (signal.aborted) return;
          version = next.version;
          setData(next);
          setProblem((old) => (old === "offline" ? "" : old));
        } catch {
          if (signal.aborted) return;
          setProblem("offline");
          await new Promise((resolve) => setTimeout(resolve, 3500));
        }
      }
    }
    void follow();
    return () => controller.abort();
  }, [restart]);
  async function act(action: string, route?: string) {
    try {
      const next = await guest(action, { route });
      if (action === "local") location.assign("/");
      else update(next);
    } catch (e) {
      setProblem((e as Error).message);
    }
  }
  if (!localDesktop())
    return (
      <div className="guest-center">
        {t(
          "请在本机 VortoOne 桌面端打开工作区邀请。",
          "Open this invitation in VortoOne Desktop.",
        )}
      </div>
    );
  const showJoin = joining || !selected || selected.state === "login";
  return (
    <div className="guest-shell">
      <nav className="guest-nav">
        <button onClick={() => void act("local")}>
          <Icon name="chevronLeft" size={16} />
          {t("本机工作区", "On this computer")}
        </button>
        <select
          aria-label={t("切换工作区", "Switch workspace")}
          value={joining ? "" : (data?.active ?? "")}
          onChange={(e) => {
            if (e.target.value) void act("open", e.target.value);
            else {
              setInvitation(undefined);
              setJoining(true);
            }
          }}
        >
          <option value="">{t("加入工作区", "Join a workspace")}</option>
          {data?.workspaces
            .filter((w) => w.paired || w.route === data.active)
            .map((w) => (
              <option key={w.route} value={w.route}>
                {workspaceName(w, t)}
              </option>
            ))}
        </select>
        {!showJoin && selected && (
          <>
            <small data-mode={selected.state}>
              {selected.state === "direct"
                ? t("直连", "Direct")
                : selected.state === "relay"
                  ? t("加密中继", "Encrypted relay")
                  : t("未连接", "Disconnected")}
            </small>
            <button
              className="guest-add"
              onClick={() => {
                setInvitation(undefined);
                setJoining(true);
                setForget(false);
              }}
            >
              + {t("加入工作区", "Join workspace")}
            </button>
            <button onClick={() => setForget(!forget)}>
              {forget ? t("取消", "Cancel") : t("移除连接", "Remove")}
            </button>
          </>
        )}
      </nav>
      {problem && (
        <p className="guest-error" role="alert">
          {errorText(problem, t)}
        </p>
      )}
      {forget && selected && (
        <div className="guest-error">
          {selected.pending > 0
            ? t(
                `移除连接将同时删除本机 ${selected.pending} 条待发消息，且无法恢复。`,
                `Removing this connection permanently discards ${selected.pending} pending messages.`,
              )
            : t(
                "清除此设备上的连接。再次加入需要新邀请。",
                "Remove the local connection? You’ll need another invite.",
              )}
          <button onClick={() => void act("forget", selected.route)}>
            {t("确认移除", "Remove")}
          </button>
        </div>
      )}
      <section className="guest-body">
        {showJoin ? (
          <div className="guest-center">
            <JoinForm
              key={
                invitation?.route ??
                (joining ? "new" : (selected?.route ?? "empty"))
              }
              t={t}
              initial={invitation}
              signin={
                !joining && selected?.state === "login" ? selected : undefined
              }
              joined={update}
            />
            {joining && selected && (
              <button
                onClick={() => {
                  setJoining(false);
                  setInvitation(undefined);
                }}
              >
                {t("返回已加入的工作区", "Back to workspace")}
              </button>
            )}
          </div>
        ) : (
          <GuestWorkspace
            t={t}
            key={selected.route}
            workspace={problem === "offline" ? { ...selected, state: "offline" } : selected}
            version={data?.version ?? ""}
            notice={data?.notice}
            retry={() => void act("retry", selected.route)}
          />
        )}
      </section>
    </div>
  );
}
