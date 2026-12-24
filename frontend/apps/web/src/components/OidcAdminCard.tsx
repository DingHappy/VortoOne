import {
  createWorkbenchClient,
  type OidcAdminProvider,
  type OidcBoundIdentity,
  type OidcProviderPreset,
} from "@vortoone/client";
import { Alert, Button, Card, CardHeader, Checkbox, Chip, Field, Input } from "@vortoone/ui";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

/**
 * Owner-only Enterprise Generic OIDC SSO management card inside Settings -> Invites (ADR-043 Phase 3).
 * Supports enterprise presets (Feishu/Lark/DingTalk/WeCom/Okta/Entra/Google/Authing),
 * one-click Redirect URI copy, editing, enable/disable toggle, and manual endpoint configuration.
 */
export function OidcAdminCard() {
  const { t, i18n } = useTranslation();
  const isZh = i18n.language.toLowerCase().startsWith("zh");

  const [providers, setProviders] = useState<OidcAdminProvider[]>([]);
  const [presets, setPresets] = useState<OidcProviderPreset[]>([]);
  const [identities, setIdentities] = useState<OidcBoundIdentity[]>([]);
  const [unbindingId, setUnbindingId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingHasSecret, setEditingHasSecret] = useState(false);
  const [activePreset, setActivePreset] = useState<OidcProviderPreset | null>(null);
  const [saving, setSaving] = useState(false);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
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
  const [userinfoEndpoint, setUserinfoEndpoint] = useState("");
  const [scopes, setScopes] = useState("openid profile email");
  const [autoProvision, setAutoProvision] = useState(false);
  const [enabled, setEnabled] = useState(true);

  const callbackUrl =
    typeof window !== "undefined" ? `${window.location.origin}/api/auth/oidc/callback` : "/api/auth/oidc/callback";

  const load = useCallback(async () => {
    try {
      const client = createWorkbenchClient({ enterpriseOrigin: "" });
      const [provRes, idRes] = await Promise.all([
        client.listAdminOidcProviders(),
        client.listAdminOidcIdentities().catch(() => ({ identities: [] })),
      ]);
      setProviders(provRes.providers ?? []);
      if (Array.isArray(provRes.presets)) setPresets(provRes.presets);
      setIdentities(idRes.identities ?? []);
    } catch {
      // Non-owners or unavailable endpoints keep the list empty.
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const resetForm = () => {
    setEditingId(null);
    setEditingHasSecret(false);
    setActivePreset(null);
    setName("");
    setIssuer("");
    setClientId("");
    setClientSecret("");
    setDomainsRaw("");
    setDiscover(true);
    setAuthorizationEndpoint("");
    setTokenEndpoint("");
    setJwksUri("");
    setUserinfoEndpoint("");
    setScopes("openid profile email");
    setAutoProvision(false);
    setEnabled(true);
    setError(null);
  };

  const openAdd = () => {
    resetForm();
    setFormOpen(true);
  };

  const openEdit = (p: OidcAdminProvider) => {
    setEditingId(p.id);
    setEditingHasSecret(p.hasClientSecret);
    setActivePreset(null);
    setName(p.name);
    setIssuer(p.issuer);
    setClientId(p.clientId);
    setClientSecret("");
    setDomainsRaw(p.allowedDomains.join(", "));
    setDiscover(false);
    setAuthorizationEndpoint(p.authorizationEndpoint);
    setTokenEndpoint(p.tokenEndpoint);
    setJwksUri(p.jwksUri);
    setUserinfoEndpoint(p.userinfoEndpoint || "");
    setScopes(p.scopes || "openid profile email");
    setAutoProvision(p.autoProvision);
    setEnabled(p.enabled);
    setError(null);
    setFormOpen(true);
  };

  const applyPreset = (preset: OidcProviderPreset) => {
    setActivePreset(preset);
    setName(preset.defaultName);
    setIssuer(preset.suggestedIssuer);
    setDiscover(preset.discover);
    setUserinfoEndpoint(preset.userinfoEndpoint);
    setScopes(preset.scopes || "openid profile email");
    if (preset.discover) {
      setAuthorizationEndpoint("");
      setTokenEndpoint("");
      setJwksUri("");
    }
  };

  const handleCopyCallback = async () => {
    try {
      await navigator.clipboard.writeText(callbackUrl);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard failures in restricted contexts.
    }
  };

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
        id: editingId ?? undefined,
        name: name.trim(),
        issuer: issuer.trim(),
        clientId: clientId.trim(),
        clientSecret: clientSecret.trim() ? clientSecret.trim() : undefined,
        authorizationEndpoint: discover ? undefined : authorizationEndpoint.trim() || undefined,
        tokenEndpoint: discover ? undefined : tokenEndpoint.trim() || undefined,
        jwksUri: discover ? undefined : jwksUri.trim() || undefined,
        userinfoEndpoint: userinfoEndpoint.trim(),
        scopes: scopes.trim() || "openid profile email",
        allowedDomains,
        autoProvision,
        discover,
        enabled,
      });
      resetForm();
      setFormOpen(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (p: OidcAdminProvider) => {
    setTogglingId(p.id);
    setError(null);
    try {
      const client = createWorkbenchClient({ baseOrigin: "" });
      await client.saveAdminOidcProvider({
        id: p.id,
        name: p.name,
        issuer: p.issuer,
        clientId: p.clientId,
        authorizationEndpoint: p.authorizationEndpoint,
        tokenEndpoint: p.tokenEndpoint,
        jwksUri: p.jwksUri,
        userinfoEndpoint: p.userinfoEndpoint,
        scopes: p.scopes,
        allowedDomains: p.allowedDomains,
        autoProvision: p.autoProvision,
        discover: false,
        enabled: !p.enabled,
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setTogglingId(null);
    }
  };

  const handleDelete = async (id: string) => {
    setError(null);
    try {
      const client = createWorkbenchClient({ enterpriseOrigin: "" });
      await client.deleteAdminOidcProvider(id);
      if (editingId === id) {
        resetForm();
        setFormOpen(false);
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleUnbindIdentity = async (identity: OidcBoundIdentity) => {
    setUnbindingId(identity.memberId);
    setError(null);
    setNotice(null);
    try {
      const client = createWorkbenchClient({ enterpriseOrigin: "" });
      const res = await client.unbindAdminOidcIdentity(identity.memberId);
      setNotice(
        t("workbench.oidc.unbindSuccess", {
          email: res.email || identity.email,
          count: res.revokedSessions,
        }),
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setUnbindingId(null);
    }
  };

  return (
    <Card style={{ marginTop: "var(--space-6)" }}>
      <CardHeader
        title={t("workbench.oidc.adminTitle")}
        subtitle={t("workbench.oidc.adminDesc")}
        action={
          !formOpen && (
            <Button size="sm" icon="plus" onClick={openAdd}>
              {t("workbench.oidc.addProvider")}
            </Button>
          )
        }
      />

      <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-3)", padding: "0 var(--space-4) var(--space-4)" }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "var(--space-2)",
            flexWrap: "wrap",
            fontSize: "var(--text-xs)",
            color: "var(--muted)",
          }}
        >
          <div style={{ minWidth: 0 }}>
            <div>{t("workbench.oidc.callbackLabel")}</div>
            <code style={{ fontFamily: "var(--font-mono)", color: "var(--ink)", wordBreak: "break-all" }}>
              {callbackUrl}
            </code>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            icon={copied ? "check" : "copy"}
            onClick={() => void handleCopyCallback()}
          >
            {copied ? t("workbench.oidc.copiedCallback") : t("workbench.oidc.copyCallback")}
          </Button>
        </div>

        {error && <Alert tone="danger">{error}</Alert>}
        {notice && <Alert tone="neutral">{notice}</Alert>}

        {providers.length === 0 && !formOpen && (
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
              flexWrap: "wrap",
              padding: "var(--space-3)",
              borderRadius: "var(--radius-md)",
              border: "1px solid var(--line)",
              background: "var(--sunken)",
              opacity: p.enabled ? 1 : 0.72,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
              <strong style={{ fontSize: "var(--text-sm)" }}>{p.name}</strong>
              <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)", fontFamily: "var(--font-mono)" }}>
                {p.issuer} · {p.clientId}
              </span>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {!p.enabled && <Chip tone="waiting">{t("workbench.oidc.disabledBadge")}</Chip>}
                {p.hasClientSecret && <Chip tone="done">{t("workbench.oidc.secretSaved")}</Chip>}
                {p.autoProvision && <Chip tone="info">{t("workbench.oidc.autoProvisionBadge")}</Chip>}
                {p.allowedDomains.map((d) => (
                  <Chip key={d} tone="neutral">
                    @{d}
                  </Chip>
                ))}
              </div>
            </div>
            <div style={{ display: "flex", gap: "var(--space-1)", flexWrap: "wrap" }}>
              <Button variant="ghost" size="sm" icon="edit" onClick={() => openEdit(p)}>
                {t("workbench.oidc.editProvider")}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                disabled={togglingId === p.id}
                onClick={() => void handleToggleEnabled(p)}
              >
                {p.enabled ? t("workbench.oidc.disableProvider") : t("workbench.oidc.enableProvider")}
              </Button>
              <Button variant="ghost" size="sm" icon="trash" onClick={() => void handleDelete(p.id)}>
                {t("workbench.oidc.deleteProvider")}
              </Button>
            </div>
          </div>
        ))}

        {formOpen && (
          <form onSubmit={handleSave} style={{ display: "flex", flexDirection: "column", gap: "var(--space-3)", borderTop: "1px solid var(--line)", paddingTop: "var(--space-3)" }}>
            {!editingId && presets.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
                <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.oidc.presetsLabel")}
                </span>
                <div style={{ display: "flex", gap: "var(--space-1)", flexWrap: "wrap" }}>
                  {presets.map((preset) => (
                    <Button
                      key={preset.id}
                      type="button"
                      variant={activePreset?.id === preset.id ? "primary" : "default"}
                      size="sm"
                      onClick={() => applyPreset(preset)}
                    >
                      {isZh ? preset.labelZh : preset.labelEn}
                    </Button>
                  ))}
                </div>
                {activePreset && (
                  <Alert tone="neutral">{isZh ? activePreset.hintZh : activePreset.hintEn}</Alert>
                )}
              </div>
            )}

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
                placeholder={activePreset?.issuerPlaceholder || t("workbench.oidc.issuerPlaceholder")}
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
                placeholder={editingId && editingHasSecret ? t("workbench.oidc.secretKeepHint") : undefined}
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
            <Field label={t("workbench.oidc.userinfoEndpointLabel")}>
              <Input
                value={userinfoEndpoint}
                onChange={(e) => setUserinfoEndpoint(e.target.value)}
                placeholder="https://sso.example.com/userinfo"
              />
            </Field>
            <label htmlFor="oidc-enabled" style={{ display: "flex", alignItems: "center", gap: 8, fontSize: "var(--text-xs)" }}>
              <Checkbox id="oidc-enabled" checked={enabled} onCheckedChange={setEnabled} />
              <span>{t("workbench.oidc.enabledToggle")}</span>
            </label>
            <label htmlFor="oidc-autoprov" style={{ display: "flex", alignItems: "center", gap: 8, fontSize: "var(--text-xs)" }}>
              <Checkbox id="oidc-autoprov" checked={autoProvision} onCheckedChange={setAutoProvision} />
              <span>{t("workbench.oidc.autoProvisionToggle")}</span>
            </label>
            <div style={{ display: "flex", gap: "var(--space-2)", justifyContent: "flex-end" }}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => {
                  resetForm();
                  setFormOpen(false);
                }}
              >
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

        {/* Bound Enterprise SSO Member Identities & One-Click Force Unbind */}
        <div
          style={{
            borderTop: "1px solid var(--line)",
            paddingTop: "var(--space-3)",
            display: "flex",
            flexDirection: "column",
            gap: "var(--space-2)",
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <strong style={{ fontSize: "var(--text-sm)" }}>{t("workbench.oidc.identitiesTitle")}</strong>
            <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
              {t("workbench.oidc.identitiesDesc")}
            </span>
          </div>

          {identities.length === 0 ? (
            <p style={{ margin: 0, fontSize: "var(--text-xs)", color: "var(--muted)" }}>
              {t("workbench.oidc.identitiesEmpty")}
            </p>
          ) : (
            identities.map((id) => (
              <div
                key={id.accountId}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: "var(--space-3)",
                  flexWrap: "wrap",
                  padding: "var(--space-2) var(--space-3)",
                  borderRadius: "var(--radius-md)",
                  border: "1px solid var(--line)",
                  background: "var(--sunken)",
                  opacity: id.status === "active" ? 1 : 0.68,
                }}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: "var(--text-xs)" }}>{id.name || id.email}</strong>
                    <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>{id.email}</span>
                  </div>
                  <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)", fontFamily: "var(--font-mono)" }}>
                    {id.issuer}
                  </span>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    <Chip tone={id.authMode === "external_only" ? "info" : "neutral"}>
                      {id.authMode === "external_only"
                        ? t("workbench.oidc.ssoOnlyBadge")
                        : t("workbench.oidc.hybridBadge")}
                    </Chip>
                    {id.status === "revoked" ? (
                      <Chip tone="waiting">{t("workbench.oidc.revokedBadge")}</Chip>
                    ) : (
                      <Chip tone="done">
                        {t("workbench.oidc.activeSessionsCount", { count: id.activeExternalSessions })}
                      </Chip>
                    )}
                  </div>
                </div>
                {id.status === "active" && id.memberId && (
                  <Button
                    variant="danger"
                    size="sm"
                    disabled={unbindingId === id.memberId}
                    onClick={() => void handleUnbindIdentity(id)}
                  >
                    {unbindingId === id.memberId
                      ? t("workbench.oidc.unbindingAction")
                      : t("workbench.oidc.unbindAction")}
                  </Button>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </Card>
  );
}
