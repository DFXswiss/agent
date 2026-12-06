// Bottom navigation below 768 px (06-web.md section 12.1): Home, Orchestrator (ADR-320), Tasks, Notifications and
// More, each a 20 px icon above a 12 px label. Tasks opens the task overview of the active org (all readable
// workgroups, KOR-32). More opens a sheet with every other discovered navigation entry (ADR-027 section 4), the
// footer header controls, settings and the security page; an entry's badge shows there and as a dot on More.
// Shown only with an active org (signed in).
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { NavLink, useLocation } from 'react-router-dom';
import { selectUnread } from '../../core/store/slices/notifications';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { type NavEntry, navEntries, useNavState } from '../nav';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { useAppEnv } from '../shell/context';
import { BellIcon, MoreIcon, NavIcon } from '../shell/icons';
import { NavBadge, navTarget } from '../shell/Nav';
import { Sheet } from './Sheet';

/** Entries of the bar itself; the rest of the discovered entries go to "More". */
export const BAR_IDS = ['home', 'orchestrator', 'tasks'];

const BAR_ICONS: Readonly<Record<string, string>> = {
  home: 'home',
  orchestrator: 'orchestrator',
  tasks: 'check-square',
};

function More({
  entries,
  items,
  org,
  onClose,
}: {
  entries: readonly NavEntry[];
  items: readonly HeaderItem[];
  org: string;
  onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { visible, badges } = useNavState(entries, app.store);
  const links = [
    ...visible
      .filter((entry) => !BAR_IDS.includes(entry.id))
      .map((entry) => ({
        id: entry.id,
        to: navTarget(entry, org)!,
        label: t(entry.labelKey),
        end: entry.nested !== true,
      })),
    { id: 'security', to: '/security', label: t('security.nav'), end: true },
  ];
  return (
    <Sheet title={t('shell.more.title')} testId="shell.more" onClose={onClose}>
      <ul className="dw-more-list">
        {links.map((link) => (
          <li key={link.id}>
            <NavLink
              className="dw-more-link"
              to={link.to}
              end={link.end}
              onClick={onClose}
              data-testid={link.id === 'settings' ? 'shell.settings' : `shell.more.${link.id}`}
            >
              <span data-testid={link.id === 'settings' ? 'shell.more.settings' : undefined}>{link.label}</span>
              <NavBadge count={badges.get(link.id) ?? 0} testId={`shell.more.${link.id}.badge`} />
            </NavLink>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] pb-3">
        {items
          .filter((item) => item.slot === 'footer' && item.id !== 'credentials' && item.id !== 'joined')
          .map(({ id, Component }) => (
            <div key={id} data-testid={`shell.more.header.${id}`}>
              <Component />
            </div>
          ))}
      </div>
      <button type="button" className="dw-btn dw-btn-ghost min-h-11" onClick={onClose} data-testid="shell.more.close">
        {t('shell.more.close')}
      </button>
    </Sheet>
  );
}

export function BottomNav({
  entries = navEntries(),
  header = headerItems(),
}: {
  readonly entries?: readonly NavEntry[];
  readonly header?: readonly HeaderItem[];
}) {
  const location = useLocation();
  return <BottomNavContent key={location.key} entries={entries} header={header} />;
}

function BottomNavContent({
  entries,
  header,
}: {
  readonly entries: readonly NavEntry[];
  readonly header: readonly HeaderItem[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const unread = useStore(selectUnread, app.store);
  const [more, setMore] = useState(false);
  const { visible, badges } = useNavState(entries, app.store);
  if (org === null) return null;
  const dot = visible.some((entry) => !BAR_IDS.includes(entry.id) && badges.get(entry.id)! > 0);
  const base = `/o/${encodeURIComponent(org)}`;
  // the badge of a bar entry comes from its discovered entry (Home's count of decisions, KOR-39)
  const badge = (id: string) => entries.find((entry) => entry.id === id)?.Badge;
  const items = [
    { id: 'home', to: base, label: t('home.nav'), end: true, Badge: badge('home') },
    { id: 'orchestrator', to: '/orchestrator', label: t('orchestratornav.nav'), end: true },
    { id: 'tasks', to: `${base}/tasks`, label: t('shell.tasks'), end: true },
    { id: 'notifications', to: '/notifications', label: t('shell.notifications'), end: true },
  ];
  return (
    <nav aria-label={t('shell.bottom.label')} className="dw-bottom" data-testid="shell.bottom">
      <ul>
        {items.map((item) => (
          <li key={item.id}>
            <NavLink className="dw-bottom-item" to={item.to} end={item.end} data-testid={`shell.bottom.${item.id}`}>
              {item.id === 'notifications' ? <BellIcon /> : <NavIcon name={BAR_ICONS[item.id]} />}
              <span className="dw-bottom-label">{item.label}</span>
              {item.Badge !== undefined && (
                <>
                  {' '}
                  <item.Badge org={org} />
                </>
              )}
              {item.id === 'notifications' && (
                <NavBadge
                  count={unread}
                  testId="shell.bottom.notifications.badge"
                  description={t('notifications.badge.unread', { count: unread > 99 ? '99+' : unread })}
                />
              )}
            </NavLink>
          </li>
        ))}
        <li>
          <button
            type="button"
            className="dw-bottom-item"
            aria-haspopup="dialog"
            aria-expanded={more}
            onClick={() => setMore(true)}
            data-testid="shell.bottom.more"
          >
            <MoreIcon />
            <span className="dw-bottom-label">{t('shell.more')}</span>
            {dot && (
              <>
                <span
                  aria-hidden="true"
                  className="absolute right-1/4 top-2 h-2 w-2 rounded-full bg-[var(--primary)]"
                  data-testid="shell.bottom.more.dot"
                />
                <span className="sr-only">{t('shell.more.unread')}</span>
              </>
            )}
          </button>
        </li>
      </ul>
      {/* outside the bar's stacking context, so the modal sheet covers toasts too */}
      {more &&
        createPortal(<More entries={entries} items={header} org={org} onClose={() => setMore(false)} />, document.body)}
    </nav>
  );
}
