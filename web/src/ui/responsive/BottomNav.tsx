// Bottom navigation below `md` (06-web.md section 12.1): Home, Orchestrator (ADR-320), Tasks, Notifications and More,
// reachable with the thumb. Tasks opens the task overview of the active org (all readable workgroups, KOR-32), the
// first page of the category "Tasks" (ADR-642), and is current on each of its pages. More opens a sheet with every
// other item of the main navigation (the top level of the navigation tree, `useMenuLinks`: AI subscriptions, Community,
// Organization, Monitoring, Platform for the platform roles, …; a category current on each of its pages) and the
// security page; the settings are the account entry of the header on every width (ADR-765). An item's count shows in the
// sheet (no dot on More, as the design's bar has none; a screen reader hears "New messages" on More). Shown only with an
// active org (signed in).
import '../../core/i18n/lazy/home';
import { useState } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { type NavEntry, navEntries } from '../nav';
import { useAppEnv } from '../shell/context';
import { ShellIcon } from '../shell/icons';
import MoreNav from '../shell/MoreNav';
import { useMenuLinks } from '../shell/Nav';

/** Items of the bar itself (the category "Tasks" is the bar's Tasks); the rest of the main navigation goes to "More". */
export const BAR_IDS = ['home', 'orchestrator', 'work'];

/** An item of the bar (the design's bottom bar): the 20 px icon 8 px from the top, its label 8 px below in 12 px type,
 *  the secondary text colour, current in the accent's text and semibold. The label has the whole fifth of the bar, no
 *  inset at its sides, so "Notifications" stays one line on a phone of 390 px; only a narrower bar breaks it. */
const ITEM =
  'flex h-full min-h-11 min-w-0 flex-col items-center justify-start gap-2 pt-2 text-center text-xs leading-[1.2] ' +
  'text-gray-600 [overflow-wrap:anywhere] aria-[current=page]:font-semibold aria-[current=page]:text-blue-800';

export function BottomNav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { pathname } = useLocation();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const [more, setMore] = useState(false);
  const links = useMenuLinks(entries, org);
  if (org === null) return null;
  const dot = links.some((link) => !BAR_IDS.includes(link.id) && link.count > 0);
  const moreCurrent = links.some((link) => !BAR_IDS.includes(link.id) && link.current) || pathname === '/security';
  const base = `/o/${encodeURIComponent(org)}`;
  // the badge of a bar entry comes from its discovered entry (Home's count of decisions, KOR-39; the same count on Tasks
  // while the start page of net free is on, ADR-1189)
  const badge = (id: string) => entries.find((entry) => entry.id === id)?.Badge;
  // the bar's Tasks is the category "Tasks": current on each of its pages, as the category in the desktop navigation
  const work = links.some((link) => link.id === 'work' && link.current);
  const items = [
    { id: 'home', icon: 'home', to: base, label: t('home.nav'), Badge: badge('home') },
    { id: 'orchestrator', icon: 'orchestrator', to: '/orchestrator', label: t('orchestratornav.nav') },
    { id: 'tasks', icon: 'tasks', to: `${base}/tasks`, label: t('shell.tasks'), current: work, Badge: badge('tasks') },
    { id: 'notifications', icon: 'notifications', to: '/notifications', label: t('shell.notifications') },
  ];
  return (
    <nav
      aria-label={t('shell.bottom.label')}
      // 64 px and the safe area below it, the surface with a 1 px line above
      className="fixed inset-x-0 bottom-0 z-30 box-content h-16 border-t border-gray-200 bg-white pb-[env(safe-area-inset-bottom)] md:hidden"
      data-testid="shell.bottom"
    >
      <ul className="grid h-full grid-cols-5">
        {items.map((item) => {
          const content = (
            <>
              <span className="relative">
                <ShellIcon id={item.icon} className="h-5 w-5" />
                {item.Badge !== undefined && (
                  <span className="absolute -right-3 -top-2 [&>span]:ml-0">
                    <item.Badge org={org} />
                  </span>
                )}
              </span>
              <span>{item.label}</span>
            </>
          );
          return (
            <li key={item.id} className="min-w-0">
              {item.current === undefined ? (
                <NavLink className={ITEM} to={item.to} end data-testid={`shell.bottom.${item.id}`}>
                  {content}
                </NavLink>
              ) : (
                <Link
                  className={ITEM}
                  to={item.to}
                  aria-current={item.current ? 'page' : undefined}
                  data-testid={`shell.bottom.${item.id}`}
                >
                  {content}
                </Link>
              )}
            </li>
          );
        })}
        <li className="min-w-0">
          <button
            type="button"
            className={`${ITEM} relative w-full`}
            aria-haspopup="dialog"
            aria-expanded={more}
            aria-current={moreCurrent ? 'page' : undefined}
            onClick={() => setMore(true)}
            data-testid="shell.bottom.more"
            data-unread={dot ? 'yes' : 'no'}
          >
            {/* no dot on More (the design has none): the counts stand in the sheet, a screen reader hears it here */}
            <ShellIcon id="more" className="h-5 w-5" />
            <span>{t('shell.more')}</span>
            {dot && <span className="sr-only">{t('shell.more.unread')}</span>}
          </button>
        </li>
      </ul>
      {/* outside the bar's stacking context, so the modal sheet covers toasts too */}
      {more && <MoreNav entries={entries} org={org} onClose={() => setMore(false)} />}
    </nav>
  );
}
