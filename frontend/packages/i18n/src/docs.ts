import type { AppLocale } from "./locale";

/** Documentation and download links point to the official VortoOne site. */
export const DOCS_SITE = "https://vortoone.com";

/** The landing's language folders: English at the root, Chinese under `zh/`, Portuguese under `pt/`. */
const FOLDER: Partial<Record<AppLocale, string>> = { en: "", "pt-BR": "pt/", "zh-Hans": "zh/" };

/** A docs page (the index without `slug`) in `locale`, at a section. */
export const docsUrl = (locale: AppLocale, slug?: string, section?: string) =>
  `${DOCS_SITE}/${FOLDER[locale] ?? `${locale}/`}docs${slug ? `/${slug}` : ""}${section ? `#${section}` : ""}`;

/** The desktop app's download page on the public site (the landing). */
export const DOWNLOAD_URL = `${DOCS_SITE}/download/`;
