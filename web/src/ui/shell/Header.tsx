// The app header, the design's topbar (06-web.md section 12.3a): 64 px, the surface with a 1 px line below it and an
// inset of 16 px. Signed in it stands in the content column beside the sidebar (full width below `md`): the
// organization switcher at its left, directly after it the place for the one control of the open page (`PageTools.tsx`,
// ADR-4707; nothing while the page has none), then at its right the further discovered header items
// (`shell/header/<area>.tsx`, e.g. the credit and the notification bell) and the account entry with its menu
// (`AccountMenu`). Where the bar is too narrow the search gives up width first (from `lg`, down to 160 px), then the
// page's control, then the switcher and, below `lg`, the credit are cut, down to a touch target; nothing lies over
// anything. The state of the live connection is in the account menu, as in the design; the header keeps its polite live
// region (`ConnectionAnnouncer`), which announces each change while the menu is closed. Signed out, without a sidebar,
// it spans the page with the brand at its left and the sign-in link at its right; on the sign-in page itself (`/login`)
// that link is left out, the page's own button signs in. The header holds no navigation (ADR-765): the
// account entry is the one way to the category "Account" (`/settings` and its pages). Its notice row is the next
// shell-grid item, directly below the bar. The header items and the account entry are shown only while signed in: they
// load with the first signed-in screen (`HeaderSignedIn.tsx`), not with the first load of the app (06-web.md section
// 12.2).
import { lazy, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import type { HeaderItem } from '../registries/header-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Deferred } from '../lazy/Deferred';
import { Brand } from './Brand';
import { ConnectionAnnouncer } from './ConnectionBanner';
import { useAppEnv } from './context';
import { HeaderNoticeSlot } from './header/joined';
import { PAGE_ITEMS_SHRINK, PAGE_TOOLS_PLACE } from './PageTools';

export { isAccountPage } from './accountPage';

const HeaderStart = lazy(() => import('./HeaderSignedIn').then((module) => ({ default: module.HeaderStart })));
const HeaderEnd = lazy(() => import('./HeaderSignedIn').then((module) => ({ default: module.HeaderEnd })));

interface Props {
  /** The header items; the discovered ones (`registries/header-items.ts`) when absent. */
  readonly items?: readonly HeaderItem[];
  /** Takes the element for the control of the open page (`PageTools.tsx`). */
  readonly pageTools?: (element: HTMLElement | null) => void;
}

export function Header({ items, pageTools }: Props) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const phase = useStore((state) => state.session.phase, app.store);
  const unlocked = phase === 'unlocked';
  const onSignIn = useLocation().pathname === '/login';
  const [noticeSlot, setNoticeSlot] = useState<HTMLDivElement | null>(null);
  return (
    <>
      <header
        className={`row-start-1 flex h-16 min-w-0 items-center gap-2 border-b border-gray-200 bg-white px-4 ${
          unlocked ? 'col-start-1 md:col-start-2' : 'col-span-full'
        }`}
        data-testid="shell.header"
      >
        {!unlocked && (
          <Brand
            className="flex h-16 min-w-0 shrink-0 items-center gap-4 [&_.dfx-logo]:h-[22px] [&_.dfx-logo]:w-[70px]"
            textClassName="text-lg font-bold tracking-tight"
          />
        )}
        <HeaderNoticeSlot.Provider value={noticeSlot}>
          <div className="flex h-16 min-w-0 flex-1 items-center gap-2" data-testid="shell.header.actions">
            <div
              className={`mr-auto flex items-center ${unlocked ? 'min-w-11' : 'min-w-0'}`}
              data-testid="shell.header.start"
            >
              {unlocked && (
                <Deferred>
                  <HeaderStart items={items} />
                </Deferred>
              )}
            </div>
            {unlocked && <div ref={pageTools} className={PAGE_TOOLS_PLACE} data-testid="shell.header.page" />}
            <div
              className={`flex h-16 min-w-min items-center justify-end gap-2 ${PAGE_ITEMS_SHRINK}`}
              data-testid="shell.header.items"
            >
              {unlocked && <ConnectionAnnouncer />}
              {unlocked ? (
                <Deferred>
                  <HeaderEnd items={items} />
                </Deferred>
              ) : onSignIn ? null : (
                <Link
                  className="flex min-h-11 shrink-0 items-center text-blue-800 hover:underline"
                  to="/login"
                  data-testid="shell.signin"
                >
                  {t('shell.signin')}
                </Link>
              )}
            </div>
          </div>
        </HeaderNoticeSlot.Provider>
      </header>
      <div
        ref={setNoticeSlot}
        className={`row-start-2 flex min-w-0 flex-col gap-2 empty:hidden ${
          unlocked ? 'col-start-1 md:col-start-2' : 'col-span-full'
        }`}
        data-testid="shell.header.notices"
      />
    </>
  );
}
