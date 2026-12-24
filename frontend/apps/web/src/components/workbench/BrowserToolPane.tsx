import type { WorkbenchSession } from "@vortoone/client";
import { Alert, Button, Field, Icon, Input, Select, Textarea } from "@vortoone/ui";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { parsePreviewUrl } from "./review-helpers";
import { sessionBusy, useWorkbench } from "./WorkbenchProvider";

export interface BrowserToolPaneProps {
  session: WorkbenchSession;
  agentSessions?: WorkbenchSession[];
  onSwitchToSession?: (sessionId: string) => void;
}

const CAPTURE_HELPER_SNIPPET = `(() => {
  const onClick = (e) => {
    e.preventDefault(); e.stopPropagation();
    document.removeEventListener('click', onClick, true);
    const el = e.target;
    const cs = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const sel = el.id ? '#' + el.id : el.tagName.toLowerCase() + (el.className ? '.' + String(el.className).trim().split(/\\s+/).slice(0,3).join('.') : '');
    const payload = [
      'Selector: ' + sel,
      'Rect: ' + Math.round(rect.width) + 'x' + Math.round(rect.height),
      'Styles: font=' + cs.fontSize + ' color=' + cs.color + ' bg=' + cs.backgroundColor + ' padding=' + cs.padding,
      'HTML: ' + el.outerHTML.slice(0, 600),
    ].join('\\n');
    navigator.clipboard?.writeText(payload);
    console.log(payload);
  };
  document.addEventListener('click', onClick, true);
})();`;

function describeElement(el: Element): string {
  const win = el.ownerDocument?.defaultView;
  const cs = win ? win.getComputedStyle(el) : null;
  const rect = el.getBoundingClientRect();
  const idPart = el.id ? `#${el.id}` : "";
  const classPart =
    typeof el.className === "string" && el.className.trim()
      ? `.${el.className.trim().split(/\s+/).slice(0, 3).join(".")}`
      : "";
  const sel = `${el.tagName.toLowerCase()}${idPart}${classPart}`;
  const styles = cs
    ? `font=${cs.fontSize} color=${cs.color} bg=${cs.backgroundColor} padding=${cs.padding}`
    : "";
  return [
    `Selector: ${sel}`,
    `Rect: ${Math.round(rect.width)}x${Math.round(rect.height)}`,
    styles ? `Styles: ${styles}` : "",
    `HTML: ${el.outerHTML.slice(0, 800)}`,
  ]
    .filter(Boolean)
    .join("\n");
}

export function BrowserToolPane({
  session,
  agentSessions = [],
  onSwitchToSession,
}: BrowserToolPaneProps) {
  const { t } = useTranslation();
  const { launchPrompt } = useWorkbench();
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const [urlInput, setUrlInput] = useState("http://127.0.0.1:5173");
  const [activeUrl, setActiveUrl] = useState("http://127.0.0.1:5173");
  const [reloadKey, setReloadKey] = useState(0);
  const [error, setError] = useState<string | null>(null);

  // Design Mode (element capture -> Agent)
  const [designMode, setDesignMode] = useState(false);
  const [capturedContext, setCapturedContext] = useState("");
  const [fixNote, setFixNote] = useState("");
  const [targetSessionId, setTargetSessionId] = useState<string>("");
  const [sendingDesign, setSendingDesign] = useState(false);
  const [designNotice, setDesignNotice] = useState<string | null>(null);
  const [copiedHelper, setCopiedHelper] = useState(false);

  const parsed = parsePreviewUrl(activeUrl);
  const agentOptions = useMemo(
    () =>
      agentSessions.map((s) => ({
        value: s.id,
        label: s.title,
        description: s.tool_id,
      })),
    [agentSessions],
  );
  const effectiveTargetId =
    targetSessionId && agentSessions.some((s) => s.id === targetSessionId)
      ? targetSessionId
      : (agentSessions[0]?.id ?? "");

  const target = agentSessions.find((s) => s.id === effectiveTargetId);

  // Same-origin iframe click capture when Design Mode is active.
  useEffect(() => {
    if (!designMode) return;
    const iframe = iframeRef.current;
    if (!iframe) return;
    let doc: Document | null = null;
    const onClick = (ev: MouseEvent) => {
      // The event target comes from the child window, with its own Element constructor.
      const el = ev.target as Element | null;
      if (el?.nodeType !== 1 || el.ownerDocument !== doc) return;
      ev.preventDefault();
      ev.stopPropagation();
      setCapturedContext(describeElement(el));
    };
    const attach = () => {
      doc?.removeEventListener("click", onClick, true);
      doc = null;
      try {
        doc = iframe.contentDocument;
        doc?.addEventListener("click", onClick, true);
      } catch {
        // Cross-origin preview. The user can paste a selector or use the capture helper.
      }
    };
    iframe.addEventListener("load", attach);
    attach();
    return () => {
      iframe.removeEventListener("load", attach);
      doc?.removeEventListener("click", onClick, true);
    };
  }, [designMode, reloadKey, activeUrl]);

  const handleNavigate = (e: FormEvent) => {
    e.preventDefault();
    const next = parsePreviewUrl(urlInput);
    if (!next.valid) {
      setError(t("workbench.browser.invalidUrl"));
      return;
    }
    setError(null);
    setCapturedContext("");
    setActiveUrl(next.normalized);
    setUrlInput(next.normalized);
    setReloadKey((k) => k + 1);
  };

  const handleCopyHelper = async () => {
    try {
      await navigator.clipboard.writeText(CAPTURE_HELPER_SNIPPET);
      setCopiedHelper(true);
      setTimeout(() => setCopiedHelper(false), 1800);
    } catch {
      // Clipboard unavailable.
    }
  };

  const handleSendDesignToAgent = async (e: FormEvent) => {
    e.preventDefault();
    if (!target || sessionBusy(target) || sendingDesign || (!capturedContext.trim() && !fixNote.trim())) return;
    setSendingDesign(true);
    setError(null);
    setDesignNotice(null);
    try {
      const parts = [
        "[Browser Design Context]",
        `URL: ${activeUrl}`,
        capturedContext.trim() ? capturedContext.trim() : "",
        fixNote.trim() ? `\nRequested change:\n${fixNote.trim()}` : "",
        "[End Browser Design Context]",
      ].filter(Boolean);
      await launchPrompt(target, parts.join("\n"), [], true);
      setDesignNotice(t("workbench.designMode.sentNotice", { title: target?.title ?? effectiveTargetId }));
      setFixNote("");
      onSwitchToSession?.(effectiveTargetId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSendingDesign(false);
    }
  };

  return (
    <div className="wb-browser">
      <form className="wb-browser__bar" onSubmit={handleNavigate}>
        <Icon name="globe" size={16} />
        <div className="wb-browser__url">
          <Input
            value={urlInput}
            onChange={(e) => setUrlInput(e.target.value)}
            placeholder={t("workbench.browser.urlPlaceholder")}
            aria-label={t("workbench.browser.urlPlaceholder")}
          />
        </div>
        <Button type="submit" size="sm">
          {t("workbench.browser.go")}
        </Button>
        <Button
          type="button"
          variant={designMode ? "primary" : "ghost"}
          size="sm"
          icon="pointer"
          onClick={() => setDesignMode((v) => !v)}
        >
          {t("workbench.designMode.toggle")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          iconOnly
          icon="refresh"
          aria-label={t("workbench.browser.reload")}
          title={t("workbench.browser.reload")}
          onClick={() => setReloadKey((k) => k + 1)}
        />
        {parsed.valid && (
          <Button variant="ghost" size="sm" icon="external" asChild>
            <a href={parsed.normalized} target="_blank" rel="noopener noreferrer">
              {t("workbench.browser.openExternal")}
            </a>
          </Button>
        )}
      </form>

      {designMode && (
        <form className="wb-design-panel" onSubmit={handleSendDesignToAgent}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
            <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
              {t("workbench.designMode.activeHint")}
            </span>
            <Button type="button" variant="ghost" size="sm" icon="copy" onClick={() => void handleCopyHelper()}>
              {copiedHelper ? t("workbench.designMode.helperCopied") : t("workbench.designMode.copyHelper")}
            </Button>
          </div>

          <Field label={t("workbench.designMode.selectorLabel")}>
            <Textarea
              rows={2}
              value={capturedContext}
              onChange={(e) => setCapturedContext(e.target.value)}
              placeholder={t("workbench.designMode.selectorPlaceholder")}
            />
          </Field>

          <Field label={t("workbench.designMode.noteLabel")}>
            <Input
              value={fixNote}
              onChange={(e) => setFixNote(e.target.value)}
              placeholder={t("workbench.designMode.notePlaceholder")}
            />
          </Field>

          {agentSessions.length === 0 ? (
            <Alert tone="neutral">{t("workbench.designMode.noAgentSession")}</Alert>
          ) : (
            <div style={{ display: "flex", alignItems: "flex-end", gap: 8, flexWrap: "wrap" }}>
              <div style={{ minWidth: 180, flex: 1 }}>
                <Field label={t("workbench.designMode.targetSessionLabel")}>
                  <Select
                    value={effectiveTargetId}
                    onValueChange={setTargetSessionId}
                    options={agentOptions}
                    size="sm"
                    aria-label={t("workbench.designMode.targetSessionLabel")}
                  />
                </Field>
              </div>
              <Button
                type="submit"
                size="sm"
                variant="primary"
                icon="send"
                disabled={!target || sessionBusy(target) || sendingDesign || (!capturedContext.trim() && !fixNote.trim())}
              >
                {t("workbench.designMode.sendAction")}
              </Button>
            </div>
          )}
          {designNotice && <Alert tone="neutral">{designNotice}</Alert>}
        </form>
      )}

      {error && (
        <div style={{ padding: "var(--space-2) var(--space-3)" }}>
          <Alert tone="danger">{error}</Alert>
        </div>
      )}

      {parsed.valid && parsed.isLoopback ? (
        <iframe
          ref={iframeRef}
          key={reloadKey}
          src={parsed.normalized}
          title={session.title}
          className="wb-browser__frame"
          sandbox="allow-scripts allow-forms allow-same-origin"
        />
      ) : (
        <div className="wb-empty">
          <Icon name="globe" size={20} />
          <h2 className="wb-empty__title">{t("workbench.browser.loopbackOnlyTitle")}</h2>
          <p className="wb-empty__hint">{t("workbench.browser.loopbackOnlyHint")}</p>
          {parsed.valid && (
            <Button icon="external" asChild>
              <a href={parsed.normalized} target="_blank" rel="noopener noreferrer">
                {t("workbench.browser.openInBrowser", { url: parsed.normalized })}
              </a>
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
