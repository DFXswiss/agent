// The app header: brand (link into the app, `/app`, while unlocked, else to the landing page `/`), the discovered header
// items (`shell/header/<area>.tsx`, e.g. org switcher, notification bell) and the settings link while unlocked, else
// the sign-in link. Mobile first: one row that wraps.
import { Link } from 'react-router-dom';
import { APP_START } from '../screens/login/StartRedirect';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';

export function Header({ items = headerItems() }: { readonly items?: readonly HeaderItem[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const phase = useStore((state) => state.session.phase, app.store);
  const unlocked = phase === 'unlocked';
  return (
    <header
      className="flex flex-wrap items-center gap-3 border-b border-gray-200 bg-white px-4 py-2"
      data-testid="shell.header"
    >
      <Link
        className="mr-auto flex min-h-11 items-center gap-3"
        to={unlocked ? APP_START : '/'}
        data-testid="shell.brand"
      >
        <DfxLogo label={t('shell.logo.alt')} />
        <span className="font-bold tracking-tight">{t('shell.brand')}</span>
      </Link>
      {unlocked && items.map(({ id, Component }) => <Component key={id} />)}
      {unlocked ? (
        <Link
          className="flex min-h-11 items-center text-blue-800 hover:underline"
          to="/settings"
          data-testid="shell.settings"
        >
          {t('shell.settings')}
        </Link>
      ) : (
        <Link
          className="flex min-h-11 items-center text-blue-800 hover:underline"
          to="/login"
          data-testid="shell.signin"
        >
          {t('shell.signin')}
        </Link>
      )}
    </header>
  );
}
