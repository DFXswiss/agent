// Bottom navigation below `md` (06-web.md section 12.1): Home, Orchestrator (ADR-320), Tasks, Notifications and More,
// reachable with the thumb. Tasks opens the task overview of the active org (all readable workgroups, KOR-32), the
// first page of the category "Tasks" (ADR-642), and is current on each of its pages. More opens a sheet with every
// other item of the main navigation (the top level of the navigation tree, `useMenuLinks`: AI subscriptions, Community,
// Organization, Monitoring, Platform for the platform roles, …; a category current on each of its pages) and the
// security page; the settings are the account entry of the header on every width (ADR-765). An item's badge shows there
// and as a dot on More. Shown only with an active org (signed in).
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

const ITEM =
  'flex min-h-14 min-w-11 flex-col items-center justify-center gap-0.5 px-1 text-center text-xs leading-tight text-gray-600 ' +
  'aria-[current=page]:font-semibold aria-[current=page]:text-blue-700';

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
      className="fixed inset-x-0 bottom-0 z-20 border-t border-gray-200 bg-white md:hidden"
      data-testid="shell.bottom"
    >
      <ul className="flex justify-around">
        {items.map((item) => {
          const content = (
            <>
              <span className="relative">
                <ShellIcon id={item.icon} className="h-6 w-6" />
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
            <li key={item.id} className="flex-1">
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
        <li className="flex-1">
          <button
            type="button"
            className={`${ITEM} relative w-full`}
            aria-haspopup="dialog"
            aria-expanded={more}
            aria-current={moreCurrent ? 'page' : undefined}
            onClick={() => setMore(true)}
            data-testid="shell.bottom.more"
          >
            <span className="relative">
              <ShellIcon id="more" className="h-6 w-6" />
              {dot && (
                <span
                  aria-hidden="true"
                  className="absolute -right-1 -top-1 h-2 w-2 rounded-full bg-red-700"
                  data-testid="shell.bottom.more.dot"
                />
              )}
            </span>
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
