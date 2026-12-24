import { useNavigate } from "@tanstack/react-router";
import { type Agent, type Me, useAgents, useAiStatus, useAuthConfig, useMe, useSendDm } from "@vortoone/client";
import { mayAsk } from "@vortoone/client/lib/audience";
import { isCoordinationAssistant } from "@vortoone/client/lib/channel-access";
import { errorText } from "@vortoone/client/lib/errors";
import { gatewayMessageLength, tooLongText } from "@vortoone/client/lib/message-length";
import { aiStateOf } from "@vortoone/client/lib/no-ai";
import { can } from "@vortoone/client/lib/permissions";
import { isSidebarAssistant } from "@vortoone/client/lib/sidebar-view";
import { Button, Textarea } from "@vortoone/ui";
import type { TFunction } from "i18next";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

// Includes the translated first line. Longer DMs bypass the server's layout protocol.
const LAYOUT_LIMIT = 8000;

// The original agent receives a natural request. The server supplies its own
// installation's supported plugins out of band, never as a user-authored schema.
export function buildLayoutRequest(preference: string, t: TFunction) {
  return [t("workbench.requestLayout.ask"), preference.trim()].join("\n");
}

export function RequestLayout({ orgId }: { orgId: string }) {
  const me = useMe().data;
  // A different workspace or account must pick its own recipient and start with an empty form.
  return <LayoutRequestForm key={JSON.stringify([orgId, me?.user?.id])} orgId={orgId} me={me} />;
}

function LayoutRequestForm({ orgId, me }: { orgId: string; me: Me | null | undefined }) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const org = me?.organizations.find((item) => item.id === orgId);
  const allowed = !!org && !org.deletion && can(org, "talk_to_agents");
  const directory = useAgents(orgId, allowed);
  const deferred = allowed && me?.desktopModelDeferred === true && org.role === "owner";
  const ai = useAiStatus(orgId, deferred);
  const auth = useAuthConfig();
  const send = useSendDm(orgId);
  const [text, setText] = useState("");
  const [picked, setPicked] = useState("");
  const [copy, setCopy] = useState<"ok" | "failed" | null>(null);
  const posting = useRef(false);
  const [checking, setChecking] = useState(false);
  const busy = checking || send.isPending || send.isSuccess;
  useEffect(() => () => { posting.current = false; }, []);
  const loading = allowed && (directory.isPending || (deferred && ai.isPending));
  const failed = allowed && (directory.isError || (deferred && ai.isError));
  function isNativeRecipient(a: Agent) {
    if (!org || a.former || !mayAsk(org, a)) return false;
    // External harnesses, including a main assistant switched to one, run ordinary agent turns.
    if (a.harnessId || a.personalCodex || a.localSubscription || (a.brain && a.brain.kind !== "model")) return false;
    if (isCoordinationAssistant(a) && !isSidebarAssistant(a, org.role, me?.user?.id)) return false;
    return true;
  }
  function canDesign(a: Agent) {
    if (!isNativeRecipient(a) || a.hasCredential === false) return false;
    const state = aiStateOf(ai.data, a.id);
    return state !== "no_ai" && (!deferred || state !== undefined);
  }
  const options = allowed && !failed && !loading ? (directory.data ?? []).filter(canDesign) : [];
  const noModel = allowed && directory.data?.some(isNativeRecipient) && !options.length;
  const recipient = options.find((a) => a.id === picked);
  const body = text.trim() ? buildLayoutRequest(text, t) : "";
  const maxFor = (agent?: Agent) => Math.min(LAYOUT_LIMIT, agent?.messageMaxLength ?? auth.data?.messageMaxLength ?? LAYOUT_LIMIT);
  const length = gatewayMessageLength(body);
  const max = maxFor(recipient);
  const ready = recipient && body && length <= max && !busy;

  function open(agentId: string, messageId: string) {
    void navigate({ to: "/org/$orgId/dm/agent/$agentId", params: { orgId, agentId }, search: { m: messageId } });
  }

  async function submit() {
    if (!ready || !recipient || posting.current) return;
    posting.current = true;
    // The directory can be cached for 30s. Check for engine changes before opening the DM.
    setChecking(true);
    const latest = await directory.refetch();
    setChecking(false);
    const current = latest.data?.find((a) => a.id === recipient.id);
    if (!posting.current || !latest.isSuccess || !current || !canDesign(current) || length > maxFor(current)) {
      posting.current = false;
      return;
    }
    send.mutate(
      { agentId: recipient.id, body },
      {
        onSuccess: (message) => open(recipient.id, message.id),
        onError: () => {
          posting.current = false;
        },
      },
    );
  }

  async function copyRequest() {
    try {
      await navigator.clipboard.writeText(body);
      setCopy("ok");
    } catch {
      setCopy("failed");
    }
  }

  return (
    <section aria-label={t("workbench.requestLayout.title")} style={{ display: "grid", gap: 10, minWidth: 0 }}>
      <label>
        {t("workbench.requestLayout.label")}
        <Textarea
          rows={3}
          value={text}
          disabled={busy}
          placeholder={t("workbench.requestLayout.placeholder")}
          onChange={(event) => {
            setText(event.target.value);
            setCopy(null);
            if (send.isError) send.reset();
          }}
          style={{ minHeight: 82, maxHeight: 174 }}
        />
      </label>
      <small>{t("workbench.requestLayout.privacy")}</small>
      {body && (
        <details>
          <summary style={{ fontSize: "var(--text-sm)", cursor: "pointer" }}>
            {t("workbench.requestLayout.preview")}
          </summary>
          <pre
            style={{
              margin: "8px 0 0",
              padding: 10,
              maxHeight: 172,
              overflow: "auto",
              whiteSpace: "pre-wrap",
              overflowWrap: "anywhere",
              background: "var(--plate-soft)",
              borderRadius: "var(--radius-md)",
              font: "var(--text-xs)/1.55 var(--font-mono)",
            }}
          >
            {body}
          </pre>
        </details>
      )}
      {loading ? (
        <small role="status">{t("workbench.requestLayout.loading")}</small>
      ) : failed ? (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          icon="refresh"
          onClick={() => {
            if (directory.isError) void directory.refetch();
            if (deferred && ai.isError) void ai.refetch();
          }}
        >
          {t("workbench.session.reload")}
        </Button>
      ) : noModel ? (
        <small role="status">
          {org?.role === "owner" ? (
            <>
              {t("workbench.requestLayout.noModel")}{" "}
              <button
                type="button"
                className="ac-link"
                onClick={() => void navigate({
                  to: "/org/$orgId/settings/$section",
                  params: { orgId, section: "usage" },
                  search: { executors: 1 },
                })}
              >
                {t("workbench.requestLayout.connectModel")}
              </button>
            </>
          ) : t("workbench.requestLayout.askOwner")}
        </small>
      ) : !options.length ? (
        <small role="status">{t("workbench.requestLayout.noAgent")}</small>
      ) : (
        <select
          className="ac-input"
          aria-label={t("workbench.requestLayout.agent")}
          value={recipient?.id ?? ""}
          disabled={busy}
          onChange={(event) => {
            setPicked(event.target.value);
            if (send.isError) send.reset();
          }}
        >
          <option value="">{t("workbench.requestLayout.agent")}</option>
          {options.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
              {a.handle ? " · @" + a.handle : ""}
            </option>
          ))}
        </select>
      )}
      {length > max && <small role="alert">{tooLongText(t, i18n.language, length, max)}</small>}
      {send.isError && <small role="alert">{errorText(t, send.error)}</small>}
      {copy === "failed" && <small role="alert">{t("workbench.requestLayout.copyFailed")}</small>}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "flex-end", gap: 8 }}>
        <Button
          type="button"
          variant="ghost"
          icon={copy === "ok" ? "check" : "copy"}
          disabled={!body || length > LAYOUT_LIMIT}
          onClick={copyRequest}
        >
          {t(copy === "ok" ? "workbench.requestLayout.copied" : "workbench.requestLayout.copy")}
        </Button>
        {send.isSuccess ? (
          <>
            <small role="status">{t("workbench.requestLayout.sent")}</small>
            <Button type="button" onClick={() => open(picked, send.data.id)}>
              {t("workbench.requestLayout.open")}
            </Button>
          </>
        ) : (
          <Button type="button" variant="primary" icon="send" disabled={!ready} onClick={submit}>
            {t(busy ? "workbench.requestLayout.sending" : "workbench.requestLayout.send")}
          </Button>
        )}
      </div>
    </section>
  );
}
