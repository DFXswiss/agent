// i18n of the web client (06-web.md section 2.5): area catalogs discovered from `catalog/<area>.<locale>.json`
// (ADR-027 section 4) and the generated error catalog.
import { buildCatalogs, translate, type Catalog, type Params } from './catalog';
import { errorMessage, type ErrorCatalog, type ErrorMessage } from './errors';
import type { Locale } from './locale';

export { DEFAULT_LOCALE, LOCALES, isLocale, pickLocale, type Locale } from './locale';
export { buildCatalogs, interpolate, translate, type Catalog, type Params } from './catalog';
export { errorMessage, type ErrorCatalog, type ErrorMessage, type ErrorText } from './errors';
export {
  formatClock,
  formatCompact,
  formatCompactCount,
  eventDay,
  formatEventTime,
  formatMoney,
  formatNumber,
  localTimeZone,
  type TimeOptions,
} from './format';

export const catalogs: Record<Locale, Catalog> = buildCatalogs(
  import.meta.glob('./catalog/*.json', { eager: true, import: 'default' }),
);

/**
 * The error texts of each locale (`errors.<locale>.json`): a lazily loaded chunk per locale, not part of the first load
 * (06-web.md section 12.2), filled by `loadErrorTexts`. Until then a locale's catalog is empty and `error()` gives the
 * generic message with the code.
 */
export const errorCatalogs: Record<Locale, ErrorCatalog> = { de: {}, en: {} };

/** The error texts of a locale as a module. */
export type ErrorTexts = () => Promise<{ readonly default: ErrorCatalog }>;

const ERROR_TEXTS: Record<Locale, ErrorTexts> = {
  de: () => import('./errors.de.json'),
  en: () => import('./errors.en.json'),
};

/** Whether the error texts of `locale` are loaded. */
export function errorTextsLoaded(locale: Locale): boolean {
  return Object.keys(errorCatalogs[locale]).length > 0;
}

/**
 * Loads the error texts of `locale` into `errorCatalogs`; true once they are there. A chunk that cannot be loaded
 * leaves the generic message with the code and gives false; the next call tries again.
 */
export async function loadErrorTexts(locale: Locale, load: ErrorTexts = ERROR_TEXTS[locale]): Promise<boolean> {
  if (errorTextsLoaded(locale)) return true;
  try {
    errorCatalogs[locale] = (await load()).default;
    return true;
  } catch {
    return false;
  }
}

export interface I18n {
  readonly locale: Locale;
  t(key: string, params?: Params): string;
  error(code: string): ErrorMessage;
}

export function createI18n(locale: Locale): I18n {
  return {
    locale,
    t: (key, params) => translate(catalogs, locale, key, params),
    error: (code) => errorMessage(errorCatalogs, catalogs[locale], locale, code),
  };
}

/**
 * Adds the texts of an area that only lazily loaded parts use (`lazy/<area>.<locale>.json`, imported by that part's
 * `lazy/<area>.ts`) to the catalogs, so they stay out of the first load (06-web.md section 12.2); adding them again
 * changes nothing.
 */
export function extendCatalogs(area: string, texts: Readonly<Record<Locale, Readonly<Record<string, string>>>>): void {
  for (const locale of Object.keys(texts) as Locale[]) {
    const catalog = catalogs[locale] as Record<string, string>;
    for (const [key, text] of Object.entries(texts[locale])) catalog[`${area}.${key}`] = text;
  }
}
