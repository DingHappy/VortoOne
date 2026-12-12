import { ApiError, type Agent, type CodexCommand, type CodexCommandAction, type CodexCommandReceipt, type CodexControlScope, type CodexRuntime,
  type CodexRuntimeStatus, type CodexSessionScope, type CodexUserInputRequest, newClientId, type PersonalCodexSessionSummary } from "@vortoone/client";
import { codexEnterAction, codexTimeline } from "@vortoone/client/lib/codex-session-events";
import { errorText } from "@vortoone/client/lib/errors";
import { isPersonalCodexAttachmentType, PERSONAL_CODEX_ATTACHMENT_BYTES, PERSONAL_CODEX_ATTACHMENT_LIMIT,
  PERSONAL_CODEX_ATTACHMENT_MB } from "@vortoone/client/lib/files";
import { Button, Dialog, DialogBody, DialogFooter, Select } from "@vortoone/ui";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { type ReactNode, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { NavToggle } from "@/components/NavDrawer";
import { useOrg } from "@/components/org-context";
import { readComposerDraft, useComposerDraft } from "@/hooks/useComposerDraft";
import { sessionStore } from "@/lib/storage";
import { PersonalCodexSessionPicker, usePersonalCodexSessions } from "./PersonalCodexSessions";
import { CodexWorkSubmission } from "./CodexWorkSubmission";
import { useCodexCommands } from "./useCodexCommands";
import { useCodexRuntime } from "./useCodexRuntime";
import "./codex-session-panel.css";

type CommandFields = Omit<CodexCommand, "action" | "commandId" | "expectedControlEpoch">;
type RunCommand = (action: CodexCommandAction, fields?: CommandFields, accepted?: () => void, draftAt?: number) => Promise<void>;
type Attachment = { id: string; name: string };
type AgentDispatch = { body: string; clientId: string; expectedControlEpoch: number; attachments?: string[] };

const active = (runtime?: CodexRuntime) => runtime?.turnId || runtime?.currentTurnId || undefined;
const onlineState = (runtime?: CodexRuntime) => runtime && !["offline", "reconciling"].includes(runtime.status);
const permits = (runtime: CodexRuntime | undefined, capability: string) => {
  const capabilities = runtime?.capabilities;
  return Array.isArray(capabilities) ? capabilities.includes(capability) : capabilities?.[capability] !== false;
};

function readAttachments(key: string): Attachment[] {
  try {
    const data: unknown = JSON.parse(sessionStore.get(key) ?? "[]");
    return Array.isArray(data) ? data.filter((row) => typeof row?.id === "string" && typeof row?.name === "string") : [];
  } catch {
    return [];
  }
}

export function CodexSessionPanel({ agent, session, channelId }: { agent: Agent; session: PersonalCodexSessionSummary; channelId: string }) {
  const { org } = useOrg();
  const { query } = usePersonalCodexSessions(agent.id);
  const scope = useMemo<CodexSessionScope>(
    () => ({ orgId: org.id, agentId: agent.id, sessionId: session.id }), [org.id, agent.id, session.id],
  );
  return <SessionControlPanel scope={scope} title={session.title} agent={agent} archived={session.archived}
    channelId={channelId} headerActions={<PersonalCodexSessionPicker agentId={agent.id} current={session} sessions={query.data?.sessions ?? []} />} />;
}

export function ExternalCodexControlPanel({ sessionRef, title, project, shared, paused, headerActions }: {
  sessionRef: string;
  title: string;
  project?: string | null;
  shared: boolean;
  paused: boolean;
  headerActions: ReactNode;
}) {
  const { org } = useOrg();
  const scope = useMemo<CodexControlScope>(
    () => ({ orgId: org.id, source: "local", ref: sessionRef }), [org.id, sessionRef],
  );
  return <SessionControlPanel scope={scope} title={title} project={project} shared={shared} paused={paused} headerActions={headerActions} />;
}

function SessionControlPanel({ scope, agent, title, project, archived = false, shared = false, paused = false, channelId, headerActions }: {
  scope: CodexControlScope;
  agent?: Agent;
  title: string;
  project?: string | null;
  archived?: boolean;
  shared?: boolean;
  paused?: boolean;
  channelId?: string;
  headerActions: ReactNode;
}) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const agentScope = "agentId" in scope ? scope : undefined;
  const scopeKey = "source" in scope ? ["external", scope.ref] : [scope.agentId, scope.sessionId];
  const localKey = [me.user.id, org.id, ...scopeKey].join(".");
  const view = useCodexRuntime(scope, me.user.id);
  const draftKey = ["codex-session", org.id, ...scopeKey].join(":");
  const [draft, setDraft, editor] = useComposerDraft(me.user.id, draftKey);
  const initialDraft = useRef(editor.value);
  const commands = useCodexCommands(view.scope, localKey, view.connected, view.refresh, (draftAt) => {
    if (readComposerDraft(me.user.id, draftKey)?.at === draftAt) editor.confirmSend(initialDraft.current);
  });
  const stop = useCodexCommands(view.scope, `${localKey}.interrupt`, view.connected, view.refresh, () => {});
  const [release, setRelease] = useState(false);
  const [showShare, setShowShare] = useState(false);
  const [showSubmission, setShowSubmission] = useState(false);
  const modelKey = `agentes.codex.model.${localKey}`;
  const [model, setModel] = useState(() => sessionStore.get(modelKey) ?? undefined);
  const [effort, setEffort] = useState(() => sessionStore.get(`${modelKey}.effort`) ?? undefined);
  const [showModels, setShowModels] = useState(false);
  const modelQuery = useQuery({
    queryKey: ["org", org.id, "codex-model-choices", me.user.id, agent?.id],
    queryFn: () => api.agents.personalCodexModel(org.id, agent?.id ?? ""),
    enabled: Boolean(agent) && showModels,
    retry: false,
  });
  const models = modelQuery.data;
  const modelValue = model ?? models?.model ?? "";
  const effortValue = effort ?? (model === undefined ? models?.effort : "") ?? "";

  const attachmentKey = `agentes.codex.attachments.${localKey}`;
  const [attachments, setAttachments] = useState(() => readAttachments(attachmentKey));
  const agentRequestKey = `agentes.codex.agent-dispatch.${localKey}`;
  const [restoredDispatch] = useState((): AgentDispatch | undefined => {
    try {
      const saved = JSON.parse(sessionStore.get(agentRequestKey) ?? "null") as
        (Omit<AgentDispatch, "body"> & { draftAt?: number }) | null;
      const record = readComposerDraft(me.user.id, draftKey);
      const attachmentIds = attachments.map(({ id }) => id);
      if (saved && typeof saved.clientId === "string" && Number.isSafeInteger(saved.expectedControlEpoch) &&
        record?.at === saved.draftAt && (draft.trim() || attachmentIds.length) &&
        JSON.stringify(saved.attachments ?? []) === JSON.stringify(attachmentIds)) {
        return { clientId: saved.clientId, expectedControlEpoch: saved.expectedControlEpoch, body: draft.trim(),
          ...(attachmentIds.length && { attachments: attachmentIds }) };
      }
    } catch {
      // A damaged local receipt cannot be used to authorize a replay.
    }
    return undefined;
  });
  const agentRequest = useRef<AgentDispatch | undefined>(restoredDispatch);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string>();
  const [uploadRef] = useState(() => ({ adding: false }));
  const picker = useRef<HTMLInputElement>(null);
  const composeId = useId();
  const runtime = view.runtime;
  const status: CodexRuntimeStatus = view.connected ? runtime?.status ?? "reconciling" :
    view.syncedAt || view.error ? "offline" : "reconciling";
  const turnId = active(runtime);
  const canWrite = Boolean(runtime?.managed && view.connected && onlineState(runtime) && !archived && !paused);
  const canSteer = permits(runtime, "steer");
  const canInterrupt = permits(runtime, "interrupt");
  const canReviewSubmission = Boolean(canWrite && runtime?.work?.version && !runtime.work.unavailable);
  const dispatch = useMutation({
    mutationFn: (request: NonNullable<typeof agentRequest.current>) => {
      if (!channelId) throw new Error(t("personalCodex.sessions.localOnly"));
      return api.chat.post(org.id, channelId, request, me.user.id);
    },
    meta: { silent: true },
    onSuccess: (_row, request) => {
      agentRequest.current = undefined;
      sessionStore.remove(agentRequestKey);
      setDraft((value) => value.trim() === request.body ? "" : value);
      storeAttachments([]);
      void view.refresh();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status < 500) {
        agentRequest.current = undefined;
        sessionStore.remove(agentRequestKey);
      }
      void view.refresh();
    },
  });
  const disabled = !canWrite || commands.busy || Boolean(commands.pending) || stop.busy || Boolean(stop.pending) ||
    dispatch.isPending || Boolean(agentRequest.current);
  const stopping = status === "stopping" || (Boolean(turnId) && stop.receipt?.status === "accepted" && stop.receipt.turnId === turnId);
  const supportsAttachments = Boolean(agentScope) && permits(runtime, "attachments");
  const canAttach = supportsAttachments && !disabled && status !== "stopping";
  const hasInput = Boolean(draft.trim() || attachments.length);
  const queueVersion = runtime?.queueVersion ?? 0;
  const requests = (runtime?.requests ?? []).filter((request) => request.kind === "userInput");
  const timeline = codexTimeline(view.events);
  const lastDiff = timeline.findLast((item) => item.kind === "diff")?.details;
  const past = useRef<HTMLElement>(null);
  const scrollKey = `agentes.codex.scroll.${localKey}`;
  const [restoredScroll] = useState(() => sessionStore.get(scrollKey));
  const pinned = useRef(restoredScroll === null || restoredScroll === "bottom");
  const restored = useRef(false);

  useLayoutEffect(() => {
    const region = past.current;
    if (!region || !timeline.length) return;
    if (!restored.current && !pinned.current) region.scrollTop = Number(restoredScroll) || 0;
    if (pinned.current) region.scrollTop = region.scrollHeight;
    restored.current = true;
  }, [timeline.length, view.events, restoredScroll]);

  function storeAttachments(next: Attachment[]) {
    setAttachments(next);
    if (next.length) sessionStore.set(attachmentKey, JSON.stringify(next));
    else sessionStore.remove(attachmentKey);
  }

  function chooseModel(nextModel: string, nextEffort: string) {
    setModel(nextModel);
    setEffort(nextEffort);
    sessionStore.set(modelKey, nextModel);
    sessionStore.set(`${modelKey}.effort`, nextEffort);
  }

  async function attach(files: FileList) {
    if (!agentScope || !canAttach || uploadRef.adding) return;
    uploadRef.adding = true;
    setUploading(true);
    setUploadError(undefined);
    const next = [...attachments];
    try {
      for (const file of Array.from(files).slice(0, Math.max(0, PERSONAL_CODEX_ATTACHMENT_LIMIT - next.length))) {
        if (!isPersonalCodexAttachmentType(file.name)) {
          setUploadError(t("personalCodex.attachments.unsupported", { name: file.name }));
        } else if (file.size === 0) {
          setUploadError(t("personalCodex.attachments.empty", { name: file.name }));
        } else if (file.size > PERSONAL_CODEX_ATTACHMENT_BYTES) {
          setUploadError(t("files.tooLarge", { name: file.name, max: PERSONAL_CODEX_ATTACHMENT_MB }));
        } else {
          const artifact = await api.agents.uploadPersonalCodexAttachment(org.id, agentScope.agentId, file, agentScope.sessionId);
          next.push({ id: artifact.id, name: file.name });
        }
      }
    } catch (error) {
      setUploadError(errorText(t, error));
    } finally {
      storeAttachments(next);
      uploadRef.adding = false;
      setUploading(false);
    }
  }

  const run: RunCommand = async (action, fields = {}, accepted, draftAt) => {
    if (!runtime || disabled) return;
    await commands.send({ action, expectedControlEpoch: runtime.controlEpoch, ...fields }, accepted, draftAt);
  };

  function send(action: "send" | "enqueue" | "steer") {
    if (!hasInput || uploading || disabled) return;
    if (shared && action !== "steer") return;
    if (action === "send" && status !== "idle" || action === "steer" && (!canSteer || !turnId || status !== "running")) return;
    if (action === "enqueue" && !["running", "waiting"].includes(status)) return;
    const sent = draft;
    const submitted = editor.value;
    const draftAt = editor.persist() ? readComposerDraft(me.user.id, draftKey)?.at : undefined;
    void run(action, {
      ...(sent.trim() && { input: [{ type: "text", text: sent.trim() }] }),
      ...(attachments.length && { attachmentIds: attachments.map(({ id }) => id) }),
      ...(action === "steer" && { expectedTurnId: turnId }),
      ...(action === "enqueue" && { expectedQueueVersion: queueVersion }),
      ...(agent && action !== "steer" && model !== undefined && { model, effort: effortValue }),
    }, () => {
      editor.confirmSend(submitted);
      storeAttachments([]);
    }, draftAt);
  }

  function askAgent() {
    if (!channelId || !runtime || !canWrite || dispatch.isPending || commands.pending || uploading) return;
    if (agentRequest.current) {
      dispatch.mutate(agentRequest.current);
      return;
    }
    if (runtime.controller !== "agent" || status !== "idle" || !hasInput) return;
    const request = {
      body: draft.trim(), clientId: newClientId(), expectedControlEpoch: runtime.controlEpoch,
      ...(attachments.length && { attachments: attachments.map(({ id }) => id) }),
    };
    agentRequest.current = request;
    editor.persist();
    sessionStore.set(agentRequestKey, JSON.stringify({ clientId: request.clientId,
      expectedControlEpoch: request.expectedControlEpoch, attachments: request.attachments,
      draftAt: readComposerDraft(me.user.id, draftKey)?.at }));
    dispatch.mutate(request);
  }

  const receipt = commands.receipt;
  const writable = canWrite && !commands.pending;
  const commandFailure = commands.error ?? (receipt?.code ? new ApiError(409, receipt.code, receipt.message ?? "") : undefined);
  const errorCode = commandFailure instanceof ApiError ? commandFailure.code : undefined;
  const staleTurn = errorCode === "turn_mismatch" || errorCode === "turn_ended" || errorCode === "codex_turn_changed";
  const lastSync = view.syncedAt?.toLocaleTimeString(i18n.language);
  const submitAction = status === "running" || status === "waiting" ? "enqueue" : "send";

  function addToDraft(text: string) {
    setDraft((value) => value.trim() ? `${value.trimEnd()}\n\n${text}` : text);
    requestAnimationFrame(() => document.getElementById(composeId)?.focus());
  }

  const Container = agentScope ? "main" : "section";
  return (
    <Container className="channel codex-control" aria-label={t("personalCodex.control.managed")}>
      <header className="channel__header codex-control__header">
        <NavToggle />
        <div className="codex-control__identity">
          {agent ? <Link to="/org/$orgId/dm/agent/$agentId" params={{ orgId: org.id, agentId: agent.id }}
            search={{ agentInbox: true }} className="muted small">{agent.name}</Link> :
            <Link to="/org/$orgId/codex-sessions" params={{ orgId: org.id }} search={{ source: "local" }}
              className="muted small">{t("externalCodex.localHistory")}</Link>}
          <h1>{title || t("personalCodex.sessions.original")}</h1>
          <span className="muted small">Codex{(runtime?.project || agent?.personalCodexProject || project) &&
            ` · ${runtime?.project || agent?.personalCodexProject || project}`}
            {runtime?.work?.title || runtime?.work?.label ? ` · ${runtime.work.title || runtime.work.label}` : ""}</span>
        </div>
        <div className="codex-control__header-actions">
          {headerActions}
          {agent && <Button size="sm" variant="ghost" aria-expanded={showModels} onClick={() => setShowModels(!showModels)}>
            {runtime?.model || t("personalCodex.model.title")}
          </Button>}
          {agentScope && runtime?.work?.version && <Button size="sm" variant="ghost" disabled={!canWrite || runtime.work.changed}
            onClick={() => setShowShare(true)}>{t("personalCodex.control.share")}</Button>}
          {agentScope && runtime?.work?.version && <Button size="sm" variant="ghost" disabled={!canReviewSubmission}
            onClick={() => setShowSubmission(true)}>{t("personalCodex.submission.title")}</Button>}
        </div>
      </header>
      {showModels && <div className="codex-control__models">
        {modelQuery.isPending && <span role="status">{t("common.loading")}</span>}
        {modelQuery.isError && <span role="alert">{errorText(t, modelQuery.error)}</span>}
        {models && <>
          <Select aria-label={t("personalCodex.model.label")} value={modelValue}
            options={[{ value: "", label: t("personalCodex.model.default") }, ...models.models.map(({ id, label }) => ({ value: id, label }))]}
            onValueChange={(value) => chooseModel(value, "")} />
          <Select aria-label={t("personalCodex.effort.label")} value={effortValue}
            options={[{ value: "", label: t("personalCodex.effort.default") },
              ...(models.models.find(({ id }) => id === modelValue)?.efforts ?? []).map((value) => ({ value, label: value }))]}
            onValueChange={(value) => chooseModel(modelValue, value)} />
          <span className="small muted">{t("personalCodex.model.nextTurn")}</span>
        </>}
      </div>}
      <div className="codex-control__bar" role="status">
        <span className="codex-control__state" data-status={status}>{t(`personalCodex.control.status.${status}`)}</span>
        {shared ? <span className="codex-control__state codex-control__state--shared">{t("externalCodex.sharedMode")}</span> :
          runtime && <span className="muted">{t(runtime.controller === "human" ? "personalCodex.control.yours" :
            "personalCodex.control.agentControls", { agent: agent?.name })}</span>}
        {!view.connected && lastSync && <span className="small muted">{t("personalCodex.control.synced", { time: lastSync })}</span>}
        <div className="codex-control__actions">
          {agent && runtime?.controller === "agent" && <Button size="sm" variant="primary" disabled={disabled}
            onClick={() => void run("takeover")}>{t("personalCodex.control.takeover")}</Button>}
          {agent && runtime?.controller === "human" && permits(runtime, "release") && <Button size="sm" variant="ghost" disabled={disabled}
            onClick={() => runtime.pendingRelease ? void run("takeover") : setRelease(true)}>
            {t(runtime.pendingRelease ? "personalCodex.control.cancelRelease" : "personalCodex.control.release", { agent: agent.name })}
          </Button>}
          {turnId && <Button size="sm" variant="ghost" icon="stop" disabled={!canWrite || !canInterrupt || stop.busy || Boolean(stop.pending) || stopping}
            onClick={() => { if (runtime) void stop.send({ action: "interrupt", expectedControlEpoch: runtime.controlEpoch, expectedTurnId: turnId }); }}>
            {t(stopping ? "personalCodex.control.status.stopping" : "personalCodex.control.stop")}
          </Button>}
          {!view.connected && <Button size="sm" variant="ghost" onClick={view.retry}>{t("common.retry")}</Button>}
        </div>
      </div>
      <section className="codex-control__timeline" ref={past} aria-label={t("personalCodex.control.timeline")}
        onScroll={(event) => {
          const region = event.currentTarget;
          pinned.current = region.scrollHeight - region.clientHeight - region.scrollTop < 32;
          sessionStore.set(scrollKey, pinned.current ? "bottom" : String(region.scrollTop));
        }}>
        {view.cursor != null && <Button size="sm" variant="ghost" loading={view.loadingOlder}
          onClick={() => void view.loadOlder()}>{t("personalCodex.control.older")}</Button>}
        {view.incomplete && <p className="small muted">{t("personalCodex.control.incomplete")}</p>}
        {view.error != null && <p role="alert">{errorText(t, view.error)}</p>}
        {runtime?.reason && <p className="small muted" role="status">{runtime.reason}</p>}
        {runtime?.work?.changed && <p className="small muted" role="status">{t("personalCodex.control.workChanged")}</p>}
        {(runtime?.delivery || runtime?.checkpoint) && <details className="codex-control__tool">
          <summary>{t(runtime.delivery?.verified ? "personalCodex.control.deliveryReady" : "personalCodex.control.deliveryChecking")}</summary>
          {runtime.delivery && <p className="small">
            {runtime.delivery.branch} <code>{runtime.delivery.head.slice(0, 8)}</code>
            {typeof runtime.delivery.files === "number" && <span> · {t("personalCodex.control.deliveryFiles", { count: runtime.delivery.files })}</span>}
          </p>}
          {Array.isArray(runtime.delivery?.files) && <ul>{runtime.delivery.files.map((file) => <li key={file}><code>{file}</code></li>)}</ul>}
          {runtime.checkpoint && <p className="small muted">{t("personalCodex.control.checkpoint", { head: runtime.checkpoint.slice(0, 8) })}</p>}
        </details>}
        {runtime && timeline.length === 0 && <p className="codex-control__empty muted">{t("personalCodex.control.empty")}</p>}
        {timeline.map((entry) => entry.kind === "command" || entry.kind === "diff" ? (
          <details className="codex-control__tool" key={entry.id}>
            <summary>{entry.kind === "diff" ? t("personalCodex.control.diff") : entry.text || t("personalCodex.control.command")}
              {entry.exitCode !== undefined && <span className="muted small">{t("personalCodex.control.exitCode", { code: entry.exitCode })}</span>}
            </summary>
            {entry.details && <pre>{entry.details}</pre>}
          </details>
        ) : (
          <article className="codex-control__entry" key={entry.id} data-kind={entry.kind}>
            <strong>{entry.kind === "turn" ? t(entry.status === "interrupted" ? "personalCodex.control.turn.interrupted" :
              entry.status === "completed" ? "personalCodex.control.turn.completed" : "personalCodex.control.turn.failed") :
              t(`personalCodex.control.item.${entry.kind}`)}</strong>
            {entry.text && <p>{entry.text}</p>}
          </article>
        ))}
      </section>
      <div className="codex-control__footer">
        {!shared && requests.map((request) => <CodexQuestion key={request.requestId} request={request} disabled={disabled} run={run} />)}
        {agentScope && runtime?.work?.version && Boolean(runtime.work.requests?.length) && <CodexWorkRequests
          scope={agentScope} work={runtime.work} disabled={!view.connected || runtime.work.unavailable === true || archived}
          refresh={view.refresh} add={addToDraft} />}
        {!shared && runtime && (runtime.queue?.length > 0 || runtime.queuePaused) && (
          <CodexQueue runtime={runtime} disabled={disabled} run={run} />
        )}
        {commandFailure != null && <p className="codex-control__feedback" role="alert">
          {staleTurn ? t("personalCodex.control.turnEnded") : errorText(t, commandFailure)}
        </p>}
        {dispatch.isError && <p className="codex-control__feedback" role="alert">{errorText(t, dispatch.error)}</p>}
        {stop.error != null && <p className="codex-control__feedback" role="alert">{errorText(t, stop.error)}</p>}
        {stop.receipt?.code && <p className="codex-control__feedback" role="alert">
          {errorText(t, new ApiError(409, stop.receipt.code, stop.receipt.message ?? ""))}
        </p>}
        {stop.pending && <div className="codex-control__receipt" role="status">
          <Button variant="ghost" size="sm" disabled={!view.connected || stop.busy} onClick={() => void stop.check()}>
            {t("personalCodex.control.checkStop")}
          </Button>
          {stop.canRetry && stop.error != null && <Button variant="ghost" size="sm" disabled={!view.connected || stop.busy}
            onClick={() => void stop.retry()}>{t("common.retry")}</Button>}
        </div>}
        {dispatch.isSuccess && agent && <p className="small muted codex-control__feedback" role="status">{t("personalCodex.control.sentToAgent", { agent: agent.name })}</p>}
        {receipt && !receipt.code && <ReceiptLine receipt={receipt} />}
        {commands.pending && <div className="codex-control__receipt" role="status">
          <span>{t("personalCodex.control.pendingReceipt")}</span>
          <Button variant="ghost" size="sm" disabled={!view.connected || commands.busy} onClick={() => void commands.check()}>
            {t("personalCodex.control.checkReceipt")}
          </Button>
          {commands.canRetry && commands.error != null && <Button variant="ghost" size="sm" disabled={!view.connected || commands.busy}
            onClick={() => void commands.retry()}>{t("common.retry")}</Button>}
        </div>}
        {archived || (shared && status !== "running") ? <p className="muted">{t(archived ? "personalCodex.sessions.readOnly" :
          status === "idle" ? "externalCodex.sharedWait" : "externalCodex.sharedCheckOriginal")}</p> : <div className="codex-control__compose">
          <label className="small" htmlFor={composeId}>{t("personalCodex.control.compose")}</label>
          <textarea id={composeId} value={draft} rows={3} maxLength={20000}
            onChange={(event) => setDraft(event.currentTarget.value)}
            onKeyDown={(event) => {
              const action = codexEnterAction(event.nativeEvent, status);
              if (action && (!shared || action === "steer")) {
                event.preventDefault();
                send(action);
              }
            }} />
          {uploadError && <p role="alert" className="small">{uploadError}</p>}
          {attachments.length > 0 && <div className="codex-control__attachments">
            {attachments.map((file) => <span className="codex-control__attachment" key={file.id}>{file.name}
              <Button size="sm" variant="ghost" icon="close" iconOnly aria-label={t("personalCodex.control.removeFile", { name: file.name })}
                disabled={uploading || !writable} onClick={() => storeAttachments(attachments.filter(({ id }) => id !== file.id))} />
            </span>)}
            <span className="small muted">{t("personalCodex.attachments.transfer")}</span>
          </div>}
          <div className="codex-control__actions">
            <input type="file" ref={picker} accept=".pdf,.docx,.txt,.md" multiple hidden onChange={(event) => {
              if (event.currentTarget.files?.length) void attach(event.currentTarget.files);
              event.currentTarget.value = "";
            }} />
            {supportsAttachments && <Button size="sm" variant="ghost" disabled={!canAttach || attachments.length >= PERSONAL_CODEX_ATTACHMENT_LIMIT}
              loading={uploading} onClick={() => picker.current?.click()}>{t("personalCodex.attachments.add")}</Button>}
            {(status === "running" || status === "waiting") && <Button size="sm" variant="ghost" disabled={disabled || !canSteer || uploading || !hasInput || status === "waiting"}
              onClick={() => send("steer")} title={t("personalCodex.control.steerShortcut")}>{t("personalCodex.control.steer")}</Button>}
            {agentRequest.current && !dispatch.isPending && <Button size="sm" variant="ghost" disabled={!canWrite}
              onClick={askAgent}>{t("common.retry")}</Button>}
            {agent && runtime?.controller === "agent" && status === "idle" && <Button size="sm" variant="ghost"
              loading={dispatch.isPending} disabled={disabled || uploading || !hasInput} onClick={askAgent}>
              {t("personalCodex.control.sendToAgent", { agent: agent.name })}
            </Button>}
            {!shared && <Button size="sm" variant="primary" icon="arrowUp" disabled={disabled || uploading || !hasInput || status === "stopping"}
              onClick={() => send(submitAction)}>
              {t(submitAction === "enqueue" ? "personalCodex.control.enqueue" : runtime?.controller === "agent" ?
                "personalCodex.control.sendAsYou" : "personalCodex.control.send")}
            </Button>}
          </div>
        </div>}
      </div>
      {agent && release && runtime && <CodexRelease agent={agent.name} runtime={runtime} lastDiff={lastDiff} close={() => setRelease(false)}
        disabled={disabled || requests.length > 0} run={run} />}
      {agentScope && showShare && runtime?.work?.version && <ShareCodexProgress scope={agentScope} work={runtime.work}
        disabled={!canWrite || runtime.work.changed === true} close={() => setShowShare(false)} />}
      {agentScope && showSubmission && <CodexWorkSubmission scope={agentScope} channelId={runtime?.work?.channelId}
        workVersion={runtime?.work?.version} disabled={!canReviewSubmission} refresh={view.refresh}
        close={() => setShowSubmission(false)} addToDraft={addToDraft} />}
    </Container>
  );
}

function CodexWorkRequests({ scope, work, disabled, add, refresh }: {
  scope: CodexSessionScope;
  work: NonNullable<CodexRuntime["work"]>;
  disabled: boolean;
  add: (text: string) => void;
  refresh: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const api = useApi();
  const router = useRouter();
  const dismiss = useMutation({
    mutationFn: (id: string) => api.agents.dismissCodexWorkRequest(scope, id, work.version ?? ""),
    meta: { silent: true },
    onSuccess: refresh,
  });
  return (
    <section className="codex-control__request" aria-label={t("personalCodex.control.workRequests")}>
      <strong>{t("personalCodex.control.workRequests")}</strong>
      {work.requests?.map((item) => {
        const channelId = item.channelId ?? work.channelId;
        const threadId = item.threadId ?? work.threadId;
        const search = { m: item.messageId ?? item.id };
        const origin = threadId ? router.buildLocation({
          to: "/org/$orgId/threads/$threadId", params: { orgId: scope.orgId, threadId }, search,
        }).href : channelId ? router.buildLocation({
          to: "/org/$orgId/c/$channelId", params: { orgId: scope.orgId, channelId }, search,
        }).href : undefined;
        return <article className="codex-control__work-request" key={item.id}>
          <p>{item.text}</p>
          <div className="codex-control__actions">
            {origin && <a className="ac-link" href={origin}>{t("personalCodex.control.workRequestSource")}</a>}
            <Button size="sm" variant="default" disabled={disabled} onClick={() => add(origin ?
              `${item.text}\n${t("personalCodex.control.workRequestSource")} ${origin}` : item.text)}>
              {t("personalCodex.control.workRequestDraft")}
            </Button>
            <Button size="sm" variant="ghost" disabled={disabled || dismiss.isPending} onClick={() => dismiss.mutate(item.id)}>
              {t("personalCodex.control.workRequestDismiss")}
            </Button>
          </div>
        </article>;
      })}
      {dismiss.error && <p role="alert">{errorText(t, dismiss.error)}</p>}
    </section>
  );
}

function ShareCodexProgress({ scope, work, close, disabled }: {
  scope: CodexSessionScope;
  work: NonNullable<CodexRuntime["work"]>;
  close: () => void;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const api = useApi();
  const [text, setText] = useState("");
  const [version] = useState(work.version);
  const id = useId();
  const previous = useRef<{ commandId: string; workVersion: string; text: string } | undefined>(undefined);
  const share = useMutation({
    mutationFn: (value: string) => {
      if (version === undefined) throw new Error(t("personalCodex.control.workChanged"));
      if (previous.current?.text !== value) previous.current = { commandId: newClientId(), workVersion: version, text: value };
      return api.agents.shareCodexProgress(scope, previous.current);
    },
    meta: { silent: true },
  });
  return (
    <Dialog open title={t("personalCodex.control.share")} closeLabel={t("common.close")}
      onOpenChange={(open) => { if (!open && !share.isPending) close(); }}>
      <DialogBody>
        {share.isSuccess ? <p role="status">{t("personalCodex.control.shared")}</p> : <div className="codex-control__compose">
          <label htmlFor={id}>{t("personalCodex.control.shareLabel", { work: work.title || work.label })}</label>
          <textarea id={id} rows={5} maxLength={2000} value={text} disabled={share.isPending}
            onChange={(event) => setText(event.currentTarget.value)} />
          {share.isError && <p role="alert">{errorText(t, share.error)}</p>}
        </div>}
      </DialogBody>
      <DialogFooter>
        <Button onClick={close} disabled={share.isPending} variant="ghost">{t(share.isSuccess ? "common.close" : "common.cancel")}</Button>
        {!share.isSuccess && <Button disabled={disabled || version !== work.version || !text.trim()} loading={share.isPending}
          onClick={() => share.mutate(text.trim())} variant="primary">{t("personalCodex.control.share")}</Button>}
      </DialogFooter>
    </Dialog>
  );
}

function ReceiptLine({ receipt }: { receipt: CodexCommandReceipt }) {
  const { t } = useTranslation();
  return <p className="small muted codex-control__feedback" role="status">{t(`personalCodex.control.receipt.${receipt.status}`)}</p>;
}

function CodexQuestion({ request, disabled, run }: { request: CodexUserInputRequest; disabled: boolean; run: RunCommand }) {
  const { t } = useTranslation();
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [sent, setSent] = useState(false);
  const name = useId();
  const valid = request.questions.every(({ id }) => Boolean(answers[id]?.trim()));
  return (
    <form className="codex-control__request" onSubmit={(event) => {
      event.preventDefault();
      if (!valid || sent || disabled) return;
      void run("answer", {
        requestId: request.requestId,
        expectedTurnId: request.turnId,
        answers: Object.fromEntries(request.questions.map(({ id }) => [id, { answers: [answers[id] ?? ""] }])),
      }, () => { setAnswers({}); setSent(true); });
    }}>
      <strong>{t("personalCodex.control.request")}</strong>
      {request.questions.map((question) => (
        <fieldset key={question.id} disabled={disabled || sent}>
          <legend>{question.question}</legend>
          {question.options?.map((option) => <label className="codex-control__option" key={option.label}>
            <input type="radio" name={`${name}-${question.id}`} value={option.label}
              checked={answers[question.id] === option.label} onChange={() => setAnswers({ ...answers, [question.id]: option.label })} />
            {option.label} {option.description && <span className="muted small">{option.description}</span>}
          </label>)}
          {(!question.options?.length || question.isOther) && <input type={question.isSecret ? "password" : "text"}
            aria-label={question.header || question.question} autoComplete="off"
            value={question.options?.some((option) => option.label === answers[question.id]) ? "" : answers[question.id] ?? ""}
            onChange={(event) => setAnswers({ ...answers, [question.id]: event.currentTarget.value })} />}
        </fieldset>
      ))}
      <Button variant="primary" size="sm" type="submit" disabled={!valid || sent || disabled}>{t("personalCodex.control.answer")}</Button>
    </form>
  );
}

function CodexQueue({ runtime, disabled, run }: { runtime: CodexRuntime; disabled: boolean; run: RunCommand }) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState<string>();
  const [edit, setEdit] = useState("");
  const [dragging, setDragging] = useState<string>();
  const version = { expectedQueueVersion: runtime.queueVersion };
  const queue = (runtime.queue ?? []).filter((item) => item.status === "queued" || item.status === "sending");
  const running = runtime.status === "running" && active(runtime);
  const label = t("personalCodex.control.queue", { count: queue.length });
  return (
    <section className="codex-control__queue" aria-label={label}>
      <div className="codex-control__queue-header">
        <strong>{label}</strong>
        <Button variant="ghost" size="sm" disabled={disabled} onClick={() => void run(runtime.queuePaused ? "resumeQueue" : "pause", version)}>
          {t(runtime.queuePaused ? "personalCodex.control.resumeQueue" : "personalCodex.control.pauseQueue")}
        </Button>
      </div>
      {queue.length > 0 && <ol>
        {queue.map((item, position) => {
          const text = item.input?.map((part) => part.text).join("\n") ?? "";
          const actions = { ...version, targetCommandId: item.commandId };
          const locked = disabled || item.status !== "queued";
          return <li key={item.commandId} draggable={!locked && editing !== item.commandId}
            onDragStart={(event) => { setDragging(item.commandId); event.dataTransfer.setData("text/plain", String(position + 1)); }}
            onDragEnd={() => setDragging(undefined)}
            onDragOver={(event) => { if (dragging && !locked) event.preventDefault(); }}
            onDrop={(event) => {
              event.preventDefault();
              if (dragging && dragging !== item.commandId && !locked) void run("move", { ...version, targetCommandId: dragging, position });
              setDragging(undefined);
            }}>
            {editing === item.commandId ? <form className="codex-control__queue-edit" onSubmit={(event) => {
              event.preventDefault();
              if (edit.trim() || item.attachmentIds?.length) void run("edit", {
                ...actions, ...(edit.trim() && { input: [{ type: "text", text: edit.trim() }] }),
                attachmentIds: item.attachmentIds, model: item.model, effort: item.effort,
              }, () => setEditing(undefined));
            }}>
              <textarea aria-label={t("personalCodex.control.editQueue")} value={edit} rows={2} onChange={(event) => setEdit(event.currentTarget.value)} />
              <Button size="sm" type="submit" disabled={locked || !(edit.trim() || item.attachmentIds?.length)}>{t("common.save")}</Button>
              <Button size="sm" variant="ghost" onClick={() => setEditing(undefined)}>{t("common.cancel")}</Button>
            </form> : <>
              <span className="codex-control__queue-text" title={text}>{text}</span>
              <div className="codex-control__actions">
                <Button size="sm" variant="ghost" icon="arrowUp" iconOnly aria-label={t("personalCodex.control.moveUp")}
                  disabled={locked || position === 0} onClick={() => void run("move", { ...actions, position: position - 1 })} />
                <Button size="sm" variant="ghost" icon="arrowDown" iconOnly aria-label={t("personalCodex.control.moveDown")}
                  disabled={locked || position === queue.length - 1} onClick={() => void run("move", { ...actions, position: position + 1 })} />
                <Button size="sm" variant="ghost" icon="edit" iconOnly aria-label={t("personalCodex.control.editQueue")}
                  disabled={locked} onClick={() => { setEditing(item.commandId); setEdit(text); }} />
                <Button size="sm" variant="ghost" icon="close" iconOnly aria-label={t("personalCodex.control.removeQueue")}
                  disabled={locked} onClick={() => void run("remove", actions)} />
                {running && <Button size="sm" variant="ghost" disabled={locked}
                  onClick={() => void run("steer", { ...actions, expectedTurnId: running })}>{t("personalCodex.control.steer")}</Button>}
              </div>
            </>}
          </li>;
        })}
      </ol>}
    </section>
  );
}

function CodexRelease({ agent, runtime, lastDiff, close, disabled, run }: {
  agent: string;
  runtime: CodexRuntime;
  lastDiff?: string;
  close: () => void;
  disabled: boolean;
  run: RunCommand;
}) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<string[]>([]);
  const candidates = (runtime.queue ?? []).filter(({ status }) => status === "queued" || status === "fenced");
  return (
    <Dialog open title={t("personalCodex.control.release", { agent })} closeLabel={t("common.close")}
      onOpenChange={(open) => { if (!open) close(); }}>
      <DialogBody>
        <p>{t(active(runtime) ? "personalCodex.control.releaseAfter" : "personalCodex.control.releaseHint", { agent })}</p>
        {runtime.requests?.length > 0 && <p role="status">{t("personalCodex.control.releaseWaiting")}</p>}
        {runtime.work?.version && <p className="small muted">{t("personalCodex.control.workVersion", { version: runtime.work.version })}</p>}
        {lastDiff && <details className="codex-control__tool">
          <summary>{t("personalCodex.control.diff")}</summary><pre>{lastDiff}</pre>
        </details>}
        {candidates.map(({ commandId, input }) => <label key={commandId} className="codex-control__option">
          <input type="checkbox" checked={selected.includes(commandId)} onChange={(event) =>
            setSelected(event.currentTarget.checked ? [...selected, commandId] : selected.filter((id) => id !== commandId))} />
          {input?.map(({ text }) => text).join("\n")}
        </label>)}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={close}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={disabled} onClick={() => void run("release", {
          expectedQueueVersion: runtime.queueVersion,
          continueCommandIds: selected.filter((id) => candidates.some(({ commandId }) => commandId === id)),
        }, close)}>{t("personalCodex.control.release", { agent })}</Button>
      </DialogFooter>
    </Dialog>
  );
}
