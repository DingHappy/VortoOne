import type { PersonalCodexModelChoice } from "@vortoone/client";
import { changeCodexModel, type CodexCatalog, codexModelSelection } from "@vortoone/client/lib/personal-codex-model";
import { Field, Select, SettingNote } from "@vortoone/ui";
import { useTranslation } from "react-i18next";

export function PersonalCodexModelFields({
  catalog, choice, disabled, onChange, compact = false,
}: {
  catalog: CodexCatalog;
  choice: PersonalCodexModelChoice;
  disabled?: boolean;
  onChange: (choice: PersonalCodexModelChoice) => void;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  const { model, effort } = choice;
  const { selected, efforts, defaultEffort, valid } = codexModelSelection(catalog, choice);
  const models = catalog.models ?? [];
  const configured = models.find((row) => row.id === catalog.cliDefault?.model);
  const modelOptions = [
    { value: "", label: [t("personalCodex.model.default"), configured?.label].filter(Boolean).join(" · ") },
    ...models.map(({ id, label }) => ({ value: id, label })),
  ];
  if (model && !selected) {
    modelOptions.push({ value: model, label: t("personalCodex.model.unlisted", { model }) });
  }
  const levelName = (level: string) => {
    const label = t(`personalCodex.effort.level.${level}`, { defaultValue: level });
    return label === level ? level : `${label} · ${level}`;
  };
  const modelSelect = (
    <Select
      aria-label={t("personalCodex.model.label")}
      value={model}
      options={modelOptions}
      onValueChange={(value) => onChange(changeCodexModel(catalog, choice, value))}
      disabled={disabled}
    />
  );
  const effortSelect = (
    <Select
      aria-label={t("personalCodex.effort.label")}
      value={efforts.includes(effort) ? effort : ""}
      options={[
        { value: "", label: [t("personalCodex.effort.default"), defaultEffort && levelName(defaultEffort)].filter(Boolean).join(" · ") },
        ...efforts.map((value) => ({ value, label: levelName(value) })),
      ]}
      onValueChange={(value) => onChange({ model, effort: value })}
      disabled={disabled || !efforts.length}
    />
  );
  return (
    <>
      {compact ? modelSelect : <Field label={t("personalCodex.model.label")}>{modelSelect}</Field>}
      {efforts.length || !model ? (
        compact ? effortSelect : <Field label={t("personalCodex.effort.label")}>{effortSelect}</Field>
      ) : null}
      {!valid ? (
        <SettingNote icon="alert" live>{t("personalCodex.setup.unavailableModel")}</SettingNote>
      ) : !selected && !compact ? (
        <SettingNote icon="info" quiet>{t("personalCodex.effort.selectModel")}</SettingNote>
      ) : null}
    </>
  );
}
