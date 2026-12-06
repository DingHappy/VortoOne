import { useAiStatus, useApi, useAuthConfig } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatShortDate } from "@vortoone/client/lib/format";
import { aiStateOf } from "@vortoone/client/lib/no-ai";
import { rightHandOf } from "@vortoone/client/lib/right-hand";
import {
  Button,
  Chip,
  Dialog,
  DialogBody,
  DialogFooter,
  type Expression,
  Icon,
  List,
  modKey,
  overLimit,
  Textarea,
} from "@vortoone/ui";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useRouterState } from "@tanstack/react-router";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { matchesNow, TOUCH } from "@/hooks/useMatchMedia";
import { useTextLimit } from "@/hooks/useTextLimit";
import { contextMenusOn, keepsSystemMenu, openContextMenu, selectedTextAt, setMenuReporter } from "@/lib/context-menu";
import {
  closeFeedback,
  describeElement,
  deviceFacts,
  feedbackOpen,
  onFeedbackOpen,
  openFeedback,
  REPORTABLE,
  type Reported,
  watchErrors,
} from "@/lib/feedback";
import { useToast } from "@/lib/toast";
import { useConnectionStatus } from "@/realtime/context";
import { TeamScene } from "./TeamScene";
import "./arrival.css";

/** As the server takes it (`FEEDBACK_MAX`). */
const MAX = 4000;
/** Facts the app sends, one short of the server's count: it adds the person's role. */
const FACTS = 39;
/** How long the agent keeps taking notes after the last key, and its stars after the form is sent. */
const NOTING_MS = 900;
const STARS_MS = 1600;

const ENVELOPE = [
  "###########",
  "##.......##",
  "#.#.....#.#",
  "#..#...#..#",
  "#...#.#...#",
  "#....#....#",
  "#.........#",
  "###########",
];

/** A pixel envelope, drawn in ink on white whatever the theme: it stands on the sky. */
function Envelope({ sent }: { sent: boolean }) {
  return (
    <svg
      className="arrival-envelope"
      data-sent={sent ? "" : undefined}
      viewBox="0 0 11 8"
      shapeRendering="crispEdges"
      aria-hidden="true"
    >
      {ENVELOPE.flatMap((row, y) =>
        [...row].map((cell, x) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: a fixed grid
          <rect key={`${x}-${y}`} x={x} y={y} width={1} height={1} fill={cell === "#" ? "#151514" : "#fff"} />
        )),
      )}
    </svg>
  );
}

function FeedbackInbox({ orgId, onBack, onClose }: { orgId: string; onBack: () => void; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const api = useApi();
  const [pages, setPages] = useState<number[]>([]);
  const cursor = pages.at(-1);
  const inbox = useQuery({
    queryKey: ["local-feedback-inbox", orgId, cursor],
    queryFn: () => api.system.feedbackInbox(orgId, cursor),
    gcTime: 0,
  });
  const items = inbox.data?.items ?? [];
  const next = inbox.data?.nextCursor;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()} title={t("feedback.inbox")} closeLabel={t("common.close")}>
      <DialogBody>
        {inbox.isPending && <p role="status">{t("common.loading")}</p>}
        {inbox.isError && <p role="alert">{errorText(t, inbox.error, i18n.language)}</p>}
        {inbox.isSuccess && items.length === 0 && <p>{t("feedback.inboxEmpty")}</p>}
        {items.length > 0 && (
          <List>
            {items.map((item) => (
              <article className="ac-list__row feedback-inbox__item" key={item.id}>
                <p className="small muted">
                  {t(item.author === "owner" ? "roles.owner" : "roles.member")}
                  {" · "}
                  <time dateTime={item.createdAt}>{formatShortDate(i18n.language, item.createdAt)}</time>
                </p>
                <p className="feedback-inbox__text">{item.text}</p>
              </article>
            ))}
          </List>
        )}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onBack}>{t("common.back")}</Button>
        {pages.length > 0 && (
          <Button onClick={() => setPages((current) => current.slice(0, -1))}>{t("feedback.inboxNewer")}</Button>
        )}
        {next != null && (
          <Button onClick={() => setPages((current) => [...current, next])}>{t("feedback.inboxOlder")}</Button>
        )}
      </DialogFooter>
    </Dialog>
  );
}

/**
 * The feedback form (ADR 0160): what the person writes goes by email to whoever runs this server, with what they
 * chose to show (the thing they right-clicked, pictures, a video) and what the app knows of where they are. The
 * right hand stands on the sky with an envelope: it takes notes while the person types, and the envelope flies once
 * it is sent. It only illustrates: no agent reads or sends anything.
 */
export function FeedbackDialog({ reported, onClose }: { reported: Reported | null; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const toast = useToast();
  const dir = useDirectory(org.id);
  const status = useAiStatus(org.id);
  const connection = useConnectionStatus();
  const config = useAuthConfig().data;
  const local = config?.feedbackLocal === true;
  const canReadInbox = local && org.role === "owner";
  // Read by the VortoOne team: on its own servers, and from one whose operator gave no address (pictures only).
  const relay = config?.feedbackRelay === true;
  const team = config?.cloud === true || relay;
  const where = useRouterState({ select: (s) => s.location.pathname });
  const route = useRouterState({ select: (s) => s.matches.at(-1)?.routeId ?? "" });
  const params = useRouterState({ select: (s) => JSON.stringify(s.matches.at(-1)?.params ?? {}) });
  const lead = rightHandOf(dir.agents) ?? dir.agents[0];
  const [text, setText] = useState("");
  const textLimit = useTextLimit(MAX);
  const [sent, setSent] = useState(false);
  const [showInbox, setShowInbox] = useState(false);
  const [noting, setNoting] = useState(false);
  const [face, setFace] = useState<Expression>();
  // The thing reported, until the form is sent; its words, until the person takes them out.
  const [about, setAbout] = useState(reported);
  const [quoting, setQuoting] = useState(Boolean(reported?.about.text));
  // One id per message: sent again after a failure, the server sends it once.
  const id = useRef(crypto.randomUUID());
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!noting) return;
    const timer = setTimeout(() => setNoting(false), NOTING_MS);
    return () => clearTimeout(timer);
  }, [noting]);
  useEffect(() => {
    if (!sent) return;
    setFace("star");
    const timer = setTimeout(() => setFace("happy"), STARS_MS);
    return () => clearTimeout(timer);
  }, [sent]);
  /** What the app knows of where the person is, for whoever reads the email. */
  const facts = (): [string, string][] => {
    const at = JSON.parse(params) as Record<string, string>;
    const agent = at.agentId ? dir.agentById.get(at.agentId) : undefined;
    const rest = Object.entries(at).filter(([k]) => k !== "orgId" && k !== "agentId");
    const list: [string, string][] = [
      ["Route", route],
      ["Workspace mode", org.mode ?? "team"],
      ["Language", i18n.language],
      ["Connection", connection],
      ...(agent
        ? ([
            [
              "Agent",
              `${agent.name} (@${agent.handle}), model ${agent.model}, ${aiStateOf(status.data, agent.id) ?? "state unknown"}`,
            ],
          ] as [string, string][])
        : []),
      ...(at.agentId ? ([["Agent id", at.agentId]] as [string, string][]) : []),
      ...rest.map(([k, v]): [string, string] => [`Param ${k}`.slice(0, 40), String(v)]),
      ...(about?.facts ?? []),
      ...deviceFacts(),
    ];
    return list.filter(([, v]) => v !== "").slice(0, FACTS);
  };

  const send = useMutation({
    meta: { silent: true },
    mutationFn: () => {
      const submission = {
        id: id.current,
        text: text.trim(),
        orgId: org.id,
      };
      if (local) return api.system.sendFeedback(submission);
      return api.system.sendFeedback({
        ...submission,
        where,
        app: "web",
        ...(about ? { about: { ...about.about, text: quoting ? about.about.text : undefined } } : {}),
        facts: facts(),
      });
    },
    onError: (error) => toast.show(errorText(t, error), "error"),
    onSuccess: () => {
      id.current = crypto.randomUUID();
      setSent(true);
    },
  });
  const ready = text.trim() !== "" && !overLimit(text, textLimit) && !send.isPending;
  const title = sent ? t("feedback.thanks") : t("feedback.ask");
  const context = local ? null : about;
  const quote = quoting && context ? (context.about.text ?? "") : "";
  if (showInbox && canReadInbox) {
    return <FeedbackInbox orgId={org.id} onBack={() => setShowInbox(false)} onClose={onClose} />;
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={title}
      closeLabel={t("common.close")}
      width={480}
      bare
      initialFocus={box}
      // What was typed or added stays until it is sent or given up with a button.
      unsaved={!sent && text.trim() !== ""}
      className="arrival arrival-feedback"
    >
      <div className="arrival-hero">
        <TeamScene
          agents={lead ? [lead] : []}
          lead={lead?.id}
          writing={noting && !sent}
          expression={sent ? face : undefined}
        >
          <Envelope sent={sent} />
        </TeamScene>
        <Button
          variant="ghost"
          size="sm"
          iconOnly
          icon="close"
          className="arrival-hero__close"
          aria-label={t("common.close")}
          onClick={onClose}
        />
      </div>
      <div className="arrival-lede" aria-live="polite">
        <p className="arrival-lede__title" aria-hidden="true">
          {title}
        </p>
        <p className="arrival-lede__text">
          {local
            ? t(sent ? "feedback.localSaved" : "feedback.goesLocal")
            : sent
              ? t("feedback.reply", { email: me.user.email })
              : t(team ? "feedback.goesCloud" : "feedback.goesServer")}
        </p>
      </div>
      {sent ? (
        <DialogFooter>
          <Button
            variant="ghost"
            onClick={() => {
              setText("");
              setAbout(null);
              setQuoting(false);
              setSent(false);
            }}
          >
            {t("feedback.another")}
          </Button>
          <Button variant="primary" onClick={onClose}>
            {t("common.close")}
          </Button>
        </DialogFooter>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (ready) send.mutate();
          }}
        >
          <DialogBody>
            {context && (
              <div className="arrival-about">
                <span className="arrival-about__title">
                  {context.message && context.about.label
                    ? t("feedback.aboutMessage", { name: context.about.label })
                    : context.about.label
                      ? t("feedback.aboutItem", { name: context.about.label })
                      : t("feedback.aboutThis")}
                </span>
                {quote && <blockquote className="arrival-about__text">{quote}</blockquote>}
                {quote && (
                  <button type="button" className="arrival-about__drop" onClick={() => setQuoting(false)}>
                    {t("feedback.aboutDrop")}
                  </button>
                )}
              </div>
            )}
            <Textarea
              ref={box}
              className="arrival-feedback__text"
              rows={context ? 4 : 5}
              limit={textLimit}
              value={text}
              aria-label={t("feedback.ask")}
              placeholder={t("feedback.placeholder")}
              onChange={(e) => {
                setText(e.target.value);
                setNoting(true);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && ready) {
                  e.preventDefault();
                  send.mutate();
                }
              }}
            />
          </DialogBody>
          <DialogFooter>
            {canReadInbox && (
              <Button type="button" variant="ghost" onClick={() => setShowInbox(true)}>
                {t("feedback.inbox")}
              </Button>
            )}
            <Button type="button" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button
              type="submit"
              variant="primary"
              icon="send"
              kbd={[modKey(), "↵"]}
              disabled={!ready}
              loading={send.isPending}
            >
              {t("feedback.send")}
            </Button>
          </DialogFooter>
        </form>
      )}
    </Dialog>
  );
}

/**
 * The feedback form's one place in the workspace, where the server takes feedback: it draws the form when asked for
 * (`openFeedback`), keeps the app's last errors for it, and gives every right-click menu its report entry.
 */
export function FeedbackHost() {
  const { t } = useTranslation();
  const config = useAuthConfig().data;
  const on = config?.feedback === true;
  const contextual = on && config?.feedbackLocal !== true;
  const open = useSyncExternalStore(onFeedbackOpen, feedbackOpen, () => null);
  useEffect(() => {
    if (!contextual) return;
    watchErrors();
    setMenuReporter({
      label: t("feedback.report"),
      run: (target, selected) => openFeedback(describeElement(target, selected)),
    });
    // A message or a card with no menu of its own gets one, with that entry alone. Selected text, links, pictures
    // and fields keep the browser's menu, as everywhere; so does a long press on a touch screen.
    const onContextMenu = (e: MouseEvent) => {
      if (e.defaultPrevented || !contextMenusOn() || keepsSystemMenu(e.target)) return;
      if ((e as PointerEvent).pointerType === "touch" || matchesNow(TOUCH)) return;
      if (!(e.target instanceof Element) || !e.target.closest(REPORTABLE) || selectedTextAt(e.target)) return;
      e.preventDefault();
      openContextMenu(e.clientX, e.clientY, [], e.target);
    };
    document.addEventListener("contextmenu", onContextMenu);
    return () => {
      document.removeEventListener("contextmenu", onContextMenu);
      setMenuReporter(null);
    };
  }, [contextual, t]);
  // Leaving the workspace leaves the form: it never opens by itself in the next one.
  useEffect(() => closeFeedback, []);
  if (!on || !open) return null;
  return <FeedbackDialog key={open.n} reported={open.reported} onClose={closeFeedback} />;
}

/**
 * The way to the feedback form: a quiet row at the bottom of the sidebar, marked Beta. Only where the server takes
 * feedback (`FEEDBACK_EMAIL`): elsewhere there is no row.
 */
export function FeedbackMark() {
  const { t } = useTranslation();
  if (useAuthConfig().data?.feedback !== true) return null;
  return (
    <div className="sidebar__feedback">
      <button type="button" className="sidebar__item" aria-label={t("feedback.open")} onClick={() => openFeedback()}>
        <Icon name="message" />
        <span className="sidebar__item-label">{t("feedback.open")}</span>
        <Chip>{t("feedback.mark")}</Chip>
      </button>
    </div>
  );
}
