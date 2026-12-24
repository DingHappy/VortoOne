/**
 * @vortoone/i18n: the UI strings of the web, phone and desktop apps (ADR 0035, ADR 0122, ADR-043).
 * English is the source; Simplified Chinese (`zh-Hans`) is stored in `locales/zh-Hans.json` and falls back to English
 * per key. Apps load one language at a time through `@vortoone/i18n/load`; this module holds them all (tests, tools).
 */
import { en } from "./en";
import type { AppLocale } from "./locale";
import zhHans from "./locales/zh-Hans.json";
import { fillPluralGaps, type LocaleStrings } from "./plurals";

export { en, type Translations as Strings, type Translations } from "./en";
export { fillPluralGaps, type LocaleStrings } from "./plurals";

/** Every language's strings as written. */
export const STRINGS: Record<AppLocale, LocaleStrings> = {
  en,
  "zh-Hans": zhHans,
};

/** i18next resources for every language at once, one namespace (`translation`), plural gaps filled. */
export const resources = /* @__PURE__ */ Object.fromEntries(
  Object.entries(STRINGS).map(([code, strings]) => [code, { translation: fillPluralGaps(code as AppLocale, strings) }]),
) as Record<AppLocale, { translation: LocaleStrings }>;

const leafAt = (tree: LocaleStrings, key: string): unknown =>
  key
    .split(".")
    .reduce<unknown>((node, k) => (node && typeof node === "object" ? (node as LocaleStrings)[k] : undefined), tree);

/**
 * A string the server writes itself (a computer's default name) in `code`, English where that language has none,
 * with `{{name}}` filled from `vars`. With `vars.count`, its plural form comes first (`key_one`, `key_few`…), as
 * i18next picks it.
 */
export function serverText(code: AppLocale, key: string, vars: Record<string, string> = {}): string {
  const forms =
    vars.count === undefined ? [] : [`${key}_${new Intl.PluralRules(code).select(Number(vars.count))}`, `${key}_other`];
  for (const k of [...forms, key]) {
    const raw = leafAt(STRINGS[code], k) ?? leafAt(en, k);
    if (typeof raw === "string") return raw.replace(/\{\{\s*(\w+)\s*\}\}/g, (m, name: string) => vars[name] ?? m);
  }
  return key;
}
