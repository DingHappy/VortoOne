import { ApiError, createRequester, keys } from "@vortoone/client";
import { formatFullDate } from "@vortoone/client/lib/format";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Input, Textarea } from "@vortoone/ui";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

const request = createRequester();
const MAX_PROMPT = 3000;

interface Connection {
  enabled: boolean;
  connected: boolean;
  expiresAt?: string;
  connectorUrl?: string | null;
  grantId?: string;
}

interface Grant {
  token: string;
  expiresAt: string;
  connectorUrl?: string | null;
  grantId?: string;
}

interface Delivery {
  taskId: string;
  status: "waiting" | "pending" | "read" | "replied" | "disconnected" | "blocked";
  issueId: string;
  replyId?: string;
  wasRead?: boolean;
  reason?: "task_not_open" | "reviewer_cannot_edit" | "source_unavailable";
}

type Action = "check" | "connect" | "revoke" | "share";
type CopyTarget = "connector" | "token";
type TaskError = "checkFailed" | "changeUncertain" | "sendUncertain" | "sendRefused" |
  "deliveryChanged" | "reviewerCannotEdit" | "taskNotOpen" | "sourceUnavailable" | "taskLimit";

function unavailable(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

function blockedReason(reason?: string): TaskError | undefined {
  switch (reason) {
    case "reviewer_cannot_edit": return "reviewerCannotEdit";
    case "task_not_open": return "taskNotOpen";
    case "source_unavailable": return "sourceUnavailable";
    case "task_limit": return "taskLimit";
    default: return undefined;
  }
}

async function readStatus(endpoint: string, taskEndpoint: string) {
  const [connection, { delivery }] = await Promise.all([
    request<Connection>(endpoint),
    request<{ delivery: Delivery | null }>(taskEndpoint),
  ]);
  return { connection, delivery };
}

export function PersonalMuseTask({
  orgId, channelId, issueId, sourceThreadId, assigneeName, openIssue,
}: {
  orgId: string;
  channelId: string;
  issueId: string;
  sourceThreadId: string;
  assigneeName: string;
  openIssue: boolean;
}) {
  const { t } = useTranslation();
  const endpoint = `/api/app/organizations/${encodeURIComponent(orgId)}/channels/${encodeURIComponent(channelId)}/personal-muse`;
  const [enabledEndpoint, setEnabledEndpoint] = useState<string>();
  const [open, setOpen] = useState(false);
  const hide = useCallback(() => {
    setOpen(false);
    setEnabledEndpoint(undefined);
  }, []);

  useEffect(() => {
    let current = true;
    void request<Connection>(endpoint).then((status) => {
      if (current) setEnabledEndpoint(status.enabled ? endpoint : undefined);
    }).catch(() => { /* unavailable or unsupported: the entry stays hidden */ });
    return () => { current = false; };
  }, [endpoint]);

  if (enabledEndpoint !== endpoint) return null;
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>{t("personalMuse.action")}</Button>
      {open && (
        <MuseTaskDialog
          key={`${endpoint}/${issueId}`}
          endpoint={endpoint}
          orgId={orgId}
          channelId={channelId}
          issueId={issueId}
          sourceThreadId={sourceThreadId}
          assigneeName={assigneeName}
          openIssue={openIssue}
          onHide={hide}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function MuseTaskDialog({
  endpoint, orgId, channelId, issueId, sourceThreadId, assigneeName, openIssue, onHide, onClose,
}: {
  endpoint: string;
  orgId: string;
  channelId: string;
  issueId: string;
  sourceThreadId: string;
  assigneeName: string;
  openIssue: boolean;
  onHide: () => void;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const taskEndpoint = `${endpoint}/tasks/${encodeURIComponent(issueId)}`;
  const fields = useId();
  const inFlight = useRef(true);
  const [busy, setBusy] = useState<Action | undefined>("check");
  const [connection, setConnection] = useState<Connection>();
  const [needsStatusCheck, setNeedsStatusCheck] = useState(false);
  const [delivery, setDelivery] = useState<Delivery | null>();
  const [grant, setGrant] = useState<Grant & { copied: boolean }>();
  const [prompt, setPrompt] = useState("");
  const [confirmRevoke, setConfirmRevoke] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const [copyNote, setCopyNote] = useState<{ target: CopyTarget; copied: boolean }>();
  const [error, setError] = useState<TaskError>();

  const applyConnection = useCallback((status: Connection) => {
    if (!status.enabled) {
      onHide();
      return false;
    }
    setConnection(status);
    setNeedsStatusCheck(false);
    setGrant((previous) => status.connected && status.grantId && previous?.grantId === status.grantId
      ? previous : undefined);
    return true;
  }, [onHide]);

  useEffect(() => {
    let current = true;
    void readStatus(endpoint, taskEndpoint).then((result) => {
      if (current && applyConnection(result.connection)) setDelivery(result.delivery);
    }).catch((failure: unknown) => {
      if (!current) return;
      if (unavailable(failure)) onHide();
      else {
        setNeedsStatusCheck(true);
        setError("checkFailed");
      }
    }).finally(() => {
      if (current) {
        inFlight.current = false;
        setBusy(undefined);
      }
    });
    return () => { current = false; };
  }, [applyConnection, endpoint, onHide, taskEndpoint]);

  const connectorUrl = connection?.connectorUrl;
  const connected = connection?.connected;
  const expires = connected && connection.expiresAt && Number.isFinite(Date.parse(connection.expiresAt))
    ? formatFullDate(i18n.language, connection.expiresAt)
    : undefined;
  const retry = delivery?.status === "disconnected";
  const grantId = connection?.grantId;
  const uncopiedToken = Boolean(grant && !grant.copied);
  const offerShare = openIssue && connected && (delivery === null || (retry && Boolean(grantId)));
  const canShare = offerShare && Boolean(connectorUrl) &&
    prompt.length <= MAX_PROMPT && Boolean(prompt.trim()) && !busy && !confirmRevoke && !needsStatusCheck;
  const deliveryStatus = delivery?.status === "pending" ? "waiting" : delivery?.status;
  const blocked = blockedReason(delivery?.reason) ?? (retry && !openIssue ? "taskNotOpen" : undefined);

  useEffect(() => {
    if (!uncopiedToken) return;
    function warnBeforeLeave(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", warnBeforeLeave);
    return () => window.removeEventListener("beforeunload", warnBeforeLeave);
  }, [uncopiedToken]);

  async function refresh() {
    const result = await readStatus(endpoint, taskEndpoint);
    if (!applyConnection(result.connection)) return;
    setDelivery(result.delivery);
  }

  function refreshTaskQueries() {
    void queryClient.invalidateQueries({ queryKey: keys.issues(orgId) });
    void queryClient.invalidateQueries({ queryKey: ["org", orgId, "channel", channelId, "board"] });
  }

  async function run(action: Action) {
    if (inFlight.current || (action === "share" && !canShare)) return;
    inFlight.current = true;
    setBusy(action);
    setError(undefined);
    setCopyNote(undefined);
    let checking = action === "check";
    try {
      if (action === "connect") {
        const result = await request<Grant>(endpoint, { method: "POST", json: {} });
        applyConnection({ enabled: true, connected: true, expiresAt: result.expiresAt,
          connectorUrl: result.connectorUrl ?? connectorUrl, grantId: result.grantId });
        setConfirmClose(false);
        setGrant({ ...result, copied: false });
      } else if (action === "revoke") {
        await request(endpoint, { method: "DELETE" });
        setConfirmRevoke(false);
        applyConnection({ enabled: true, connected: false, connectorUrl });
        refreshTaskQueries();
        checking = true;
        await refresh();
      } else if (action === "share") {
        const json = retry && grantId ? { prompt, retry: true, grantId } : { prompt };
        const result = await request<Delivery>(taskEndpoint, { method: "POST", json });
        if (result?.issueId !== issueId) throw new Error("Unconfirmed personal Muse delivery");
        setDelivery(result);
        if (result.status !== "blocked" && result.status !== "disconnected") setPrompt("");
        refreshTaskQueries();
      } else {
        setConfirmRevoke(false);
        await refresh();
        refreshTaskQueries();
      }
    } catch (failure) {
      if (unavailable(failure)) onHide();
      else if (checking) {
        setNeedsStatusCheck(true);
        setError("checkFailed");
      } else if (action === "share") {
        if (failure instanceof ApiError && failure.status === 409) {
          setNeedsStatusCheck(true);
          setError(blockedReason(failure.code) ?? "deliveryChanged");
        } else if (failure instanceof ApiError && [400, 422].includes(failure.status)) {
          setError(blockedReason(failure.code) ?? "sendRefused");
        } else {
          // The request may have committed even though the browser lost its reply.
          setNeedsStatusCheck(true);
          setError("sendUncertain");
        }
      } else {
        setNeedsStatusCheck(true);
        setError("changeUncertain");
      }
    } finally {
      inFlight.current = false;
      setBusy(undefined);
    }
  }

  function markTokenCopied(token: string) {
    setGrant((previous) => previous?.token === token ? { ...previous, copied: true } : previous);
  }

  async function copy(target: CopyTarget, value: string) {
    try {
      await navigator.clipboard.writeText(value);
      if (target === "token") markTokenCopied(value);
      setCopyNote({ target, copied: true });
    } catch {
      setCopyNote({ target, copied: false });
    }
  }

  const warnOnClose = confirmClose && uncopiedToken;

  return (
    <Dialog
      open
      title={t("personalMuse.title")}
      description={t("personalMuse.review", { name: assigneeName })}
      closeLabel={t("common.close")}
      onOpenChange={(opened) => {
        if (opened || inFlight.current) return;
        if (uncopiedToken) setConfirmClose(true);
        else onClose();
      }}
    >
      <DialogBody aria-busy={Boolean(busy) || undefined}>
        {connection && !needsStatusCheck && (
          <p className="small muted" role="status">
            {expires ? t("personalMuse.expires", { when: expires }) : t(connected ? "personalMuse.connected" : "personalMuse.disconnected")}
          </p>
        )}
        {connection && !connectorUrl && <Alert tone="neutral">{t("personalMuse.missingConnector")}</Alert>}
        {connectorUrl && (
          <>
            <p className="small muted">{t("personalMuse.setup")}</p>
            <Field id={`${fields}-url`} label={t("personalMuse.connector")}>
              <Input id={`${fields}-url`} value={connectorUrl} readOnly />
            </Field>
            <div className="row">
              <Button size="sm" onClick={() => void copy("connector", connectorUrl)}>{t("personalMuse.copyConnector")}</Button>
              {copyNote?.target === "connector" && <span className="small muted" role="status">
                {t(copyNote.copied ? "personalMuse.connectorCopied" : "personalMuse.copyFailed")}
              </span>}
            </div>
          </>
        )}
        {grant && (
          <>
            <p className="small muted">{t("personalMuse.tokenHelp")}</p>
            <Field id={`${fields}-token`} label={t("personalMuse.token")}>
              <Input id={`${fields}-token`} value={grant.token} readOnly spellCheck={false} autoComplete="off"
                onCopy={(event) => {
                  const { selectionStart, selectionEnd } = event.currentTarget;
                  if (selectionStart === 0 && selectionEnd === grant.token.length) {
                    markTokenCopied(grant.token);
                    setCopyNote({ target: "token", copied: true });
                  }
                }} />
            </Field>
            <div className="row">
              <Button size="sm" disabled={Boolean(busy) || needsStatusCheck}
                onClick={() => void copy("token", grant.token)}>{t("personalMuse.copyToken")}</Button>
              {copyNote?.target === "token" && <span className="small muted" role="status">
                {t(copyNote.copied ? "personalMuse.copied" : "personalMuse.copyFailed")}
              </span>}
            </div>
            {warnOnClose && <Alert>{t("personalMuse.closeUncopied")}</Alert>}
          </>
        )}
        {connectorUrl && connected && !grant && !needsStatusCheck && (
          <p className="small muted">{t("personalMuse.savedTokenHelp")}</p>
        )}
        {connection && !connected && (
          <Button size="sm" disabled={!connectorUrl || Boolean(busy) || needsStatusCheck} loading={busy === "connect"}
            onClick={() => void run("connect")}>
            {t("personalMuse.connect")}
          </Button>
        )}
        {connected && (
          confirmRevoke ? (
            <>
              <Alert tone="neutral">{t("personalMuse.revokeHelp")}</Alert>
              <div className="row">
                <Button size="sm" variant="danger" disabled={Boolean(busy) || needsStatusCheck} loading={busy === "revoke"}
                  onClick={() => void run("revoke")}>{t("personalMuse.confirmRevoke")}</Button>
                <Button size="sm" disabled={Boolean(busy)} onClick={() => setConfirmRevoke(false)}>{t("common.cancel")}</Button>
              </div>
            </>
          ) : (
            <Button size="sm" variant="ghost" disabled={Boolean(busy) || needsStatusCheck} onClick={() => setConfirmRevoke(true)}>
              {t("personalMuse.revoke")}
            </Button>
          )
        )}
        {deliveryStatus && deliveryStatus !== "blocked" && (
          <p role="status">{t(`personalMuse.status.${deliveryStatus}`)}</p>
        )}
        {(blocked || deliveryStatus === "blocked") && <Alert tone="neutral">
          {t(`personalMuse.${blocked ?? "sendRefused"}`)}
        </Alert>}
        {retry && openIssue && connected && !grantId && !needsStatusCheck && (
          <Alert tone="neutral">{t("personalMuse.retryUnavailable")}</Alert>
        )}
        {delivery?.replyId && (
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId, threadId: sourceThreadId }}
            search={{ m: delivery.replyId }} className="ac-link" onClick={(event) => {
              if (uncopiedToken && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
                event.preventDefault();
                setConfirmClose(true);
              }
            }}>
            {t("personalMuse.openReply")}
          </Link>
        )}
        {(offerShare || prompt) && (
          <>
            {retry && delivery?.wasRead && <Alert>{t("personalMuse.retryWasRead")}</Alert>}
            <Field id={`${fields}-prompt`} label={t("personalMuse.prompt")}>
              <Textarea id={`${fields}-prompt`} value={prompt} maxLength={MAX_PROMPT} rows={4}
                aria-describedby={offerShare ? `${fields}-prompt-help` : undefined} readOnly={!offerShare || needsStatusCheck}
                disabled={Boolean(busy) || confirmRevoke}
                onChange={(event) => setPrompt(event.target.value)} />
            </Field>
            {offerShare && <p className="small muted" id={`${fields}-prompt-help`}>{t("personalMuse.promptHelp")}</p>}
          </>
        )}
        {error && error !== blocked && <Alert>{t(`personalMuse.${error}`)}</Alert>}
      </DialogBody>
      <DialogFooter>
        {warnOnClose ? (
          <>
            <Button size="sm" onClick={() => setConfirmClose(false)}>{t("personalMuse.keepOpen")}</Button>
            <Button size="sm" variant="danger" disabled={Boolean(busy)} onClick={onClose}>{t("personalMuse.closeAnyway")}</Button>
          </>
        ) : (
          <>
            <Button size="sm" icon="refresh" disabled={Boolean(busy)} loading={busy === "check"}
              onClick={() => void run("check")}>{t("personalMuse.recheck")}</Button>
            {offerShare && (
              <Button size="sm" variant="primary" disabled={!canShare} loading={busy === "share"}
                onClick={() => void run("share")}>{t(retry ? "personalMuse.retry" : "personalMuse.share")}</Button>
            )}
          </>
        )}
      </DialogFooter>
    </Dialog>
  );
}
