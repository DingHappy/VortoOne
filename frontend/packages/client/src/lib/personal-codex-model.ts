import type { PersonalCodexModel, PersonalCodexModelChoice } from "../api/types";

export type CodexCatalog = Pick<PersonalCodexModel, "cliDefault"> & { models?: PersonalCodexModel["models"] };

/** Empty values stay empty on the wire so changes to the local CLI settings are picked up on the next turn. */
export function codexModelSelection(catalog: CodexCatalog | undefined, choice: PersonalCodexModelChoice) {
  const { model, effort } = choice;
  const selected = catalog?.models?.find((row) => row.id === (model || catalog.cliDefault?.model));
  const efforts = selected?.efforts ?? [];
  const level = (!model && catalog?.cliDefault?.effort) || selected?.defaultEffort || "";
  const defaultEffort = efforts.includes(level) ? level : "";
  return {
    selected,
    efforts,
    defaultEffort,
    valid: (!model || !!selected) && (!effort || efforts.includes(effort)),
  };
}

export function changeCodexModel(catalog: CodexCatalog, choice: PersonalCodexModelChoice, model: string) {
  const { efforts } = codexModelSelection(catalog, { model, effort: "" });
  return { model, effort: model && efforts.includes(choice.effort) ? choice.effort : "" };
}
