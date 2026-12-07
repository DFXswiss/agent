// Bottom navigation below `md` (06-web.md section 12.1): Home, Orchestrator (ADR-320), Tasks, Notifications and More,
// reachable with the thumb. Tasks opens the task overview of the active org (all readable workgroups, KOR-32), the
// first page of the category "Tasks" (ADR-642), and is current on each of its pages. More opens a sheet with every
// other item of the main navigation (the top level of the navigation tree, `useMenuLinks`: AI subscriptions, Community,
// Organization, Monitoring, …; a category current on each of its pages), the settings and the security page; an
// item's badge shows there and as a dot on More. Shown only with an active org (signed in).
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { type NavEntry, navEntries } from '../nav';
import { useAppEnv } from '../shell/context';
import { NavBadge, useMenuLinks } from '../shell/Nav';
import { Sheet } from './Sheet';

/** Items of the bar itself (the category "Tasks" is the bar's Tasks); the rest of the main navigation goes to "More". */
export const BAR_IDS = ['home', 'orchestrator', 'work'];

const ITEM =
  'flex min-h-14 min-w-11 flex-col items-center justify-center px-1 text-xs text-gray-600 ' +
  'aria-[current=page]:font-semibold aria-[current=page]:text-blue-700';

function More({ entries, org, onClose }: { entries: readonly NavEntry[]; org: string; onClose: () => void }) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  // an item of the main navigation is current on every page of it, a category on each of its pages (`MenuLink.current`,
  // ADR-642 section 2), as in the desktop navigation; the settings on each page of the account
  const links = [
    ...useMenuLinks(entries, org)
      .filter((link) => !BAR_IDS.includes(link.id))
      .map(({ id, to, label, count, current }) => ({ id, to, label, count, current })),
    {
      id: 'settings',
      to: '/settings',
      label: t('shell.settings'),
      count: 0,
      current: pathname === '/settings' || pathname.startsWith('/settings/'),
    },
    { id: 'security', to: '/security', label: t('security.nav'), count: 0, current: pathname === '/security' },
  ];
  return (
    <Sheet title={t('shell.more.title')} testId="shell.more" onClose={onClose}>
      <ul className="flex flex-col">
        {links.map((link) => (
          <li key={link.id}>
            <Link
              className="flex min-h-11 items-center border-b border-gray-100 px-2 aria-[current=page]:font-semibold"
              to={link.to}
              aria-current={link.current ? 'page' : undefined}
              onClick={onClose}
              data-testid={`shell.more.${link.id}`}
            >
              {link.label}
              <NavBadge count={link.count} testId={`shell.more.${link.id}.badge`} />
            </Link>
          </li>
        ))}
      </ul>
      <button
        type="button"
        className="min-h-11 rounded border border-gray-300 px-4"
        onClick={onClose}
        data-testid="shell.more.close"
      >
        {t('shell.more.close')}
      </button>
    </Sheet>
  );
}

export function BottomNav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const [more, setMore] = useState(false);
  const links = useMenuLinks(entries, org);
  if (org === null) return null;
  const dot = links.some((link) => !BAR_IDS.includes(link.id) && link.count > 0);
  const base = `/o/${encodeURIComponent(org)}`;
  // the badge of a bar entry comes from its discovered entry (Home's count of decisions, KOR-39)
  const badge = (id: string) => entries.find((entry) => entry.id === id)?.Badge;
  // the bar's Tasks is the category "Tasks": current on each of its pages, as the category in the desktop navigation
  const work = links.some((link) => link.id === 'work' && link.current);
  const items = [
    { id: 'home', to: base, label: t('home.nav'), Badge: badge('home') },
    { id: 'orchestrator', to: '/orchestrator', label: t('orchestratornav.nav') },
    { id: 'tasks', to: `${base}/tasks`, label: t('shell.tasks'), current: work },
    { id: 'notifications', to: '/notifications', label: t('shell.notifications') },
  ];
  return (
    <nav
      aria-label={t('shell.bottom.label')}
      className="fixed inset-x-0 bottom-0 z-20 border-t border-gray-200 bg-white md:hidden"
      data-testid="shell.bottom"
    >
      <ul className="flex justify-around">
        {items.map((item) => {
          const label = (
            <span className="flex items-center">
              {item.label}
              {item.Badge !== undefined && <item.Badge org={org} />}
            </span>
          );
          return (
            <li key={item.id} className="flex-1">
              {item.current === undefined ? (
                <NavLink className={ITEM} to={item.to} end data-testid={`shell.bottom.${item.id}`}>
                  {label}
                </NavLink>
              ) : (
                <Link
                  className={ITEM}
                  to={item.to}
                  aria-current={item.current ? 'page' : undefined}
                  data-testid={`shell.bottom.${item.id}`}
                >
                  {label}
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
            onClick={() => setMore(true)}
            data-testid="shell.bottom.more"
          >
            {t('shell.more')}
            {dot && (
              <>
                <span
                  aria-hidden="true"
                  className="absolute right-1/4 top-2 h-2 w-2 rounded-full bg-red-700"
                  data-testid="shell.bottom.more.dot"
                />
                <span className="sr-only">{t('shell.more.unread')}</span>
              </>
            )}
          </button>
        </li>
      </ul>
      {/* outside the bar's stacking context, so the modal sheet covers toasts too */}
      {more && createPortal(<More entries={entries} org={org} onClose={() => setMore(false)} />, document.body)}
    </nav>
  );
}
