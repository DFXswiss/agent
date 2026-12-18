// The app header: brand (link into the app, `/app`, while unlocked, else to the landing page `/`), the state of the live
// connection as a ring with its words (`ConnectionBanner`), the discovered header items (`shell/header/<area>.tsx`,
// e.g. org switcher, notification bell) and the account entry while unlocked, else the sign-in link. The header holds no navigation (ADR-765): the account entry is the one way to the category
// "Account" (`/settings` and its pages), an icon named "Account and settings", current on each page of the category.
// The fixed-height bar is a shell-grid item with the brand and header actions in keyboard order; its notice row is
// the next shell-grid item, directly below the bar.
import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { APP_START } from '../screens/login/StartRedirect';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ConnectionBanner } from './ConnectionBanner';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';
import { HeaderNoticeSlot } from './header/joined';
import { HEADER_ICON_BUTTON, ShellIcon } from './icons';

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
      className={`${HEADER_ICON_BUTTON} aria-[current=page]:bg-blue-50`}
      to="/settings"
      aria-label={label}
      title={label}
      aria-current={isAccountPage(pathname) ? 'page' : undefined}
      data-testid="shell.settings"
    >
      <ShellIcon id="account" className="h-6 w-6" />
    </Link>
  );
}

export function Header({ items = headerItems() }: { readonly items?: readonly HeaderItem[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const phase = useStore((state) => state.session.phase, app.store);
  const unlocked = phase === 'unlocked';
  const [noticeSlot, setNoticeSlot] = useState<HTMLDivElement | null>(null);
  return (
    <>
      <header
        className="col-span-2 row-start-1 grid h-16 min-w-0 grid-cols-[8rem_minmax(0,1fr)] sm:grid-cols-[10rem_minmax(0,1fr)] lg:grid-cols-[15rem_minmax(0,1fr)]"
        data-testid="shell.header"
      >
        <Link
          className="relative z-10 col-start-1 row-start-1 flex h-16 min-w-0 items-center gap-4 border-b border-gray-200 bg-white px-2 [&_.dfx-logo]:w-12 sm:px-4 sm:[&_.dfx-logo]:w-[70px] lg:border-r lg:px-6"
          to={unlocked ? APP_START : '/'}
          aria-label={t('shell.brand')}
          data-testid="shell.brand"
        >
          <DfxLogo label={t('shell.logo.alt')} />
          <span className="font-bold tracking-tight" data-testid="shell.brand.text">
            {t('shell.brand')}
          </span>
        </Link>
        <div
          className="col-span-2 col-start-1 row-start-1 flex h-16 min-w-0 justify-end border-b border-gray-200 bg-white pl-32 pr-2 sm:pl-40 sm:pr-4 lg:col-span-1 lg:col-start-2 lg:pl-0"
          data-testid="shell.header.actions"
        >
          <HeaderNoticeSlot.Provider value={noticeSlot}>
            <div
              className="flex h-16 min-w-0 flex-1 items-center justify-end gap-0 sm:gap-1"
              data-testid="shell.header.items"
            >
              {unlocked && <ConnectionBanner />}
              {unlocked && items.map(({ id, Component }) => <Component key={id} />)}
              {unlocked ? (
                <AccountLink />
              ) : (
                <Link
                  className="flex min-h-11 shrink-0 items-center text-blue-800 hover:underline"
                  to="/login"
                  data-testid="shell.signin"
                >
                  {t('shell.signin')}
                </Link>
              )}
            </div>
          </HeaderNoticeSlot.Provider>
        </div>
      </header>
      <div
        ref={setNoticeSlot}
        className="col-span-2 col-start-1 row-start-2 flex min-w-0 flex-col gap-2 empty:hidden md:col-span-1 md:col-start-2"
        data-testid="shell.header.notices"
      />
    </>
  );
}
