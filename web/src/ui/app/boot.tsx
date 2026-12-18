// Start of the client (06-web.md sections 2.2, 2.6, 10.4, 12.6): locale, configuration check against the hub, browser
// support, the persistence and the stored session (a reload is `locked`, or `unlocked` by the device key of a browser
// that stays signed in, rule E-40), then the app
// with its router – or the blocking error page / the unsupported-browser page. Once the hub is known, the long-task
// early warning starts (ADR-086 section 5), signed in or not; its code is a lazy chunk (not in the first load). The
// error texts of the locale are a lazy chunk as well: requested with the configuration check, awaited only by the
// blocking error page; the app renders without them and again once they are there (App, also for the person's locale).
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import type { Credentials } from '../../core/account/ceremony';
import { Prefs, type PrefStorage } from '../../core/account/prefs';
import { AppSession, exclusiveOf } from '../../core/account/session';
import { checkConfig, type ConfigResult } from '../../core/config/check';
import type { LiveShare } from '../../core/net/shared';
import { createI18n, loadErrorTexts, pickLocale } from '../../core/i18n';
import { Persist } from '../../core/persist';
import { appStore, type Store } from '../../core/store';
import { setConfig } from '../../core/store/slices/config';
import { I18nProvider } from '../i18n';
import { deviceKeys } from '../prf-missing/device';
import { App } from '../shell/App';
import { type Feature, missingFeatures } from '../shell/support';
import { Unsupported } from '../screens/errors/Unsupported';
import { BootLoader } from './BootLoader';
import { ErrorPage } from './ErrorPage';

export interface BootInput {
  readonly container: Element;
  readonly fetch: typeof globalThis.fetch;
  readonly rootKey: string;
  readonly origin: string;
  readonly languages: readonly string[];
  /** `navigator.credentials`. */
  readonly credentials: Credentials;
  /** IndexedDB of the page. */
  readonly indexedDB: IDBFactory;
  /** `localStorage` of the page (null if unavailable). */
  readonly storage: PrefStorage | null;
  /** `navigator.locks` of the page: one tab renews a session that stays signed in (absent: each tab on its own). */
  readonly locks?: Parameters<typeof exclusiveOf>[0];
  /** Web Locks and BroadcastChannel of the page: its tabs share one live stream (absent or null: each tab its own). */
  readonly share?: LiveShare | null;
  /** What the browser lacks (default: `missingFeatures` of the page). */
  readonly missing?: () => Promise<readonly Feature[]>;
  readonly store?: Store;
  /** Starts the long-task early warning (default: `startLongTaskMonitor` on the page's window). */
  readonly longTasks?: (hub: LongTaskHub) => void;
}

export interface LongTaskHub {
  readonly origin: string;
  readonly version: string;
  readonly fetch: typeof globalThis.fetch;
}

/** Nothing: the page then runs without the long-task early warning. */
const withoutMonitor = (): void => undefined;

/** The long-task early warning of the page, loaded after the start (not part of the first load, 06-web.md 12.2); a
 * chunk that cannot be loaded leaves the page without it. */
const pageLongTasks = (hub: LongTaskHub): void =>
  void import('../../core/monitoring/longtasks').then(
    (monitor) => void monitor.startLongTaskMonitor(monitor.browserMonitorOptions(window, hub)),
    withoutMonitor,
  );

export async function boot(input: BootInput): Promise<ConfigResult> {
  const { container, fetch, rootKey, origin, languages } = input;
  const i18n = createI18n(pickLocale(null, languages));
  document.documentElement.lang = i18n.locale;
  const root = createRoot(container);
  const page = (content: React.ReactNode) =>
    root.render(
      <StrictMode>
        <I18nProvider value={i18n}>{content}</I18nProvider>
      </StrictMode>,
    );
  page(<BootLoader />);
  // requested now, waited for only by the blocking error page: the configuration is preloaded with the page, so a wait
  // here would add the chunk's round trip to every first load (06-web.md section 12.2)
  const errorTexts = loadErrorTexts(i18n.locale);
  // the browser's support and its storage are asked while the configuration is verified: each of them waits for the
  // browser (WebCrypto, IndexedDB), not for the page, so one after another they only added their waits to the first
  // screen (06-web.md section 12.2); a storage the start does not use is closed again
  const asked = (input.missing ?? missingFeatures)();
  const opening = Persist.open(input.indexedDB).catch(() => null);
  const unused = () => void opening.then((opened) => opened?.close());
  const result = await checkConfig({ fetch, rootKey, origin });
  if (!result.ok) {
    unused();
    void asked.catch(() => undefined);
    await errorTexts;
    page(<ErrorPage code={result.code} />);
    return result;
  }
  (input.longTasks ?? pageLongTasks)({ origin: result.config.origin, version: result.config.version, fetch });
  const missing = await asked;
  // a browser that lacks a feature gets its page at once, without waiting for the storage it will not use
  if (missing.length > 0) unused();
  const persist = missing.length === 0 ? await opening : null;
  if (persist === null) {
    page(<Unsupported missing={missing.length === 0 ? ['indexeddb'] : missing} />);
    return result;
  }
  const store = input.store ?? appStore;
  setConfig(store, result.config);
  const app = new AppSession({
    store,
    fetch,
    config: result.config,
    rootKey,
    persist,
    prefs: new Prefs(input.storage),
    device: () => deviceKeys(input.indexedDB),
    exclusive: exclusiveOf(input.locks),
    share: input.share ?? null,
  });
  await app.restore();
  root.render(
    <StrictMode>
      <App env={{ app, credentials: input.credentials, origin }} languages={languages} />
    </StrictMode>,
  );
  return result;
}
