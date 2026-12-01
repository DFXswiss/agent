// Desktop shell sidebar (06-web.md section 12.1): brand and bell, grouped navigation and workgroups, then the
// remaining header controls, the signed-in person, organization switcher and live-channel state.
import { Link, NavLink } from 'react-router-dom';
import logo from '../../assets/dfx-logo.svg';
import { selectOwnName } from '../../core/org/members';
import { orgEntry } from '../../core/store/slices/orgs';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { navEntries, type NavEntry, useNavState } from '../nav';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { SidebarWorkgroups } from '../responsive/Workgroups';
import { useDirectory } from '../screens/tasks/hooks';
import { useConnectionStatus } from './ConnectionBanner';
import { useAppEnv } from './context';
import { NavBadge, navTarget } from './Nav';

function SideLinks({ entries, org }: { readonly entries: readonly NavEntry[]; readonly org: string | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { visible, badges } = useNavState(entries, app.store);
  return (
    <ul>
      {visible.flatMap((entry) => {
        const to = navTarget(entry, org);
        if (to === null) return [];
        return [
          <li key={entry.id}>
            <NavLink
              className="dw-nav-link"
              to={to}
              end
              data-testid={entry.id === 'settings' ? 'shell.settings' : `shell.nav.${entry.id}`}
            >
              <span data-testid={entry.id === 'settings' ? 'shell.nav.settings' : undefined}>{t(entry.labelKey)}</span>
              <NavBadge count={badges.get(entry.id)!} testId={`shell.nav.${entry.id}.badge`} />
              {entry.Badge !== undefined && org !== null && <entry.Badge org={org} />}
            </NavLink>
          </li>,
        ];
      })}
    </ul>
  );
}

export function Sidebar({
  entries = navEntries(),
  items = headerItems(),
}: {
  readonly entries?: readonly NavEntry[];
  readonly items?: readonly HeaderItem[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  // Names come from member profiles. Pull them once the org log is verified, as the org switcher does; until then
  // the footer keeps the `?` fallback.
  const verified = useStore((state) => org !== null && orgEntry(state.orgs, org).log !== null, app.store);
  useDirectory(org ?? '', verified);
  const name = useStore((state) => selectOwnName(org, state.me.userId)(state), app.store);
  const { state, text } = useConnectionStatus();
  const work = entries.filter((entry) => entry.group === 'work');
  const organization = entries.filter((entry) => entry.group === 'org');
  const brand = items.filter((item) => item.slot === 'brand');
  const footer = items.filter((item) => item.slot === 'footer');
  const orgSwitcher = footer.find((item) => item.id === 'org-switcher');
  const utilities = footer.filter((item) => item.id !== 'org-switcher');
  const initials =
    name
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0])
      .join('')
      .toUpperCase() || '?';
  const connectionText = text ?? t('shell.connecting');
  const connectionKind = state.kind === 'none' ? 'connecting' : state.kind;
  return (
    <aside className="dw-side" data-testid="shell.sidebar">
      <div className="dw-brand">
        <Link className="flex min-h-11 items-center gap-3" to="/" data-testid="shell.brand">
          <img src={logo} alt={t('shell.logo.alt')} />
          <span>{t('shell.brand')}</span>
        </Link>
        <div className="ml-auto flex items-center">
          {brand.map(({ id, Component }) => (
            <Component key={id} />
          ))}
        </div>
      </div>
      <nav aria-label={t('shell.nav.label')} className="flex-1 overflow-y-auto" data-testid="shell.nav">
        <section aria-labelledby="sidebar-work">
          <h2 id="sidebar-work" className="dw-group">
            {t('shell.sidebar.work')}
          </h2>
          <SideLinks entries={work} org={org} />
        </section>
        {org !== null && <SidebarWorkgroups org={org} />}
        <section aria-labelledby="sidebar-organization">
          <h2 id="sidebar-organization" className="dw-group">
            {t('shell.sidebar.org')}
          </h2>
          <SideLinks entries={organization} org={org} />
        </section>
      </nav>
      <div className="dw-who">
        <div className="flex flex-wrap items-center gap-2" data-testid="shell.sidebar.utilities">
          {utilities.map(({ id, Component }) => (
            <Component key={id} />
          ))}
        </div>
        <div className="flex items-center gap-3" data-testid="shell.sidebar.person">
          <span className="dw-avatar dw-avatar-sm" aria-hidden="true">
            {initials}
          </span>
          <span className="min-w-0 flex-1 truncate font-semibold">{name}</span>
        </div>
        {orgSwitcher !== undefined && <orgSwitcher.Component />}
        <div className="dw-sync" data-kind={connectionKind} data-testid={`shell.sidebar.connection.${connectionKind}`}>
          <i aria-hidden="true" />
          <span>{connectionText}</span>
        </div>
      </div>
    </aside>
  );
}
