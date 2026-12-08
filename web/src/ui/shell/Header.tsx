// The app header: brand (link into the app, `/app`, while unlocked, else to the landing page `/`), the discovered header
// items (`shell/header/<area>.tsx`, e.g. org switcher, notification bell) and the account entry while unlocked, else
// the sign-in link. The header holds no navigation (ADR-765): the account entry is the one way to the category
// "Account" (`/settings` and its pages), an icon named "Account and settings", current on each page of the category.
// Mobile first: one row that wraps.
import { Link, useLocation } from 'react-router-dom';
import { APP_START } from '../screens/login/StartRedirect';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';

/** Whether `pathname` is a page of the category "Account" (`/settings` and the pages below it). */
export function isAccountPage(pathname: string): boolean {
  return pathname === '/settings' || pathname.startsWith('/settings/');
}

function AccountLink() {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const label = t('shell.settings');
  return (
    <Link
      className="flex min-h-11 min-w-11 items-center justify-center rounded-full text-gray-600 hover:bg-gray-100 hover:text-gray-900 aria-[current=page]:bg-blue-50 aria-[current=page]:text-blue-800"
      to="/settings"
      aria-label={label}
      title={label}
      aria-current={isAccountPage(pathname) ? 'page' : undefined}
      data-testid="shell.settings"
    >
      <svg aria-hidden="true" viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="2">
        <circle cx="12" cy="8" r="4" />
        <path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7" strokeLinecap="round" />
      </svg>
    </Link>
  );
}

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
        <AccountLink />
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
