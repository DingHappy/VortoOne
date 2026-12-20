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
  type Snapshot,
  type Workspace,
} from "@/lib/desktop-guest";
import {
  mergePage,
  prepareSend,
  pushedPage,
  validPage,
  type Notice,
  type Outgoing,
  type Page,
} from "@/lib/desktop-sync";
import "./DesktopJoinPage.css";

type Words = (zh: string, en: string) => string;
const errorText = (code: string, t: Words) =>
  (
    ({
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

function Conversations({
  t,
  workspace,
  version,
  notice,
  retry,
}: {
  t: Words;
  workspace: Workspace;
  version: string;
  notice?: Notice;
  retry: () => void;
}) {
  const { route, dm, state, code, delta, generation } = workspace;
  const online = ready(workspace);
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
  const draftKey = peer ? "dm-" + peer : "channel-" + channel;
  const draft = drafts[draftKey] ?? "";
  const outgoing = useRef(new Map<string, Outgoing>());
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
      setPeople([]);
      setChannels([]);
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
          (await exchange<Page>(
            route,
            op("messages"),
            delta ? { ...room, cursor: token } : room,
          ));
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
        if (page.messages.length && atEnd)
          requestAnimationFrame(() => {
            if (el && current()) el.scrollTop = el.scrollHeight;
          });
        last = page.messages.at(-1)?.id ?? last;
        if (last && last !== seen && !document.hidden && atEnd) {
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
  }, [route, channel, peer, online, generation, delta]);
  useEffect(() => {
    sync.current?.run(notice);
    // A watch timeout returns the same version without the transient notice.
    // Only a new version or a refresh is a reason to synchronize.
  }, [route, channel, peer, online, generation, delta, version, refresh]);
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
    if (!before) return;
    try {
      const page = await exchange<{ messages: Message[]; more: boolean }>(
        route,
        op("messages"),
        { ...room, before },
      );
      if (pos !== cursor.current) return;
      const el = timeline.current,
        height = el?.scrollHeight ?? 0;
      setMessages((old) =>
        old[0]?.id === before ? [...page.messages, ...old] : old,
      );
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
    if (sending || !online || !draft.trim() || !selected) return;
    const pos = cursor.current;
    const attempt = prepareSend(outgoing.current.get(draftKey), draft);
    outgoing.current.set(draftKey, attempt);
    setSending(true);
    setWarning("");
    try {
      const { message } = await exchange<{ message: Message }>(
        route,
        op("send"),
        {
          ...room,
          ...attempt,
        },
      );
      outgoing.current.delete(draftKey);
      setDrafts((all) =>
        all[draftKey] === draft ? { ...all, [draftKey]: "" } : all,
      );
      if (pos === cursor.current) {
        setMessages((old) =>
          old.some((m) => m.id === message.id) ? old : [...old, message],
        );
        requestAnimationFrame(() => {
          if (timeline.current && cursor.current === pos)
            timeline.current.scrollTop = timeline.current.scrollHeight;
          input.current?.focus();
        });
      }
    } catch {
      if (pos === cursor.current)
        setWarning(
          t(
            "未收到主机确认，草稿已保留。原文重试会自动去重。仅支持纯文字，请避开链接、命令和 @ 提及。",
            "No host confirmation. Retrying the same draft avoids duplicates. Use plain text without links, commands or mentions.",
          ),
        );
    } finally {
      setSending(false);
    }
  };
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
        {!online ? (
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
                aria-label={t("刷新", "Refresh")}
                onClick={() => {
                  setWarning("");
                  setRefresh((v) => v + 1);
                }}
              >
                <Icon name="refresh" size={16} />
              </button>
            </header>
            <div className="guest-log" role="log" ref={timeline}>
              {more && (
                <button onClick={() => void earlier()}>
                  {t("查看更早的消息", "Earlier messages")}
                </button>
              )}
              {!messages.length && selected && (
                <p>
                  {t(
                    "还没有消息，发一句问候吧。",
                    "No messages yet. Say hello.",
                  )}
                </p>
              )}
              {messages.map((m) => (
                <article key={m.id} data-own={m.mine}>
                  <small>
                    {m.mine ? t("我", "You") : m.author} · {timeOf(m.createdAt)}
                    {m.mine && t(" · 主机已保存", " · Saved on host")}
                  </small>
                  <div>{m.text}</div>
                </article>
              ))}
            </div>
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
                disabled={sending || !selected || !draft.trim()}
              >
                {t("发送", "Send")}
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
          {t(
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
          <Conversations
            t={t}
            key={selected.route}
            workspace={selected}
            version={data?.version ?? ""}
            notice={data?.notice}
            retry={() => void act("retry", selected.route)}
          />
        )}
      </section>
    </div>
  );
}
