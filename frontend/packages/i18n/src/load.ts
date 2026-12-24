import type { AppLocale } from "./locale";
import { fillPluralGaps, type LocaleStrings } from "./plurals";

const json = (code: AppLocale, load: () => Promise<{ default: LocaleStrings }>) => () =>
  load().then((m) => fillPluralGaps(code, m.default));

/** Each language as its own download: an app loads only the one in use (and English, the fallback). */
export const loadStrings: Record<AppLocale, () => Promise<LocaleStrings>> = {
  en: () => import("./en").then((m) => m.en),
  "zh-Hans": json("zh-Hans", () => import("./locales/zh-Hans.json")),
};
