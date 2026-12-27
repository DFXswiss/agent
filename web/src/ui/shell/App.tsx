// Root of the signed-in client: the locale follows `user_settings.locale` once known (06-web.md section 2.5), else the
// browser's languages; the look follows the person's theme (section 12.3a); the router renders the screens inside the
// shell layout.
import { useEffect, useMemo, useReducer } from 'react';
import { RouterProvider } from 'react-router-dom';
import { createI18n, errorTextsLoaded, loadErrorTexts, pickLocale } from '../../core/i18n';
import { featureCheck } from '../../core/work/features';
import { AppCollapseLocks } from '../calm/collapse';
import { settleAddress } from '../history';
import { useStore } from '../hooks/useStore';
import { I18nProvider } from '../i18n';
import { appRoutes, createAppRouter, PROVIDER_FUTURE } from '../router';
import { useAppliedTheme } from '../theme/useTheme';
import { type AppEnv, AppEnvProvider } from './context';

export interface AppProps {
  readonly env: AppEnv;
  readonly languages: readonly string[];
  readonly router?: ReturnType<typeof createAppRouter>;
}

export function App({ env, languages, router }: AppProps) {
  const userLocale = useStore((state) => state.session.locale, env.app.store);
  const locale = pickLocale(userLocale, languages);
  // the error texts of a locale are a lazy chunk: a switch to a locale whose texts are not there yet loads them and
  // renders again once they are (a chunk that cannot be loaded keeps the generic message with the code)
  const ready = errorTextsLoaded(locale);
  const [, loaded] = useReducer((count: number) => count + 1, 0);
  useEffect(() => {
    if (!ready) void loadErrorTexts(locale).then(() => loaded());
  }, [locale, ready]);
  // a new i18n once the texts are there, so every screen that shows an error renders again with them
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `ready`: `error()` reads the texts loaded since
  const i18n = useMemo(() => createI18n(locale), [locale, ready]);
  // the routes of a feature this hub has switched off do not exist for the router (ADR-906 section 11)
  const { config, store } = env.app;
  const appRouter = useMemo(
    () =>
      router ??
      createAppRouter(appRoutes(undefined, undefined, featureCheck(config)), () => store.getState().me.profile),
    [router, config, store],
  );
  // the address shows the organization's name as soon as it is known, and follows when it is set, changed or removed:
  // in place, without a navigation (`history.ts`)
  const profile = useStore((state) => state.me.profile, store);
  useEffect(() => settleAddress(profile), [profile]);
  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);
  // the look of the person's theme on every hub, whatever its feature switches (06-web.md section 12.3a)
  useAppliedTheme(config, store);
  return (
    <AppEnvProvider value={env}>
      <I18nProvider value={i18n}>
        {/* the locks of the collapsible monitoring sections of the signed-in user (`calm/Disclosure.tsx`) */}
        <AppCollapseLocks store={env.app.store} prefs={env.app.prefs}>
          <RouterProvider router={appRouter} future={PROVIDER_FUTURE} />
        </AppCollapseLocks>
      </I18nProvider>
    </AppEnvProvider>
  );
}
