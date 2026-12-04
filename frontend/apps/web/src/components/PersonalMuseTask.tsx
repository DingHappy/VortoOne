import { ApiError, createRequester } from "@vortoone/client";
import { formatFullDate } from "@vortoone/client/lib/format";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Input, Textarea } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

const request = createRequester();
const MAX_PROMPT = 3000;

interface Connection {
  enabled: boolean;
  connected: boolean;
  expiresAt?: string;
  connectorUrl?: string;
}

interface Grant {
  token: string;
  expiresAt: string;
  connectorUrl?: string;
}

interface Delivery {
  taskId: string;
  status: "waiting" | "pending" | "read" | "replied" | "disconnected";
  issueId: string;
  replyId?: string;
}

type Action = "check" | "connect" | "revoke" | "share";

function unavailable(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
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
  const [connection, setConnection] = useState<Connection>();
  const [open, setOpen] = useState(false);
  const hide = useCallback(() => {
    setOpen(false);
    setConnection(undefined);
  }, []);

  useEffect(() => {
    let current = true;
    void request<Connection>(endpoint).then((status) => {
      if (current) setConnection(status);
    }).catch(() => { /* unavailable or unsupported: the entry stays hidden */ });
    return () => { current = false; };
  }, [endpoint]);

  if (!connection?.enabled) return null;
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>{t("personalMuse.action")}</Button>
      {open && (
        <MuseTaskDialog
          endpoint={endpoint}
          orgId={orgId}
          issueId={issueId}
          sourceThreadId={sourceThreadId}
          assigneeName={assigneeName}
          openIssue={openIssue}
          initialConnection={connection}
          onConnection={setConnection}
          onHide={hide}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function MuseTaskDialog({
  endpoint, orgId, issueId, sourceThreadId, assigneeName, openIssue, initialConnection, onConnection, onHide, onClose,
}: {
  endpoint: string;
  orgId: string;
  issueId: string;
  sourceThreadId: string;
  assigneeName: string;
  openIssue: boolean;
  initialConnection: Connection;
  onConnection: (status: Connection) => void;
  onHide: () => void;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const taskEndpoint = `${endpoint}/tasks/${encodeURIComponent(issueId)}`;
  const fields = useId();
  const inFlight = useRef(true);
  const [busy, setBusy] = useState<Action | undefined>("check");
  const [connection, setConnection] = useState(initialConnection);
  const [needsConnectionCheck, setNeedsConnectionCheck] = useState(false);
  const [delivery, setDelivery] = useState<Delivery | null>();
  const [grant, setGrant] = useState<Grant>();
  const [prompt, setPrompt] = useState("");
  const [confirmRevoke, setConfirmRevoke] = useState(false);
  const [message, setMessage] = useState<"copied" | "copyFailed">();
  const [error, setError] = useState<"checkFailed" | "changeUncertain" | "sendUncertain" | "sendRefused" | "reviewerCannotEdit">();

  function applyConnection(status: Connection) {
    if (!status.enabled) {
      onHide();
      return false;
    }
    setConnection(status);
    setNeedsConnectionCheck(false);
    onConnection(status);
    setGrant((previous) => status.connected && previous?.expiresAt === status.expiresAt ? previous : undefined);
    return true;
  }

  useEffect(() => {
    let current = true;
    void request<{ delivery: Delivery | null }>(taskEndpoint).then((result) => {
      if (current) setDelivery(result.delivery);
    }).catch((failure: unknown) => {
      if (!current) return;
      if (unavailable(failure)) onHide();
      else setError("checkFailed");
    }).finally(() => {
      if (current) {
        inFlight.current = false;
        setBusy(undefined);
      }
    });
    return () => { current = false; };
  }, [onHide, taskEndpoint]);

  function showDelivery(current: Delivery | null) {
    setDelivery(current);
    if (current) setPrompt("");
  }

  async function loadDelivery() {
    const { delivery: current } = await request<{ delivery: Delivery | null }>(taskEndpoint);
    showDelivery(current);
  }

  async function run(action: Action) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(action);
    setError(undefined);
    setMessage(undefined);
    let checking = action === "check";
    try {
      if (action === "connect") {
        const result = await request<Grant>(endpoint, { method: "POST", json: {} });
        applyConnection({ ...connection, connected: true, expiresAt: result.expiresAt,
          connectorUrl: result.connectorUrl ?? connection.connectorUrl });
        setGrant(result);
      } else if (action === "revoke") {
        await request(endpoint, { method: "DELETE" });
        setGrant(undefined);
        setConfirmRevoke(false);
        applyConnection({ enabled: true, connected: false, connectorUrl: connection.connectorUrl });
        checking = true;
        setDelivery(undefined);
        await loadDelivery();
      } else if (action === "share") {
        const result = await request<Delivery>(taskEndpoint, { method: "POST", json: { prompt } });
        if (result?.issueId !== issueId) throw new Error("Unconfirmed personal Muse delivery");
        showDelivery(result);
      } else {
        setConfirmRevoke(false);
        if (applyConnection(await request<Connection>(endpoint))) await loadDelivery();
      }
    } catch (failure) {
      if (unavailable(failure)) onHide();
      else if (checking) setError("checkFailed");
      else if (action === "share") {
        if (failure instanceof ApiError && failure.code === "reviewer_cannot_edit") {
          setError("reviewerCannotEdit");
        } else if (failure instanceof ApiError && ([400, 422].includes(failure.status) ||
          (failure.status === 409 && failure.code !== "already_dispatched"))) {
          setError("sendRefused");
        } else {
          // The request may have committed even though the browser lost its reply.
          setDelivery(undefined);
          setError("sendUncertain");
        }
      } else {
        setGrant(undefined);
        setNeedsConnectionCheck(true);
        setError("changeUncertain");
      }
    } finally {
      inFlight.current = false;
      setBusy(undefined);
    }
  }

  async function copyToken() {
    if (!grant) return;
    try {
      await navigator.clipboard.writeText(grant.token);
      setMessage("copied");
    } catch {
      setMessage("copyFailed");
    }
  }

  const connectorUrl = connection.connectorUrl;
  const connected = connection.connected;
  const expires = connected && connection.expiresAt && Number.isFinite(Date.parse(connection.expiresAt))
    ? formatFullDate(i18n.language, connection.expiresAt)
    : undefined;
  const canShare = openIssue && connected && Boolean(connectorUrl) && delivery === null &&
    prompt.length <= MAX_PROMPT && Boolean(prompt.trim()) && !busy && !confirmRevoke && !needsConnectionCheck;
  const deliveryStatus = delivery?.status === "pending" ? "waiting" : delivery?.status;

  return (
    <Dialog
      open
      title={t("personalMuse.title")}
      description={t("personalMuse.review", { name: assigneeName })}
      closeLabel={t("common.close")}
      onOpenChange={(opened) => {
        if (!opened && !inFlight.current) onClose();
      }}
    >
      <DialogBody aria-busy={Boolean(busy) || undefined}>
        {!needsConnectionCheck && (
          <p className="small muted" role="status">
            {expires ? t("personalMuse.expires", { when: expires }) : t(connected ? "personalMuse.connected" : "personalMuse.disconnected")}
          </p>
        )}
        {!connectorUrl && <Alert tone="neutral">{t("personalMuse.missingConnector")}</Alert>}
        {connectorUrl && (grant || !connected) && (
          <>
            <p className="small muted">{t("personalMuse.setup")}</p>
            <Field id={`${fields}-url`} label={t("personalMuse.connector")}>
              <Input id={`${fields}-url`} value={connectorUrl} readOnly />
            </Field>
          </>
        )}
        {grant && (
          <>
            <p className="small muted">{t("personalMuse.tokenHelp")}</p>
            <Field id={`${fields}-token`} label={t("personalMuse.token")}>
              <Input id={`${fields}-token`} value={grant.token} readOnly spellCheck={false} autoComplete="off" />
            </Field>
            <div className="row">
              <Button size="sm" onClick={() => void copyToken()}>{t("personalMuse.copyToken")}</Button>
              {message && <span className="small muted" role="status">{t(`personalMuse.${message}`)}</span>}
            </div>
          </>
        )}
        {!connected && (
          <Button size="sm" disabled={!connectorUrl || Boolean(busy) || needsConnectionCheck} loading={busy === "connect"}
            onClick={() => void run("connect")}>
            {t("personalMuse.connect")}
          </Button>
        )}
        {connected && (
          confirmRevoke ? (
            <>
              <Alert tone="neutral">{t("personalMuse.revokeHelp")}</Alert>
              <div className="row">
                <Button size="sm" variant="danger" disabled={Boolean(busy) || needsConnectionCheck} loading={busy === "revoke"}
                  onClick={() => void run("revoke")}>{t("personalMuse.confirmRevoke")}</Button>
                <Button size="sm" disabled={Boolean(busy)} onClick={() => setConfirmRevoke(false)}>{t("common.cancel")}</Button>
              </div>
            </>
          ) : (
            <Button size="sm" variant="ghost" disabled={Boolean(busy) || needsConnectionCheck} onClick={() => setConfirmRevoke(true)}>
              {t("personalMuse.revoke")}
            </Button>
          )
        )}
        {deliveryStatus && (
          <p role="status">{t(`personalMuse.status.${deliveryStatus}`)}</p>
        )}
        {delivery?.replyId && (
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId, threadId: sourceThreadId }}
            search={{ m: delivery.replyId }} className="ac-link">
            {t("personalMuse.openReply")}
          </Link>
        )}
        {openIssue && !delivery && connected && (
          <>
            <Field id={`${fields}-prompt`} label={t("personalMuse.prompt")}>
              <Textarea id={`${fields}-prompt`} value={prompt} maxLength={MAX_PROMPT} rows={4}
                aria-describedby={`${fields}-prompt-help`} disabled={Boolean(busy) || confirmRevoke}
                onChange={(event) => setPrompt(event.target.value)} />
            </Field>
            <p className="small muted" id={`${fields}-prompt-help`}>{t("personalMuse.promptHelp")}</p>
          </>
        )}
        {error && <Alert>{t(`personalMuse.${error}`)}</Alert>}
      </DialogBody>
      <DialogFooter>
        <Button size="sm" icon="refresh" disabled={Boolean(busy)} loading={busy === "check"}
          onClick={() => void run("check")}>{t("personalMuse.recheck")}</Button>
        {openIssue && !delivery && connected && (
          <Button size="sm" variant="primary" disabled={!canShare} loading={busy === "share"}
            onClick={() => void run("share")}>{t("personalMuse.share")}</Button>
        )}
      </DialogFooter>
    </Dialog>
  );
}
