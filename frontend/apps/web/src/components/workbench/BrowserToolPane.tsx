import type { WorkbenchSession } from "@vortoone/client";
import { Alert, Button, Icon, Input } from "@vortoone/ui";
import { type FormEvent, useState } from "react";
import { useTranslation } from "react-i18next";
import { parsePreviewUrl } from "./review-helpers";

export interface BrowserToolPaneProps {
  session: WorkbenchSession;
}

export function BrowserToolPane({ session }: BrowserToolPaneProps) {
  const { t } = useTranslation();
  const [urlInput, setUrlInput] = useState("http://127.0.0.1:5173");
  const [activeUrl, setActiveUrl] = useState("http://127.0.0.1:5173");
  const [reloadKey, setReloadKey] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const parsed = parsePreviewUrl(activeUrl);

  const handleNavigate = (e: FormEvent) => {
    e.preventDefault();
    const next = parsePreviewUrl(urlInput);
    if (!next.valid) {
      setError(t("workbench.browser.invalidUrl"));
      return;
    }
    setError(null);
    setActiveUrl(next.normalized);
    setUrlInput(next.normalized);
    setReloadKey((k) => k + 1);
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

      {error && (
        <div style={{ padding: "var(--space-2) var(--space-3)" }}>
          <Alert tone="danger">{error}</Alert>
        </div>
      )}

      {parsed.valid && parsed.isLoopback ? (
        <iframe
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
