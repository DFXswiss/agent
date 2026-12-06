// Desktop shell sidebar from 861 px (06-web.md section 12.1): logo and "Agent", one flat list in registry order,
// then workgroups, then utilities, the person, the organization line and the connection. The bell and the settings
// gear live in the white band, not here. From 861 px to 1100 px the same tree is the icon rail (CSS only).
import { Link } from 'react-router-dom';
import { selectOwnName } from '../../core/org/members';
import { orgEntry } from '../../core/store/slices/orgs';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { navEntries, type NavEntry, useNavState } from '../nav';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { SidebarWorkgroups } from '../responsive/Workgroups';
import { useDirectory } from '../screens/tasks/hooks';
import { APP_START } from '../screens/login/StartRedirect';
import { useConnectionStatus } from './ConnectionBanner';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';
import { OrgSwitcher } from './header/org-switcher';
import { navTarget, rowEntries, ShellNavLink } from './Nav';

function SideLinks({ entries, org }: { readonly entries: readonly NavEntry[]; readonly org: string | null }) {
  const { app } = useAppEnv();
  const { visible, badges } = useNavState(entries, app.store);
  const links = rowEntries(visible).flatMap((entry) => {
    const to = navTarget(entry, org);
    return to === null ? [] : [{ entry, to }];
  });
  return (
    <ul>
      {links.map(({ entry, to }) => (
        <li key={entry.id}>
          <ShellNavLink entry={entry} to={to} count={badges.get(entry.id)!} className="dw-nav-link" />
        </li>
      ))}
    </ul>
  );
}

function ConnectionState({ kind, text }: { readonly kind: string; readonly text: string }) {
  if (kind === 'live') {
    return (
      <span className="dw-sync" data-kind="live" data-testid="shell.sidebar.connection.live">
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="8" cy="8" r="6" fill="none" stroke="var(--ok)" strokeWidth="1.5" />
          <path
            d="M5.6 8.1l1.7 1.7 3.1-3.3"
            fill="none"
            stroke="var(--ok)"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
        <span>{text}</span>
      </span>
    );
  }
  return (
    <div className="dw-sync" data-kind={kind} data-testid={`shell.sidebar.connection.${kind}`}>
      <i aria-hidden="true" />
      <span>{text}</span>
    </div>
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
  const footer = items.filter((item) => item.slot === 'footer');
  const utilities = footer.filter((item) => item.id !== 'org-switcher');
  const showOrg = footer.some((item) => item.id === 'org-switcher');
  const initials =
    name
      .trim()
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0])
      .join('')
      .toUpperCase() || '?';
  return (
    <aside className="dw-side" data-testid="shell.sidebar">
      <div className="dw-brand">
        <Link className="dw-brand-link" to={APP_START} data-testid="shell.brand">
          <DfxLogo label={t('shell.logo.alt')} />
          <span className="dw-brand-name">{t('shell.brand')}</span>
        </Link>
      </div>
      <nav aria-label={t('shell.nav.label')} data-testid="shell.nav">
        <SideLinks entries={entries} org={org} />
        {org !== null && <SidebarWorkgroups org={org} />}
      </nav>
      <div className="dw-who">
        <div className="dw-utilities" data-testid="shell.sidebar.utilities">
          {utilities.map(({ id, Component }) => (
            <Component key={id} />
          ))}
        </div>
        <div className="dw-person" data-testid="shell.sidebar.person">
          <span className="dw-avatar" aria-hidden="true">
            {initials}
          </span>
          <b>{name}</b>
        </div>
        {showOrg && <OrgSwitcher line />}
        {text !== null && <ConnectionState kind={state.kind} text={text} />}
      </div>
    </aside>
  );
}
