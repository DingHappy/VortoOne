import type { WorkbenchEnterpriseWorkItem, WorkbenchSession, WorkbenchSessionEvent } from "@vortoone/client";
import { codeAndBoldParts, parseMarkdown } from "@vortoone/client/lib/markdown";
import { Button, Icon, Segmented, Textarea, shortcut } from "@vortoone/ui";
import { type FormEvent, memo, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { CodeBlock } from "@/components/CodeBlock";
import { RawTerminalView } from "./RawTerminalView";
import { buildFollowUp, buildTaskPrompt, type TaskIntent } from "./task-prompts";
import { sessionStateKey, shortPath, toolIcon } from "./tool-meta";
import { sessionBusy, useWorkbench } from "./WorkbenchProvider";

export interface AgentStructuredViewProps {
  session: WorkbenchSession;
  task?: WorkbenchEnterpriseWorkItem;
  onRequestHandover: () => void;
}

function formatUsagePill(usage: WorkbenchSession["usage"]): string | null {
  if (!usage || typeof usage !== "object") return null;
  const u = usage as { input_tokens?: number | null; output_tokens?: number | null; cost_usd?: number | null };
  const parts: string[] = [];
  if (typeof u.input_tokens === "number" || typeof u.output_tokens === "number") {
    const fmt = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
    parts.push(`${fmt(u.input_tokens ?? 0)}/${fmt(u.output_tokens ?? 0)} tok`);
  }
  if (typeof u.cost_usd === "number" && u.cost_usd > 0) {
    parts.push(`$${u.cost_usd.toFixed(u.cost_usd < 0.01 ? 4 : 2)}`);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

function inlineReply(text: string) {
  return codeAndBoldParts(text).map((part, index) => {
    if (part.mark === "code") return <code key={index} className="ac-inlinecode">{part.text}</code>;
    if (part.mark === "bold") return <strong key={index}>{part.text}</strong>;
    return part.text;
  });
}

// Tool output is plain text. Format prose and fenced code locally without
// resolving links, attachments or mentions against the enterprise workspace.
const AssistantReply = memo(function AssistantReply({ text }: { text: string }) {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  return (
    <div className="wb-event__body wb-reply">
      {parseMarkdown(text, { breaks: true, ranges: true }).map((block) => {
        const [start, end] = block.range;
        if (block.type === "code") return <CodeBlock key={start} lang={block.lang} text={block.text} />;
        if (block.type === "list") {
          const List = block.ordered ? "ol" : "ul";
          return <List key={start}>{block.items.map((item, i) => <li key={i}>{inlineReply(item)}</li>)}</List>;
        }
        if (block.type === "quote") return <blockquote key={start}>{inlineReply(block.text)}</blockquote>;
        if (block.type === "heading") return <p key={start} className="wb-reply__heading">{inlineReply(block.text)}</p>;
        if (block.type === "table") {
          return (
            <div key={start} className="wb-reply__table">
              <table>
                <thead><tr>{block.header.map((cell, i) => <th key={i}>{inlineReply(cell)}</th>)}</tr></thead>
                <tbody>{block.rows.map((row, i) => (
                  <tr key={i}>{row.map((cell, j) => <td key={j}>{inlineReply(cell)}</td>)}</tr>
                ))}</tbody>
              </table>
            </div>
          );
        }
        return <p key={start}>{inlineReply(lines.slice(start, end).join("\n"))}</p>;
      })}
    </div>
  );
});

export function AgentStructuredView({ session, task, onRequestHandover }: AgentStructuredViewProps) {
  const { t } = useTranslation();
  const {
    client,
    desks,
    toolsByHost,
    refreshTools,
    sessionEvents,
    sessionDrafts,
    sessionLoadErrors,
    sessionAnnotations,
    quotaAlertBySession,
    loadSessionDetail,
    launchPrompt,
    updateSessionInState,
  } = useWorkbench();

  const desk = desks.find((d) => d.id === session.desk_id);
  const hosted = !client.localAvailable || desk?.execution_host !== "local_sidecar";
  const builtin = session.tool_id === "builtin" || session.tool_id === "vorto-assistant";
  const tool = desk && toolsByHost[desk.execution_host].find((item) => item.tool_id === session.tool_id);
  const toolName = tool?.name || session.tool_id;
  const unavailable = !!tool && (!tool.policyAllowed || tool.status !== "ready");
  const codeDesk = !hosted && desk.kind === "code" && !builtin;
  const canUseTerminal = !hosted && !builtin;
  const localPath = session.worktree_path || desk?.working_dir;
  const contextLabel = builtin
    ? t("workbench.session.chatContext")
    : hosted
      ? t("workbench.host.serverHosted")
      : session.worktree_branch || shortPath(localPath) || desk.title;
  const placeholder = t(builtin ? "workbench.session.chatPlaceholder" : "workbench.session.promptPlaceholder");
  const isTerminalOnly = session.tool_kind === "terminal" || session.tool_id === "terminal";
  const [viewMode, setViewMode] = useState<"structured" | "terminal">(
    session.view_mode === "terminal" ? "terminal" : "structured",
  );
  const showTerminal = canUseTerminal && (isTerminalOnly || viewMode === "terminal");
  const { prompt, includeAnnotations, pending, source, error } = useSyncExternalStore(
    sessionDrafts.subscribe,
    () => sessionDrafts.get(session.id),
  );
  const sending = Boolean(pending);
  const draftBusy = Boolean(prompt) || sending;
  const agent = session.tool_kind === "agent_cli";
  const [copyResult, setCopyResult] = useState<{ seq: number; ok: boolean } | null>(null);
  const sendLabel = t(sending ? "workbench.session.sending" : "workbench.session.send");
  const loadError = sessionLoadErrors[session.id];
  const [stopError, setStopError] = useState<string | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const focusDraft = useRef(false);

  useEffect(() => {
    if (!copyResult) return;
    const timer = setTimeout(() => setCopyResult(null), copyResult.ok ? 2000 : 5000);
    return () => clearTimeout(timer);
  }, [copyResult]);

  useLayoutEffect(() => {
    const input = inputRef.current;
    if (!focusDraft.current || !input) return;
    focusDraft.current = false;
    input.focus({ preventScroll: true });
    // Typing a new question replaces only the suggested question, never the quote.
    input.setSelectionRange(0, source === "reply" ? prompt.split("\n", 1)[0]!.length : 0);
    input.scrollTop = 0;
  }, [prompt, source]);

  const fillDraft = (text: string, origin: "task" | "reply") => {
    if (!agent || draftBusy) return;
    focusDraft.current = true;
    if (!sessionDrafts.fill(session.id, text, origin)) focusDraft.current = false;
  };

  const draftTask = (intent: TaskIntent) => {
    if (task) fillDraft(buildTaskPrompt(task, intent, t), "task");
  };

  const copyReply = async (seq: number, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopyResult({ seq, ok: true });
    } catch {
      setCopyResult({ seq, ok: false });
    }
  };

  useEffect(() => {
    void loadSessionDetail(session.id);
  }, [session.id, loadSessionDetail]);

  const events = sessionEvents[session.id];
  const openAnnotations = builtin ? [] : (sessionAnnotations[session.id] ?? []).filter((a) => a.status === "open");
  const rateLimited = session.execution_state === "quota_limited" || Boolean(quotaAlertBySession[session.id]);
  const isRunning = sessionBusy(session);
  const usagePill = useMemo(() => formatUsagePill(session.usage), [session.usage]);

  // Remember the reader's position before the next frame changes scrollHeight.
  useLayoutEffect(() => {
    follow.current = true;
  }, [session.id, showTerminal]);

  useLayoutEffect(() => {
    const stream = streamRef.current;
    if (stream && follow.current) stream.scrollTop = stream.scrollHeight;
  }, [events, isRunning, showTerminal]);

  // A disconnected or unavailable socket must not leave the composer locked forever.
  useEffect(() => {
    if (!isRunning || session.tool_kind !== "agent_cli") return;
    let stopped = false;
    const check = async () => {
      await loadSessionDetail(session.id);
      if (!stopped) timer = setTimeout(check, 5000);
    };
    let timer = setTimeout(check, 5000);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [isRunning, loadSessionDetail, session.id, session.tool_kind]);

  const handleSend = async (e?: FormEvent) => {
    e?.preventDefault();
    if (unavailable || isRunning || sending) return;
    const text = prompt.trim();
    const annIds = includeAnnotations ? openAnnotations.map((a) => a.id) : [];
    if (!text && annIds.length === 0) return;

    setStopError(null);
    await sessionDrafts.send(session.id, () =>
      launchPrompt(session, text || t("workbench.diff.defaultFixPrompt"), annIds, source ? true : undefined),
    );
  };

  const handleStop = async () => {
    setStopError(null);
    try {
      const res = await client.stopSession(session.id, false);
      updateSessionInState(res.session);
    } catch (err) {
      setStopError(err instanceof Error ? err.message : String(err));
    }
  };

  const renderEvent = (ev: WorkbenchSessionEvent) => {
    const payload = ev.payload as Record<string, unknown>;

    const key = `${ev.session_id}-${ev.seq}`;
    if (ev.event_type === "system" && payload.kind === "handover") {
      const fromTool = String(payload.fromToolId || "engine");
      const branch = typeof payload.branch === "string" ? payload.branch : "";
      const diffSummary = typeof payload.diffSummary === "string" ? payload.diffSummary : "";
      const note = typeof payload.note === "string" ? payload.note : "";
      return (
        <article key={key} className="wb-event" data-kind="system">
          <header className="wb-event__head">
            <Icon name="swap" size={14} />
            <strong>{t("workbench.session.handoverCardTitle", { from: fromTool })}</strong>
            <span className="wb-event__seq">#{ev.seq}</span>
          </header>
          {branch && <code className="wb-event__branch"><Icon name="gitPull" size={14} />{branch}</code>}
          {diffSummary && <span>{diffSummary}</span>}
          {note && <span>{note}</span>}
        </article>
      );
    }

    const thinking = ev.event_type === "thinking";
    const result = ev.event_type === "tool_result";
    if (thinking || result || ev.event_type === "tool_call") {
      const failed = result && Boolean(payload.isError);
      const summary = typeof payload.summary === "string" ? payload.summary : "";
      const detail = thinking || result
        ? String(payload.text || "")
        : payload.input != null ? JSON.stringify(payload.input, null, 2) : "";
      const label = thinking ? t("workbench.session.thinkingLabel")
        : result ? t("workbench.session.toolResultLabel") : t("workbench.session.toolCallLabel");
      return (
        <details key={key} className="wb-event" data-kind={ev.event_type}>
          <summary className="wb-event__head">
            <Icon name="chevronRight" size={14} className="wb-event__chevron" />
            <Icon name={thinking ? "brainAgent" : failed ? "alert" : result ? "check" : "codeBlock"} size={14} />
            <span className="wb-event__tool">{thinking ? label : String(payload.tool || label)}</span>
            {summary && <span className="wb-event__summary" title={summary}>{summary}</span>}
            {result ? (
              <span className="wb-event__result" data-failed={failed}>
                {failed ? t("workbench.session.toolFailed") : t("workbench.session.toolOk")}
              </span>
            ) : (
              <span className="wb-event__seq">{thinking || !payload.tool ? `#${ev.seq}` : label}</span>
            )}
          </summary>
          {detail && (
            <pre className={thinking ? "wb-event__body" : "wb-event__body wb-event__body--mono"}>{detail}</pre>
          )}
        </details>
      );
    }

    const body =
      typeof payload.text === "string" && payload.text
        ? payload.text
        : typeof payload.error === "string" && payload.error
          ? payload.error
          : typeof payload.message === "string" && payload.message
            ? payload.message
            : JSON.stringify(payload, null, 2);
    const user = ev.event_type === "user_prompt";
    const assistant = ev.event_type === "assistant_text";
    const canReply = assistant && typeof payload.text === "string" && payload.text.trim().length > 0;
    const copied = copyResult?.seq === ev.seq && copyResult.ok;
    return (
      <article key={key} className="wb-event" data-kind={ev.event_type}>
        <header className="wb-event__head">
          {!user && <Icon name={assistant ? toolIcon(session.tool_id) : "alert"} size={14} />}
          <span>{user ? t("workbench.session.you") : assistant ? toolName : t("workbench.session.system")}</span>
          <span className="wb-event__seq">#{ev.seq}</span>
        </header>
        {assistant ? <AssistantReply text={body} /> : <pre className="wb-event__body">{body}</pre>}
        {canReply && (
          <footer className="wb-reply__actions">
            <button type="button" onClick={() => void copyReply(ev.seq, body)}>
              <Icon name={copied ? "check" : "copy"} size={14} />
              <span aria-live="polite">{t(copied ? "workbench.session.replyCopied" : "workbench.session.copyReply")}</span>
            </button>
            {agent && (
              <button
                type="button"
                disabled={draftBusy}
                title={draftBusy ? t("workbench.session.draftBusy") : undefined}
                onClick={() => fillDraft(buildFollowUp(body, t), "reply")}
              >
                <Icon name="reply" size={14} />
                {t("workbench.session.followUp")}
              </button>
            )}
            {copyResult?.seq === ev.seq && !copyResult.ok && (
              <span role="alert">{t("workbench.session.copyFailed")}</span>
            )}
          </footer>
        )}
      </article>
    );
  };

  return (
    <div className="wb-pane wb-chat">
      <div className="wb-pane__head">
        <div className="wb-pane__title">
          <Icon name={toolIcon(session.tool_id)} size={16} />
          <span title={session.title}>{session.title}</span>
          <span className="wb-chat__state">
            <span className="wb-dot" data-status={session.execution_state} />
            {t(sessionStateKey(session.execution_state))}
          </span>
          {usagePill && <span className="wb-chat__usage">{usagePill}</span>}
          {showTerminal && session.worktree_branch && (
            <span className="wb-pane__branch" title={session.worktree_path ?? undefined}>
              {session.worktree_branch}
            </span>
          )}
        </div>
        <div className="wb-pane__controls">
          {canUseTerminal && !isTerminalOnly && (
            <Segmented<"structured" | "terminal">
              value={viewMode}
              onValueChange={setViewMode}
              label={session.title}
              size="sm"
              options={[
                { value: "structured", label: t("workbench.session.viewStructured") },
                { value: "terminal", label: t("workbench.session.viewTerminal") },
              ]}
            />
          )}
          {isRunning && (
            <Button variant="ghost" size="sm" icon="stop" onClick={() => void handleStop()}>
              {t("workbench.session.stop")}
            </Button>
          )}
        </div>
      </div>

      {rateLimited && (
        <div className="wb-rate-banner" role="alert">
          <span>{quotaAlertBySession[session.id] || t("workbench.session.rateLimitedBanner")}</span>
          <Button size="sm" icon="swap" onClick={onRequestHandover}>
            {t("workbench.session.handoverNow")}
          </Button>
        </div>
      )}

      {stopError && <div className="wb-rate-banner" role="alert">{stopError}</div>}
      {showTerminal ? (
        <RawTerminalView session={session} />
      ) : (
        <>
          <div
            className="wb-stream"
            ref={streamRef}
            onScroll={({ currentTarget: stream }) => {
              const range = stream.scrollHeight - stream.clientHeight;
              follow.current = range <= 0 || (stream.scrollTop > 0 && range - stream.scrollTop <= 48);
            }}
          >
            {loadError && (
              <div className="wb-rate-banner" role="alert">
                <span>{loadError}</span>
                <Button size="sm" onClick={() => void loadSessionDetail(session.id)}>
                  {t("workbench.session.reload")}
                </Button>
              </div>
            )}
            {events?.length === 0 && !loadError && !isRunning && (
              <section className="wb-session-welcome">
                <span className="wb-session-welcome__icon">
                  <Icon name={toolIcon(session.tool_id)} size={20} />
                </span>
                <h2>{desk?.title ?? session.title}</h2>
                <p>{builtin ? t("workbench.tabs.chatOnly") : codeDesk ? t("workbench.session.codeIntro") : t("workbench.session.noEvents")}</p>
                {!(task && agent) && <div className="wb-session-welcome__prompts">
                  {(codeDesk
                    ? [t("workbench.session.explainProject"), t("workbench.session.reviewChanges"), t("workbench.session.suggestTests")]
                    : [t("workbench.session.makePlan"), t("workbench.session.summarize"), t("workbench.session.makeChecklist")]
                  ).map((suggestion) => (
                    <button
                      key={suggestion}
                      type="button"
                      disabled={!!prompt || sending}
                      onClick={() => {
                        if (sessionDrafts.get(session.id).prompt) return;
                        sessionDrafts.edit(session.id, { prompt: suggestion });
                        inputRef.current?.focus();
                      }}
                    >
                      {suggestion}
                    </button>
                  ))}
                </div>}
              </section>
            )}
            {events?.map(renderEvent)}
            {isRunning && (
              <div className="wb-chat__activity" role="status">
                <Icon name="spinner" size={14} />
                {t("workbench.session.streamingActive")}
              </div>
            )}
          </div>

          <form className="wb-composer" onSubmit={handleSend}>
            {unavailable && (
              <div className="wb-composer__bar wb-chat__notice" role="status">
                <Icon name="alert" size={14} />
                <span>{t(builtin && tool.policyAllowed ? "workbench.tabs.noModel" : "workbench.tabs.toolOff")}</span>
                <Button type="button" variant="link" size="sm" onClick={() => void refreshTools()}>
                  {t("workbench.launchpad.rescan")}
                </Button>
              </div>
            )}
            {error && <div className="wb-chat__notice" role="alert">{error}</div>}
            {task && agent && !source && (
              <div
                className="wb-task-drafts"
                role="group"
                aria-label={t("workbench.taskChat.actions", { number: task.number })}
                title={draftBusy ? t("workbench.session.draftBusy") : task.title}
              >
                <span>#{task.number}</span>
                {(["plan", "review", "progress"] as const).map((intent) => (
                  <button type="button" key={intent} disabled={draftBusy} onClick={() => draftTask(intent)}>
                    <Icon name={intent === "plan" ? "list" : intent === "review" ? "checks" : "note"} size={14} />
                    {t(`workbench.taskChat.${intent}`)}
                  </button>
                ))}
              </div>
            )}
            <div className="wb-chat__editor">
              {source && (
                <div role="status" className="wb-chat__draft-source">
                  <Icon name={source === "task" ? "document" : "reply"} size={14} />
                  {t(source === "task" ? "workbench.taskChat.draft" : "workbench.session.replyDraft")}
                </div>
              )}
              {openAnnotations.length > 0 && (
                <button
                  type="button"
                  className="wb-composer__attach"
                  data-checked={includeAnnotations}
                  aria-pressed={includeAnnotations}
                  onClick={() => sessionDrafts.edit(session.id, { includeAnnotations: !includeAnnotations })}
                >
                  <Icon name={includeAnnotations ? "check" : "edit"} size={14} />
                  <span>{t("workbench.session.attachAnnotations", { count: openAnnotations.length })}</span>
                </button>
              )}
              <Textarea
                ref={inputRef}
                autoGrow
                value={prompt}
                onChange={(e) => sessionDrafts.edit(session.id, { prompt: e.target.value })}
                placeholder={placeholder}
                aria-label={placeholder}
                rows={2}
                onKeyDown={(e) => {
                  if (!e.nativeEvent.isComposing && (e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    void handleSend();
                  }
                }}
              />
              <div className="wb-chat__toolbar">
                <span className="wb-chat__tool" title={toolName}>
                  <Icon name={toolIcon(session.tool_id)} size={16} />
                  <span>{toolName}</span>
                </span>
                <span
                  className="wb-chat__context"
                  title={builtin ? t("workbench.tabs.chatOnly") : hosted ? contextLabel : localPath || contextLabel}
                >
                  <Icon name={builtin ? "message" : hosted ? "cloud" : session.worktree_branch ? "gitPull" : "computer"} size={14} />
                  <span>{contextLabel}</span>
                </span>
                <kbd aria-hidden="true">{shortcut("↵")}</kbd>
                <button
                  type="button"
                  onClick={() => void handleSend()}
                  className="wb-chat__send"
                  title={sendLabel + " (" + shortcut("Enter") + ")"}
                  aria-keyshortcuts="Control+Enter Meta+Enter"
                  disabled={unavailable || sending || isRunning || (!prompt.trim() && (!includeAnnotations || openAnnotations.length === 0))}
                >
                  <Icon name={sending ? "spinner" : "send"} size={18} />
                  <span className="ac-visually-hidden">{sendLabel}</span>
                </button>
              </div>
            </div>
          </form>
        </>
      )}
    </div>
  );
}
