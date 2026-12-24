/**
 * The app's languages (ADR 0122). English is the source and the default; every other language falls back to it per
 * key. `ready` languages are the ones people can pick and the ones picked for them; the server accepts every code.
 * `weekStart` (0 Sunday, 1 Monday, CLDR) is stored because Firefox has no `Intl.Locale.getWeekInfo`. `script` drives
 * the font rules and the typography checks.
 */
export const LOCALES = [
  { code: "en", native: "English", english: "English", intl: "en-US", weekStart: 0, script: "latin", ready: true },
  {
    code: "zh-Hans",
    native: "简体中文",
    english: "Chinese (Simplified)",
    intl: "zh-CN",
    weekStart: 0,
    script: "cjk",
    ready: true,
  },
] as const satisfies readonly {
  code: string;
  native: string;
  english: string;
  intl: string;
  weekStart: 0 | 1;
  script: "latin" | "cjk" | "cyrillic";
  ready: boolean;
}[];

export type LocaleInfo = (typeof LOCALES)[number];
export type AppLocale = LocaleInfo["code"];
export const DEFAULT_LOCALE: AppLocale = "en";
/** Every code, for `z.enum` and i18next's `supportedLngs`. */
export const LOCALE_CODES = LOCALES.map((l) => l.code) as [AppLocale, ...AppLocale[]];

const BY_CODE = new Map<string, LocaleInfo>(LOCALES.map((l) => [l.code, l]));

export const localeInfo = (code: AppLocale): LocaleInfo => BY_CODE.get(code) ?? LOCALES[0];

export const isAppLocale = (v: unknown): v is AppLocale => typeof v === "string" && BY_CODE.has(v);

/** The languages people can pick, in the registry's order. */
export const readyLocales = (): LocaleInfo[] => LOCALES.filter((l) => l.ready);

/**
 * One tag's language: every Chinese tag → zh-Hans (Traditional Chinese has no translation of its own, and Simplified
 * reads closer than English); English tags → en.
 */
function tagLocale(tag: string): AppLocale | null {
  const base = tag.trim().replace(/_/g, "-").toLowerCase().split("-")[0] ?? "";
  if (base === "zh") return "zh-Hans";
  return isAppLocale(base) ? base : null;
}

/** The first tag (most preferred first) that matches a language people can pick, or any registry language with `all`. */
export function appLocale(tags: readonly (string | null | undefined)[], all = false): AppLocale | null {
  for (const tag of tags) {
    const code = tag ? tagLocale(tag) : null;
    if (code && (all || localeInfo(code).ready)) return code;
  }
  return null;
}

/**
 * The Intl tag to format with: the person's own browser tag when it is the same language (en-GB keeps 24h and
 * day-first dates), else the registry's.
 */
export function intlLocale(code: AppLocale, browserTags: readonly string[] = []): string {
  const own = browserTags.find((tag) => tagLocale(tag) === code);
  if (!own) return localeInfo(code).intl;
  try {
    return Intl.getCanonicalLocales(own.replace(/_/g, "-"))[0] ?? localeInfo(code).intl;
  } catch {
    return localeInfo(code).intl;
  }
}
