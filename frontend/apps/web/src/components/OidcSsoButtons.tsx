import { createWorkbenchClient, type OidcPublicProvider } from "@vortoone/client";
import { Button } from "@vortoone/ui";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

export interface OidcSsoButtonsProps {
  returnTo?: string;
  onDesktop?: (provider: OidcPublicProvider) => Promise<void>;
}

/**
 * Generic OIDC Enterprise SSO buttons rendered on the sign-in screen when one or more
 * OIDC providers are enabled by the workspace owner (ADR-043 Phase 3 / D4).
 */
export function OidcSsoButtons({ returnTo = "/workbench", onDesktop }: OidcSsoButtonsProps) {
  const { t } = useTranslation();
  const [providers, setProviders] = useState<OidcPublicProvider[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    const raw = new URLSearchParams(window.location.search).get("oidc_error");
    return raw && raw.trim() ? raw.trim().slice(0, 200) : null;
  });

  useEffect(() => {
    let cancelled = false;
    const client = createWorkbenchClient({ baseOrigin: "" });
    void client
      .listOidcProviders()
      .then((res) => {
        if (!cancelled) setProviders(res.providers ?? []);
      })
      .catch(() => {
        if (!cancelled) setProviders([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (providers.length === 0 && !error) return null;

  const handleStart = async (provider: OidcPublicProvider) => {
    setBusyId(provider.id);
    setError(null);
    try {
      if (onDesktop) {
        await onDesktop(provider);
        setBusyId(null);
        return;
      }
      const client = createWorkbenchClient({ baseOrigin: "" });
      const started = await client.startOidcLogin(provider.id, returnTo);
      window.location.assign(started.authorizationUrl);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("workbench.oidc.failed"));
      setBusyId(null);
    }
  };

  return (
    <>
      {providers.length > 0 && <div className="auth__or">{t("common.or")}</div>}
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)", width: "100%" }}>
        {providers.map((provider) => (
          <Button
            key={provider.id}
            type="button"
            variant="default"
            size="lg"
            block
            icon="shield"
            loading={busyId === provider.id}
            disabled={busyId !== null}
            onClick={() => void handleStart(provider)}
          >
            {busyId === provider.id
              ? t("workbench.oidc.starting", { name: provider.name })
              : t("workbench.oidc.signInWith", { name: provider.name })}
          </Button>
        ))}
        {error && (
          <p className="auth__error" role="alert">
            {error}
          </p>
        )}
      </div>
    </>
  );
}
