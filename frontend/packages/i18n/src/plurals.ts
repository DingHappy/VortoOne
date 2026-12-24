import type { AppLocale } from "./locale";

export type LocaleStrings = { [key: string]: string | LocaleStrings };

/** Where CLDR's `many` only covers round millions, the same words as `other`. */
const MANY_IS_OTHER = new Set<string>(["es", "fr", "it", "pt-BR"]);

/**
 * A language's plural forms its translators may leave out, filled in from `_other`.
 * Currently active languages (`en`, `zh-Hans`) need no gap filling; kept as a pass-through hook for future locales.
 */
export function fillPluralGaps(code: AppLocale, strings: LocaleStrings): LocaleStrings {
  const many = MANY_IS_OTHER.has(code);
  if (!many) return strings;
  const walk = (node: LocaleStrings): LocaleStrings => {
    const out: LocaleStrings = {};
    for (const [key, value] of Object.entries(node)) {
      out[key] = typeof value === "string" ? value : walk(value);
      if (typeof value !== "string" || !key.endsWith("_other")) continue;
      const base = key.slice(0, -"_other".length);
      if (!(`${base}_many` in node)) out[`${base}_many`] = value;
    }
    return out;
  };
  return walk(strings);
}
