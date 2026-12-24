import type { WorkbenchSession, WorkbenchSessionEvent } from "@vortoone/client";
import { Button, Chip, Icon, Segmented, Textarea } from "@vortoone/ui";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { RawTerminalView } from "./RawTerminalView";
import { sessionStateKey, sessionStateTone, toolIcon } from "./tool-meta";
import { sessionBusy, useWorkbench } from "./WorkbenchProvider";

export interface AgentStructuredViewProps {
  session: WorkbenchSession;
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

export function AgentStructuredView({ session, onRequestHandover }: AgentStructuredViewProps) {
  const { t } = useTranslation();
  const {
    client,
    sessionEvents,
    sessionAnnotations,
    quotaAlertBySession,
    loadSessionDetail,
    launchPrompt,
    updateSessionInState,
  } = useWorkbench();

  const isTerminalOnly = session.tool_kind === "terminal" || session.tool_id === "terminal";
  const [viewMode, setViewMode] = useState<"structured" | "terminal">(
    isTerminalOnly || session.view_mode === "terminal" ? "terminal" : "structured",
  );
  const [prompt, setPrompt] = useState("");
  const [includeAnnotations, setIncludeAnnotations] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const streamEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setViewMode(
      session.tool_kind === "terminal" || session.tool_id === "terminal" || session.view_mode === "terminal"
        ? "terminal"
        : "structured",
    );
    void loadSessionDetail(session.id);
  }, [session.id, session.tool_id, session.tool_kind, session.view_mode, loadSessionDetail]);

  const events = sessionEvents[session.id] ?? [];
  const openAnnotations = (sessionAnnotations[session.id] ?? []).filter((a) => a.status === "open");
  const rateLimited = session.execution_state === "quota_limited" || Boolean(quotaAlertBySession[session.id]);
  const isRunning = sessionBusy(session);
  const usagePill = useMemo(() => formatUsagePill(session.usage), [session.usage]);

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [events.length]);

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
    if (isRunning || sending) return;
    const text = prompt.trim();
    const annIds = includeAnnotations ? openAnnotations.map((a) => a.id) : [];
    if (!text && annIds.length === 0) return;

    setSending(true);
    setError(null);
    try {
      await launchPrompt(session, text || t("workbench.diff.defaultFixPrompt"), annIds);
      setPrompt((current) => current === prompt ? "" : current);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSending(false);
    }
  };

  const handleStop = async () => {
    try {
      const res = await client.stopSession(session.id, false);
      updateSessionInState(res.session);
    } catch {
      // Ignore stop errors.
    }
  };

  const renderEvent = (ev: WorkbenchSessionEvent) => {
    const payload = ev.payload as Record<string, unknown>;

    // 1. Cross-Engine Handover Context Banner
    if (ev.event_type === "system" && payload.kind === "handover") {
      const fromTool = String(payload.fromToolId || "engine");
      const branch = typeof payload.branch === "string" ? payload.branch : "";
      const diffSummary = typeof payload.diffSummary === "string" ? payload.diffSummary : "";
      const note = typeof payload.note === "string" ? payload.note : "";
      return (
        <article key={`${ev.session_id}-${ev.seq}`} className="wb-event" data-kind="system">
          <header className="wb-event__head">
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Icon name="swap" size={14} />
              <strong>{t("workbench.session.handoverCardTitle", { from: fromTool })}</strong>
            </span>
            <span>#{ev.seq}</span>
          </header>
          <div style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: "var(--text-xs)", color: "var(--ink2)" }}>
            {branch && (
              <span>
                Branch: <code style={{ fontFamily: "var(--font-mono)" }}>{branch}</code>
              </span>
            )}
            {diffSummary && <span>{diffSummary}</span>}
            {note && <span>{note}</span>}
          </div>
        </article>
      );
    }

    // 2. Collapsible Thinking / Reasoning block
    if (ev.event_type === "thinking") {
      const text = String(payload.text || "");
      return (
        <details key={`${ev.session_id}-${ev.seq}`} className="wb-event" data-kind="thinking">
          <summary
            className="wb-event__head"
            style={{ cursor: "pointer", listStyle: "none", marginBottom: 0 }}
          >
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Icon name="brainAgent" size={14} />
              <span>{t("workbench.session.thinkingLabel")}</span>
            </span>
            <span>#{ev.seq}</span>
          </summary>
          <pre className="wb-event__body" style={{ marginTop: "var(--space-2)", color: "var(--muted)" }}>
            {text}
          </pre>
        </details>
      );
    }

    // 3. Collapsible Structured Tool Call card
    if (ev.event_type === "tool_call") {
      const toolName = String(payload.tool || "tool");
      const summary = String(payload.summary || "");
      const detailsJson = payload.input ? JSON.stringify(payload.input, null, 2) : "";
      return (
        <details key={`${ev.session_id}-${ev.seq}`} className="wb-event" data-kind="tool_call">
          <summary
            className="wb-event__head"
            style={{ cursor: "pointer", listStyle: "none", marginBottom: 0 }}
          >
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
              <Icon name="codeBlock" size={14} />
              <code style={{ fontFamily: "var(--font-mono)", fontWeight: 600 }}>{toolName}</code>
              {summary && (
                <span
                  style={{
                    color: "var(--muted)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    maxWidth: 340,
                  }}
                  title={summary}
                >
                  {summary}
                </span>
              )}
            </span>
            <Chip tone="neutral">{t("workbench.session.toolCallLabel")}</Chip>
          </summary>
          {detailsJson && (
            <pre className="wb-event__body wb-event__body--mono" style={{ marginTop: "var(--space-2)" }}>
              {detailsJson}
            </pre>
          )}
        </details>
      );
    }

    // 4. Collapsible Tool Result card
    if (ev.event_type === "tool_result") {
      const toolName = String(payload.tool || t("workbench.session.toolResultLabel"));
      const summary = String(payload.summary || "");
      const outText = String(payload.text || "");
      const isErr = Boolean(payload.isError);
      return (
        <details key={`${ev.session_id}-${ev.seq}`} className="wb-event" data-kind="tool_result">
          <summary
            className="wb-event__head"
            style={{ cursor: "pointer", listStyle: "none", marginBottom: 0 }}
          >
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
              <Icon name={isErr ? "alert" : "check"} size={14} />
              <code style={{ fontFamily: "var(--font-mono)" }}>{toolName}</code>
              {summary && (
                <span
                  style={{
                    color: "var(--muted)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    maxWidth: 320,
                  }}
                  title={summary}
                >
                  {summary}
                </span>
              )}
            </span>
            <Chip tone={isErr ? "waiting" : "done"}>
              {isErr ? t("workbench.session.toolFailed") : t("workbench.session.toolOk")}
            </Chip>
          </summary>
          {outText && (
            <pre className="wb-event__body wb-event__body--mono" style={{ marginTop: "var(--space-2)" }}>
              {outText}
            </pre>
          )}
        </details>
      );
    }

    // 5. Standard user prompt / assistant reply / system message
    const body =
      typeof payload.text === "string" && payload.text
        ? payload.text
        : typeof payload.error === "string" && payload.error
          ? payload.error
          : typeof payload.message === "string" && payload.message
            ? payload.message
            : JSON.stringify(payload, null, 2);
    const roleLabel =
      ev.event_type === "user_prompt"
        ? t("workbench.session.you")
        : ev.event_type === "system" || ev.event_type === "quota"
          ? t("workbench.session.system")
          : session.title;
    const isMono = ev.event_type === "assistant_text";
    return (
      <article key={`${ev.session_id}-${ev.seq}`} className="wb-event" data-kind={ev.event_type}>
        <header className="wb-event__head">
          <span>{roleLabel}</span>
          <span>#{ev.seq}</span>
        </header>
        <pre className={isMono ? "wb-event__body wb-event__body--mono" : "wb-event__body"}>{body}</pre>
      </article>
    );
  };

  return (
    <div className="wb-pane">
      <div className="wb-pane__head">
        <div className="wb-pane__title">
          <Icon name={toolIcon(session.tool_id)} size={16} />
          <span>{session.title}</span>
          <Chip tone={sessionStateTone(session.execution_state)}>
            {t(sessionStateKey(session.execution_state))}
          </Chip>
          {usagePill && <Chip tone="neutral">{usagePill}</Chip>}
          {session.worktree_branch && (
            <span className="wb-pane__branch" title={session.worktree_path ?? undefined}>
              {session.worktree_branch}
            </span>
          )}
        </div>
        <div className="wb-pane__controls">
          {!isTerminalOnly && (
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

      {viewMode === "terminal" ? (
        <RawTerminalView session={session} />
      ) : (
        <>
          <div className="wb-stream">
            {events.length === 0 ? (
              <div className="wb-empty">
                <Icon name={toolIcon(session.tool_id)} size={20} />
                <p className="wb-empty__hint">{t("workbench.session.noEvents")}</p>
              </div>
            ) : (
              events.map(renderEvent)
            )}
            {isRunning && (
              <div
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: "var(--text-xs)",
                  color: "var(--muted)",
                  padding: "var(--space-1) var(--space-2)",
                }}
              >
                <span className="wb-dot" data-status="running" />
                <span>{t("workbench.session.streamingActive")}</span>
              </div>
            )}
            <div ref={streamEndRef} />
          </div>

          <form className="wb-composer" onSubmit={handleSend}>
            {error && <div style={{ color: "var(--danger)", fontSize: "var(--text-xs)" }}>{error}</div>}
            {openAnnotations.length > 0 && (
              <div className="wb-composer__bar">
                <button
                  type="button"
                  className="wb-composer__attach"
                  data-checked={includeAnnotations}
                  onClick={() => setIncludeAnnotations((v) => !v)}
                >
                  <Icon name="edit" size={14} />
                  <span>{t("workbench.session.attachAnnotations", { count: openAnnotations.length })}</span>
                </button>
              </div>
            )}
            <div className="wb-composer__row">
              <div className="wb-composer__input">
                <Textarea
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  placeholder={t("workbench.session.promptPlaceholder")}
                  rows={2}
                  onKeyDown={(e) => {
                    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                      e.preventDefault();
                      void handleSend();
                    }
                  }}
                />
              </div>
              <Button
                type="submit"
                icon="send"
                disabled={sending || isRunning || (!prompt.trim() && (!includeAnnotations || openAnnotations.length === 0))}
              >
                {sending ? t("workbench.session.sending") : t("workbench.session.send")}
              </Button>
            </div>
          </form>
        </>
      )}
    </div>
  );
}
