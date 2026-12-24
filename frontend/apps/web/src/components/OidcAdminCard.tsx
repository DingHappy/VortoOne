import { createWorkbenchClient, type OidcAdminProvider } from "@vortoone/client";
import { Alert, Button, Card, CardHeader, Checkbox, Chip, Field, Input } from "@vortoone/ui";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

/**
 * Owner-only Enterprise Generic OIDC SSO management card inside Settings -> Invites (ADR-043 Phase 3).
 */
export function OidcAdminCard() {
  const { t } = useTranslation();
  const [providers, setProviders] = useState<OidcAdminProvider[]>([]);
  const [adding, setAdding] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [issuer, setIssuer] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [domainsRaw, setDomainsRaw] = useState("");
  const [discover, setDiscover] = useState(true);
  const [authorizationEndpoint, setAuthorizationEndpoint] = useState("");
  const [tokenEndpoint, setTokenEndpoint] = useState("");
  const [jwksUri, setJwksUri] = useState("");
  const [autoProvision, setAutoProvision] = useState(false);

  const callbackUrl =
    typeof window !== "undefined" ? `${window.location.origin}/api/auth/oidc/callback` : "/api/auth/oidc/callback";

  const load = useCallback(async () => {
    try {
      const client = createWorkbenchClient({ baseOrigin: "" });
      const res = await client.listAdminOidcProviders();
      setProviders(res.providers ?? []);
    } catch {
      // Non-owners or unavailable endpoints keep the list empty.
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleSave = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const client = createWorkbenchClient({ baseOrigin: "" });
      const allowedDomains = domainsRaw
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      await client.saveAdminOidcProvider({
        name: name.trim(),
        issuer: issuer.trim(),
        clientId: clientId.trim(),
        clientSecret: clientSecret.trim() || undefined,
        authorizationEndpoint: discover ? undefined : authorizationEndpoint.trim() || undefined,
        tokenEndpoint: discover ? undefined : tokenEndpoint.trim() || undefined,
        jwksUri: discover ? undefined : jwksUri.trim() || undefined,
        allowedDomains,
        autoProvision,
        discover,
        enabled: true,
      });
      setName("");
      setIssuer("");
      setClientId("");
      setClientSecret("");
      setDomainsRaw("");
      setAuthorizationEndpoint("");
      setTokenEndpoint("");
      setJwksUri("");
      setAdding(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (id: string) => {
    setError(null);
    try {
      const client = createWorkbenchClient({ baseOrigin: "" });
      await client.deleteAdminOidcProvider(id);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <Card style={{ marginTop: "var(--space-6)" }}>
      <CardHeader
        title={t("workbench.oidc.adminTitle")}
        subtitle={t("workbench.oidc.adminDesc")}
        action={
          !adding && (
            <Button size="sm" icon="plus" onClick={() => setAdding(true)}>
              {t("workbench.oidc.addProvider")}
            </Button>
          )
        }
      />

      <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-3)", padding: "0 var(--space-4) var(--space-4)" }}>
        <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
          <div>{t("workbench.oidc.callbackLabel")}</div>
          <code style={{ fontFamily: "var(--font-mono)", color: "var(--ink)" }}>{callbackUrl}</code>
        </div>

        {error && <Alert tone="danger">{error}</Alert>}

        {providers.length === 0 && !adding && (
          <p style={{ margin: 0, fontSize: "var(--text-sm)", color: "var(--muted)" }}>
            {t("workbench.oidc.emptyProviders")}
          </p>
        )}

        {providers.map((p) => (
          <div
            key={p.id}
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: "var(--space-3)",
              padding: "var(--space-3)",
              borderRadius: "var(--radius-md)",
              border: "1px solid var(--line)",
              background: "var(--sunken)",
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
              <strong style={{ fontSize: "var(--text-sm)" }}>{p.name}</strong>
              <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)", fontFamily: "var(--font-mono)" }}>
                {p.issuer} · {p.clientId}
              </span>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {p.hasClientSecret && <Chip tone="done">{t("workbench.oidc.secretSaved")}</Chip>}
                {p.autoProvision && <Chip tone="info">{t("workbench.oidc.autoProvisionBadge")}</Chip>}
                {p.allowedDomains.map((d) => (
                  <Chip key={d} tone="neutral">
                    @{d}
                  </Chip>
                ))}
              </div>
            </div>
            <Button variant="ghost" size="sm" icon="trash" onClick={() => void handleDelete(p.id)}>
              {t("workbench.oidc.deleteProvider")}
            </Button>
          </div>
        ))}

        {adding && (
          <form onSubmit={handleSave} style={{ display: "flex", flexDirection: "column", gap: "var(--space-3)", borderTop: "1px solid var(--line)", paddingTop: "var(--space-3)" }}>
            <Field label={t("workbench.oidc.nameLabel")}>
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t("workbench.oidc.namePlaceholder")}
                required
              />
            </Field>
            <Field label={t("workbench.oidc.issuerLabel")}>
              <Input
                value={issuer}
                onChange={(e) => setIssuer(e.target.value)}
                placeholder={t("workbench.oidc.issuerPlaceholder")}
                required
              />
            </Field>
            <Field label={t("workbench.oidc.clientIdLabel")}>
              <Input value={clientId} onChange={(e) => setClientId(e.target.value)} required />
            </Field>
            <Field label={t("workbench.oidc.clientSecretLabel")}>
              <Input
                type="password"
                value={clientSecret}
                onChange={(e) => setClientSecret(e.target.value)}
                autoComplete="new-password"
              />
            </Field>
            <Field label={t("workbench.oidc.domainsLabel")}>
              <Input
                value={domainsRaw}
                onChange={(e) => setDomainsRaw(e.target.value)}
                placeholder={t("workbench.oidc.domainsPlaceholder")}
              />
            </Field>
            <label htmlFor="oidc-discover" style={{ display: "flex", alignItems: "center", gap: 8, fontSize: "var(--text-xs)" }}>
              <Checkbox id="oidc-discover" checked={discover} onCheckedChange={setDiscover} />
              <span>{t("workbench.oidc.discoverToggle")}</span>
            </label>
            {!discover && (
              <>
                <Field label={t("workbench.oidc.authEndpointLabel")}>
                  <Input
                    value={authorizationEndpoint}
                    onChange={(e) => setAuthorizationEndpoint(e.target.value)}
                    placeholder="https://sso.example.com/authorize"
                    required
                  />
                </Field>
                <Field label={t("workbench.oidc.tokenEndpointLabel")}>
                  <Input
                    value={tokenEndpoint}
                    onChange={(e) => setTokenEndpoint(e.target.value)}
                    placeholder="https://sso.example.com/oauth/token"
                    required
                  />
                </Field>
                <Field label={t("workbench.oidc.jwksUriLabel")}>
                  <Input
                    value={jwksUri}
                    onChange={(e) => setJwksUri(e.target.value)}
                    placeholder="https://sso.example.com/.well-known/jwks.json"
                    required
                  />
                </Field>
              </>
            )}
            <label htmlFor="oidc-autoprov" style={{ display: "flex", alignItems: "center", gap: 8, fontSize: "var(--text-xs)" }}>
              <Checkbox id="oidc-autoprov" checked={autoProvision} onCheckedChange={setAutoProvision} />
              <span>{t("workbench.oidc.autoProvisionToggle")}</span>
            </label>
            <div style={{ display: "flex", gap: "var(--space-2)", justifyContent: "flex-end" }}>
              <Button type="button" variant="ghost" size="sm" onClick={() => setAdding(false)}>
                {t("workbench.diff.cancel")}
              </Button>
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={
                  saving ||
                  !name.trim() ||
                  !issuer.trim() ||
                  !clientId.trim() ||
                  (!discover && (!authorizationEndpoint.trim() || !tokenEndpoint.trim() || !jwksUri.trim()))
                }
              >
                {saving ? t("workbench.oidc.savingProvider") : t("workbench.oidc.saveProvider")}
              </Button>
            </div>
          </form>
        )}
      </div>
    </Card>
  );
}
