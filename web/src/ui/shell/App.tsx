// Root of the signed-in client: the locale follows `user_settings.locale` once known (06-web.md section 2.5), else the
// browser's languages; the look follows the person's theme (section 12.3a); the router renders the screens inside the
// shell layout.
import { useEffect, useMemo } from 'react';
import { RouterProvider } from 'react-router-dom';
import { createI18n, pickLocale } from '../../core/i18n';
import { featureCheck } from '../../core/work/features';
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
  const i18n = useMemo(() => createI18n(locale), [locale]);
  // the routes of a feature this hub has switched off do not exist for the router (ADR-906 section 11)
  const config = env.app.config;
  const appRouter = useMemo(
    () => router ?? createAppRouter(appRoutes(undefined, undefined, featureCheck(config))),
    [router, config],
  );
  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);
  // the look of the person's theme, only on a hub with work management switched on (06-web.md section 12.3a)
  useAppliedTheme(config, env.app.store);
  return (
    <AppEnvProvider value={env}>
      <I18nProvider value={i18n}>
        <RouterProvider router={appRouter} future={PROVIDER_FUTURE} />
      </I18nProvider>
    </AppEnvProvider>
  );
}
