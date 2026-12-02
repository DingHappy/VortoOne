import type { SpeechKey, SpeechKeyInput, SpeechProvider, SpeechTest } from "@vortoone/client";
import {
  useRemoveSpeechKey,
  useSaveSpeechKey,
  useSettings,
  useSpeechKey,
  useTestSpeechKey,
  useUpdateSettings,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { can } from "@vortoone/client/lib/permissions";
import {
  Button,
  Card,
  Chip,
  Dialog,
  DialogFooter,
  Icon,
  Input,
  Locked,
  ProviderLogo,
  Radio,
  RadioGroup,
  Select,
  SettingNote,
  Switch,
} from "@vortoone/ui";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { ErrorState, LoadingList } from "@/components/Loading";
import { PrefRow } from "@/components/NoticePrefs";
import { useOrg } from "@/components/org-context";

/** Who can be chosen, in the order the list shows them. Their names are the providers' own. */
const PROVIDERS: { id: SpeechProvider; name: string }[] = [
  { id: "mimo", name: "Xiaomi MiMo Token Plan" },
  { id: "elevenlabs", name: "ElevenLabs" },
  { id: "groq", name: "Groq" },
  { id: "openai", name: "OpenAI" },
  { id: "deepinfra", name: "DeepInfra" },
];

/** Configurações › Voz (ADR 0100). Who configures the workspace changes it; everyone else reads it. */
export function VoiceSettingsSection() {
  const { org } = useOrg();
  const settings = useSettings(org.id);
  const update = useUpdateSettings(org.id);
  const editable = can(org, "configure");
  if (!settings.data) {
    return settings.isError ? (
      <ErrorState error={settings.error} onRetry={() => void settings.refetch()} />
    ) : (
      <LoadingList count={1} avatar={false} trailing />
    );
  }
  const on = (update.isPending ? update.variables?.voiceMessages : undefined) ?? settings.data.voiceMessages;
  return (
    <VoiceSettingsCard
      on={on}
      available={settings.data.voiceAvailable}
      editable={editable}
      onChange={(voiceMessages) => {
        if (editable) update.mutate({ voiceMessages });
      }}
    />
  );
}

/**
 * The card of Configurações › Voz (ADR 0100): the workspace's switch, and on a server that isn't VortoOne's own, for
 * its owner, who turns voice into text (the API answers null to everyone else). A key is tried with the provider
 * before it is kept, sealed on the server and never shown again.
 */
export function VoiceSettingsCard({
  on,
  available,
  editable,
  onChange,
}: {
  on: boolean;
  available: boolean;
  editable: boolean;
  onChange: (next: boolean) => void;
}) {
  const { t } = useTranslation();
  const view = useSpeechKey().data;
  return (
    <Card aria-label={t("voice.settings.title")}>
      <div className="settings-rows">
        <PrefRow
          id="media-voice-on"
          icon="mic"
          label={t("voice.settings.on")}
          hint={available ? t("voice.settings.onHelp") : undefined}
          status={!available && t("voice.settings.noEngine")}
          control={
            <Switch
              checked={available && on}
              onCheckedChange={onChange}
              disabled={!editable || !available}
              aria-label={t("voice.settings.on")}
            />
          }
        />
      </div>
      {view && <SpeechProviderPicker view={view} />}
    </Card>
  );
}

function SpeechProviderPicker({ view }: { view: SpeechKey }) {
  const { t } = useTranslation();
  const test = useTestSpeechKey();
  const save = useSaveSpeechKey();
  const remove = useRemoveSpeechKey();
  const [forget, setForget] = useState<SpeechProvider | null>(null);
  const [forgetError, setForgetError] = useState<string | null>(null);
  const [provider, setProvider] = useState<SpeechProvider | undefined>(view.provider ?? undefined);
  const [model, setModel] = useState(view.model ?? "");
  const [source, setSource] = useState(view.connectionId ? `connection:${view.connectionId}` : view.provider ? "saved" : "new");
  const [region, setRegion] = useState<"cn" | "sgp">(view.region ?? "cn");
  const [value, setValue] = useState("");
  const [customModel, setCustomModel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [tested, setTested] = useState<SpeechTest | null>(null);
  const id = useId();
  const local = provider === "local";
  const busy = test.isPending || save.isPending || remove.isPending;
  const providerName = (id: SpeechProvider) =>
    id === "local" ? t("voice.settings.own") : (PROVIDERS.find((entry) => entry.id === id)?.name ?? id);
  const name = provider ? providerName(provider) : "";
  const connections = (view.connections ?? []).filter((connection) => connection.provider === provider);
  const savedProviders = view.savedProviders ?? (view.provider && !view.connectionId ? [view.provider] : []);
  const models = (provider && view.models?.[provider]) || [];
  const modelOptions = [...new Set([...models, ...(view.provider === provider && view.model ? [view.model] : [])])]
    .map((value) => ({ value, label: value }));
  const sourceOptions = [
    ...connections.map((connection) => ({
      value: `connection:${connection.id}`, label: connection.label,
      description: connection.source ? t(`voice.settings.connectionSource.${connection.source}`, { host: connection.host })
        : connection.host,
    })),
    ...(provider && savedProviders.includes(provider) ? [{ value: "saved", label: t("voice.settings.savedSource") }] : []),
    { value: "new", label: t(local ? "voice.settings.newAddress" : "voice.settings.newKey") },
  ];
  const resetTest = () => {
    setError(null);
    setTested(null);
  };
  const pick = (next: SpeechProvider) => {
    setProvider(next);
    setModel(view.provider === next ? (view.model ?? "") : (view.models?.[next]?.[0] ?? ""));
    setCustomModel("");
    const existing = view.connections?.find((connection) => connection.provider === next);
    if (view.provider === next && view.connectionId) setSource(`connection:${view.connectionId}`);
    else if (savedProviders.includes(next)) setSource("saved");
    else setSource(existing ? `connection:${existing.id}` : "new");
    setValue("");
    resetTest();
  };
  const input: SpeechKeyInput | undefined = provider ? {
    provider,
    model: model === "custom" ? customModel.trim() : model || undefined,
    ...(source.startsWith("connection:") ? { connectionId: source.slice("connection:".length) } : {}),
    ...(source === "new" && (local ? { baseUrl: value.trim() } : { apiKey: value.trim() })),
    ...(source === "new" && provider === "mimo" ? { region } : {}),
  } : undefined;
  const canTest = Boolean(input && sourceOptions.some((option) => option.value === source)
    && (source !== "new" || value.trim()) && (model !== "custom" || customModel.trim()));
  const runTest = () => {
    if (!input) return;
    resetTest();
    test.mutate(input, { onSuccess: setTested, onError: (e) => setError(errorText(t, e)) });
  };
  const apply = () => {
    if (!input || !tested) return;
    save.mutate({ ...input, testToken: tested.testToken }, {
      onSuccess: (result) => {
        if (!result.connectionId) setSource("saved");
        setModel(result.model ?? model);
        setValue("");
        resetTest();
      },
      onError: (e) => {
        setTested(null);
        setError(errorText(t, e));
      },
    });
  };
  return (
    <div className="voice-engine">
      <div className="voice-engine__body">
        <h3 className="voice-engine__title">{t("voice.settings.engineTitle")}</h3>
        <Locked when={busy}>
          <RadioGroup
            className="voice-engine__tiles"
            value={provider ?? ""}
            onValueChange={(next) => pick(next as SpeechProvider)}
            aria-label={t("voice.settings.engineTitle")}
          >
            {[...PROVIDERS.filter((option) => !view.models || view.models[option.id]), {
              id: "local" as const, name: t("voice.settings.own"),
            }].map((option) => (
              // biome-ignore lint/a11y/noLabelWithoutControl: the Radio inside is its control
              <label key={option.id} className="voice-tile">
                <Radio className="voice-tile__radio" value={option.id} aria-label={option.name} />
                {option.id === "local" ? (
                  <span className="voice-tile__own" aria-hidden="true"><Icon name="computer" size={16} /></span>
                ) : <ProviderLogo id={option.id} size="sm" />}
                <span className="voice-tile__name">{option.name}</span>
                <span className="voice-tile__check" aria-hidden="true"><Icon name="check" size={14} /></span>
              </label>
            ))}
          </RadioGroup>
          {provider && (
            <>
              <label className="voice-engine__label" htmlFor={`${id}-source`}>{t("voice.settings.source")}</label>
              <Select
                id={`${id}-source`}
                value={source}
                options={sourceOptions}
                placeholder={t("voice.settings.chooseSource")}
                onValueChange={(next) => { setSource(next); setValue(""); resetTest(); }}
              />
              {source === "new" && provider === "mimo" && (
                <>
                  <label className="voice-engine__label" htmlFor={`${id}-region`}>{t("voice.settings.region")}</label>
                  <Select
                    id={`${id}-region`}
                    value={region}
                    options={[
                      { value: "cn", label: t("voice.settings.regionCn") },
                      { value: "sgp", label: t("voice.settings.regionSgp") },
                    ]}
                    onValueChange={(next) => { setRegion(next); resetTest(); }}
                  />
                </>
              )}
              {source === "new" && (
                <>
                  <label className="voice-engine__label" htmlFor={`${id}-credential`}>
                    {local ? t("voice.settings.address") : t("voice.settings.key", { name })}
                  </label>
                  <Input
                    id={`${id}-credential`}
                    type={local ? "text" : "password"}
                    value={value}
                    autoComplete="off"
                    spellCheck={false}
                    placeholder={local ? "http://speech:8000/v1" : t("voice.settings.keyPlaceholder")}
                    onChange={(e) => { setValue(e.target.value); resetTest(); }}
                  />
                </>
              )}
              {modelOptions.length > 0 && (
                <>
                  <label className="voice-engine__label" htmlFor={`${id}-model`}>{t("voice.settings.model")}</label>
                  <Select
                    id={`${id}-model`}
                    value={model || models[0]}
                    options={local ? [...modelOptions, { value: "custom", label: t("voice.settings.customModel") }] : modelOptions}
                    onValueChange={(next) => { setModel(next); resetTest(); }}
                  />
                  {model === "custom" && (
                    <Input
                      aria-label={t("voice.settings.customModel")}
                      value={customModel}
                      onChange={(e) => { setCustomModel(e.target.value); resetTest(); }}
                    />
                  )}
                </>
              )}
              <span className="voice-engine__field">
                <Button variant="ghost" disabled={!canTest} loading={test.isPending} onClick={runTest}>
                  {t("voice.settings.testTranscription")}
                </Button>
                <Button disabled={!tested} loading={save.isPending} onClick={apply}>
                  {t("voice.settings.saveTranscription")}
                </Button>
              </span>
            </>
          )}
        </Locked>
        {error ? (
          <p className="ac-field__error" role="alert">{error}</p>
        ) : tested ? (
          <SettingNote icon="check">{t("voice.settings.sampleResult", { text: tested.text })}</SettingNote>
        ) : provider && (
          <p className="ac-field__example">{t("voice.settings.sampleHelp")}</p>
        )}
        {provider && !local && <SettingNote icon="info">{t("voice.settings.leaves", { name })}</SettingNote>}
        {view.state === "invalid" && <SettingNote icon="alert">{t("voice.settings.invalid")}</SettingNote>}
        {view.provider && (
          <span className="voice-engine__saved">
            <Chip icon={view.state === "ok" ? "check" : undefined} tone={view.state === "ok" ? "done" : undefined}>
              {[providerName(view.provider), view.model]
                .filter(Boolean).join(" · ")}
            </Chip>
            {view.hint && (
              <span className="small muted">
                {view.provider === "local" ? view.hint : t("settings.keyEndsIn", { hint: view.hint })}
              </span>
            )}
            <Button
              size="sm"
              variant="ghost"
              className="ac-btn--danger"
              disabled={busy}
              loading={remove.isPending}
              onClick={() => remove.mutate(undefined, {
                onSuccess: () => {
                  setProvider(undefined);
                  setSource("new");
                  setModel("");
                  setValue("");
                  resetTest();
                },
                onError: (e) => setError(errorText(t, e)),
              })}
            >
              {t("settings.remove")}
            </Button>
          </span>
        )}
        {!!view.backupProviders?.length && (
          <div className="settings-rows">
            <h3 className="voice-engine__title">{t("voice.settings.backupTitle")}</h3>
            {view.backupProviders.map((backup) => (
              <div className="voice-engine__saved" key={backup}>
                <span>{providerName(backup)}</span>
                <Button size="sm" variant="ghost" disabled={busy}
                  aria-label={t("voice.settings.forgetBackup", { name: providerName(backup) })}
                  onClick={() => { setForgetError(null); setForget(backup); }}>
                  {t("settings.remove")}
                </Button>
              </div>
            ))}
          </div>
        )}
        <Dialog
          open={forget !== null}
          title={forget ? t("voice.settings.forgetBackup", { name: providerName(forget) }) : ""}
          description={t("voice.settings.forgetBackupDetail")}
          closeLabel={t("common.close")}
          onOpenChange={(open) => { if (!open && !remove.isPending) setForget(null); }}
        >
          <DialogFooter note={forgetError && <span className="ac-field__error" role="alert">{forgetError}</span>}>
            <Button disabled={remove.isPending} onClick={() => setForget(null)}>{t("common.cancel")}</Button>
            <Button variant="danger" disabled={!forget || remove.isPending} loading={remove.isPending}
              onClick={() => {
                if (!forget) return;
                setForgetError(null);
                remove.mutate(forget, {
                  onSuccess: (next) => {
                    if (provider === forget && source === "saved" && !next.savedProviders?.includes(forget)) {
                      const canReuse = next.connections?.find((connection) => connection.provider === provider);
                      setSource(canReuse ? `connection:${canReuse.id}` : "new");
                      resetTest();
                    }
                    setForget(null);
                  },
                  onError: (e) => setForgetError(errorText(t, e)),
                });
              }}>
              {t("settings.remove")}
            </Button>
          </DialogFooter>
        </Dialog>
      </div>
    </div>
  );
}
