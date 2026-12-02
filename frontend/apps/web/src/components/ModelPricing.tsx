import type { ModelPricing as Pricing, PriceEdit as Edit, PriceReference as Reference,
  PricingModel as Model, PricingRates as Rates } from "@vortoone/client";
import { keys, useApi } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { can } from "@vortoone/client/lib/permissions";
import { Alert, Button, Card, CardHeader, Field, Input, Locked, Select, SettingNote } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { ErrorState, LoadingList } from "@/components/Loading";
import { useOrg } from "@/components/org-context";

const priceFields = ["input", "output", "cacheRead", "cacheWrite"] as const;

export function ModelPricing() {
  const { org } = useOrg();
  return org.role === "owner" && can(org, "manage_credentials") ? <PricingCard orgId={org.id} /> : null;
}

function PricingCard({ orgId }: { orgId: string }) {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const api = useApi();
  const queryKey = [...keys.org(orgId), "model-pricing"];
  const data = useQuery({ queryKey, queryFn: () => api.agents.modelPricing(orgId), retry: false });
  const [selected, setSelected] = useState("");
  const model = data.data?.models.find((item) => item.id === selected) ?? data.data?.models[0];
  const sync = useMutation({
    mutationFn: () => api.agents.syncPriceCatalogue(orgId),
    meta: { silent: true },
    onSuccess: (catalog) => {
      queryClient.setQueryData<Pricing>(queryKey, (previous) => previous ? { ...previous, catalog } : previous);
      void queryClient.invalidateQueries({ queryKey: [...queryKey, "catalog"] });
    },
  });
  const save = useMutation({
    mutationFn: (edit: Edit) => api.agents.saveModelPricing(orgId, edit),
    meta: { silent: true },
    onSuccess: async (pricing) => {
      queryClient.setQueryData(queryKey, pricing);
      await queryClient.invalidateQueries({ queryKey: keys.org(orgId), refetchType: "active" });
    },
  });
  const catalog = data.data?.catalog;
  if (data.isSuccess && data.data === null) return null;
  return (
    <Card aria-labelledby="sec-model-pricing">
      <CardHeader
        id="sec-model-pricing"
        icon="wallet"
        title={t("modelPricing.title")}
        subtitle={t("modelPricing.description")}
        action={<Button size="sm" icon="refresh" loading={sync.isPending}
          disabled={sync.isPending || save.isPending || !data.data} onClick={() => sync.mutate()}>
          {t("modelPricing.sync")}
        </Button>}
      />
      {data.isLoading && <LoadingList count={1} trailing />}
      {data.isError && <ErrorState error={data.error} onRetry={() => void data.refetch()} />}
      {sync.isError && <Alert tone="danger">{errorText(t, sync.error)}</Alert>}
      {catalog && <p className="small muted">{catalog.updatedAt
        ? t("modelPricing.snapshot", { count: catalog.count,
            time: new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" }).format(new Date(catalog.updatedAt)) })
        : t("modelPricing.notSynced")}</p>}
      {data.data && !model && <p className="small muted">{t("modelPricing.noModels")}</p>}
      {model && data.data && (
        <Locked when={save.isPending}>
          <Field label={t("modelPricing.connection")}>
            <Select
              value={model.id}
              options={data.data.models.map((item) => ({
                value: item.id, label: item.label, description: item.host,
              }))}
              onValueChange={(value) => { setSelected(value); save.reset(); }}
            />
          </Field>
          <PriceEditor
            key={`${model.id}:${JSON.stringify(model.price)}`}
            model={model}
            orgId={orgId}
            catalogKey={[...queryKey, "catalog"]}
            ready={Boolean(catalog?.updatedAt)}
            saving={save.isPending}
            error={save.error}
            apply={(edit) => save.mutate(edit)}
          />
        </Locked>
      )}
    </Card>
  );
}

function PriceEditor({ model, orgId, catalogKey, ready, saving, error, apply }: {
  model: Model;
  orgId: string;
  catalogKey: readonly unknown[];
  ready: boolean;
  saving: boolean;
  error: unknown;
  apply: (edit: Edit) => void;
}) {
  const { t, i18n } = useTranslation();
  const api = useApi();
  const searchId = useId();
  const [fields, setFields] = useState(() => Object.fromEntries(priceFields.map((key) =>
    [key, model.price?.rates[key] === undefined ? "" : String(model.price.rates[key])],
  )));
  const [searching, setSearching] = useState(false);
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const [referenceKey, setReferenceKey] = useState("");
  const catalog = useQuery({
    queryKey: [...catalogKey, model.model, search],
    queryFn: () => api.agents.searchPrices(orgId, search, model.model),
    enabled: ready && searching,
    retry: false,
  });
  const referenceId = (row: Reference) => JSON.stringify([row.provider, row.model]);
  const reference = catalog.data?.rows.find((row) => referenceId(row) === referenceKey);
  const manual = model.priceConflict || model.price?.source === "manual" || model.price?.source === "endpoint";
  const parsed: Partial<Rates> = {};
  for (const key of priceFields) {
    const value = fields[key]?.trim();
    if (value) parsed[key] = /^[0-9]+(?:[.,][0-9]+)?$/.test(value) ? Number(value.replace(",", ".")) : NaN;
  }
  const valid = parsed.input !== undefined && parsed.output !== undefined &&
    Object.values(parsed).every((n) => Number.isFinite(n) && n >= 0 && n <= 10000);
  const format = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 8 });
  return (
    <div className="settings-rows">
      <p className="small muted">{model.priceConflict ? t("modelPricing.conflict") : model.price
        ? model.price.source === "models.dev"
          ? t("modelPricing.referenceSource", { provider: model.price.provider, model: model.price.model })
          : t("modelPricing.manualSource")
        : t("modelPricing.unpriced")}</p>
      <form onSubmit={(event) => {
        event.preventDefault();
        if (valid && !saving) apply({ source: "manual", id: model.id, rates: parsed as Rates });
      }}>
        <div className="row" style={{ flexWrap: "wrap", gap: 12 }}>
          {priceFields.map((key) => (
            <Field label={t(`modelPricing.rates.${key}`)} key={key}>
              <Input inputMode="decimal" value={fields[key]} onChange={(event) => setFields((previous) =>
                ({ ...previous, [key]: event.target.value }))} />
            </Field>
          ))}
        </div>
        <p className="small muted">{t("modelPricing.units")}</p>
        <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
          <Button type="submit" size="sm" disabled={!valid || saving}>{t("modelPricing.saveManual")}</Button>
          {model.price && model.price.source !== "endpoint" && (
            <Button type="button" size="sm" variant="ghost" disabled={saving}
              onClick={() => apply({ source: "clear", id: model.id })}>{t("modelPricing.removeLocal")}</Button>
          )}
        </div>
      </form>
      {!model.referenceAllowed
        ? <SettingNote icon="info">{t("modelPricing.plan")}</SettingNote>
        : manual
          ? !model.priceConflict && <SettingNote icon="info">{t("modelPricing.manualWins")}</SettingNote>
          : <Button type="button" size="sm" variant="ghost" aria-expanded={searching} disabled={!ready}
              onClick={() => setSearching(!searching)}>{t("modelPricing.browse")}</Button>}
      {searching && !manual && model.referenceAllowed && (
        <div>
          <form onSubmit={(event) => { event.preventDefault(); setReferenceKey(""); setSearch(typed.trim()); }}>
            <label htmlFor={searchId}>{t("modelPricing.search")}</label>
            <div className="row" style={{ gap: 8 }}>
              <Input id={searchId} value={typed} maxLength={160} onChange={(event) => setTyped(event.target.value)} />
              <Button type="submit" size="sm" loading={catalog.isFetching}>{t("modelPricing.search")}</Button>
            </div>
          </form>
          {catalog.isError && <ErrorState error={catalog.error} onRetry={() => void catalog.refetch()} />}
          {!!catalog.data?.rows.length && (
            <Field label={t("modelPricing.reference")}>
              <Select value={referenceKey || undefined}
                options={catalog.data.rows.map((row) => ({
                  value: referenceId(row), label: row.label, description: `${row.providerLabel} · ${row.model}`,
                }))}
                placeholder={t("modelPricing.chooseReference")}
                onValueChange={setReferenceKey}
              />
            </Field>
          )}
          {catalog.isSuccess && !catalog.data.rows.length && <p className="small muted">{t("modelPricing.noMatches")}</p>}
          {reference && (
            <div className="settings-rows">
              <p className="small muted">{priceFields.filter((key) => reference.rates[key] !== undefined).map((key) =>
                `${t(`modelPricing.rates.${key}`)} $${format.format(reference.rates[key] ?? 0)}`).join(" · ")}</p>
              <Button type="button" size="sm" disabled={saving || catalog.isFetching}
                onClick={() => apply({ id: model.id, source: "models.dev", provider: reference.provider,
                  model: reference.model, catalogAt: catalog.data?.catalog.updatedAt ?? null })}>
                {t("modelPricing.useReference")}
              </Button>
            </div>
          )}
        </div>
      )}
      {Boolean(error) && <Alert tone="danger">{errorText(t, error)}</Alert>}
    </div>
  );
}
