import type { WorkbenchSession } from "@vortoone/client";
import { Button, Chip, Icon, Segmented, Textarea } from "@vortoone/ui";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { RawTerminalView } from "./RawTerminalView";
import { sessionStateKey, sessionStateTone, toolIcon } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export interface AgentStructuredViewProps {
  session: WorkbenchSession;
  onRequestHandover: () => void;
}

export function AgentStructuredView({ session, onRequestHandover }: AgentStructuredViewProps) {
  const { t } = useTranslation();
  const {
    client,
    sessionEvents,
    sessionAnnotations,
    quotaAlertBySession,
    loadSessionDetail,
    bumpDiffRevision,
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

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [events.length]);

  const handleSend = async (e?: FormEvent) => {
    e?.preventDefault();
    const text = prompt.trim();
    const annIds = includeAnnotations ? openAnnotations.map((a) => a.id) : [];
    if (!text && annIds.length === 0) return;

    setSending(true);
    setError(null);
    try {
      const res = await client.sendPrompt(session.id, {
        text: text || t("workbench.diff.defaultFixPrompt"),
        annotationIds: annIds,
        wait: true,
      });
      if (res.session) updateSessionInState(res.session);
      setPrompt("");
      await loadSessionDetail(session.id);
      bumpDiffRevision(session.id);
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

  return (
    <div className="wb-pane">
      <div className="wb-pane__head">
        <div className="wb-pane__title">
          <Icon name={toolIcon(session.tool_id)} size={16} />
          <span>{session.title}</span>
          <Chip tone={sessionStateTone(session.execution_state)}>
            {t(sessionStateKey(session.execution_state))}
          </Chip>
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
          {session.execution_state === "running" && (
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
              events.map((ev) => {
                const payload = ev.payload as Record<string, unknown>;
                const body =
                  typeof payload.text === "string"
                    ? payload.text
                    : typeof payload.message === "string"
                      ? payload.message
                      : JSON.stringify(payload, null, 2);
                const roleLabel =
                  ev.event_type === "user_prompt"
                    ? t("workbench.session.you")
                    : ev.event_type === "system" || ev.event_type === "quota"
                      ? t("workbench.session.system")
                      : session.title;
                const isMono = ev.event_type === "assistant_text" || ev.event_type === "tool_result";
                return (
                  <article key={`${ev.session_id}-${ev.seq}`} className="wb-event" data-kind={ev.event_type}>
                    <header className="wb-event__head">
                      <span>{roleLabel}</span>
                      <span>#{ev.seq}</span>
                    </header>
                    <pre className={isMono ? "wb-event__body wb-event__body--mono" : "wb-event__body"}>
                      {body}
                    </pre>
                  </article>
                );
              })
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
                disabled={sending || (!prompt.trim() && (!includeAnnotations || openAnnotations.length === 0))}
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
