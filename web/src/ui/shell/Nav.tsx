// Navigation built from the discovered entries (`screens/<area>/nav.ts`, ADR-027 section 4): `:org` is filled with
// the active org; entries that need an org are hidden while none is active. Layout of 06-web.md section 12.1: below
// 768 px the bottom navigation (`ui/responsive/BottomNav.tsx`) replaces it; from 768 px to 860 px it is a scrolling
// row under the header; from 861 px the sidebar owns navigation. Settings is the gear in the top band, not a row
// link. An entry is marked as the current page only on its own path (Home is not current on every org page), an
// entry with `nested` also on the pages below it ("Subscriptions" on its sub-page "Who used how much").
// Entries may hide themselves or show a badge (`NavEntry.hidden`/`badge`, e.g. the community's unread count).
import { lazy, type MouseEventHandler, Suspense } from 'react';
import { NavLink } from 'react-router-dom';
import { badgeText, type NavEntry, navEntries, useNavState } from '../nav';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { useAppEnv } from './context';

const NavIcon = lazy(() => import('./icons').then((module) => ({ default: module.NavIcon })));

function NavigationIcon({ name }: { readonly name: string | undefined }) {
  return (
    <ChunkBoundary fallback={null}>
      <Suspense fallback={null}>
        <NavIcon name={name} />
      </Suspense>
    </ChunkBoundary>
  );
}

/** The link target of an entry for `org`, or null if it needs an org and there is none. */
export function navTarget(entry: NavEntry, org: string | null): string | null {
  if (!entry.to.includes(':org')) return entry.to;
  return org === null ? null : entry.to.replace(':org', encodeURIComponent(org));
}

export function ShellNavLink({
  entry,
  to,
  count,
  className,
  onClick,
}: {
  readonly entry: NavEntry;
  readonly to: string;
  readonly count: number;
  readonly className: string;
  readonly onClick?: MouseEventHandler<HTMLAnchorElement>;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const label = t(entry.labelKey);
  return (
    <NavLink
      className={className}
      to={to}
      end={entry.nested !== true}
      title={label}
      onClick={onClick}
      data-testid={`shell.nav.${entry.id}`}
    >
      <NavigationIcon name={entry.icon} />
      <span className="dw-nav-label">{label}</span>
      <NavBadge count={count} testId={`shell.nav.${entry.id}.badge`} />
      {entry.Badge !== undefined && org !== null && (
        <>
          {' '}
          <entry.Badge org={org} />
        </>
      )}
    </NavLink>
  );
}

/** Settings is the gear, not a link in this row. */
export function rowEntries(entries: readonly NavEntry[]): NavEntry[] {
  return entries.filter((entry) => entry.id !== 'settings');
}

export function Nav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const { visible, badges } = useNavState(entries, app.store);
  const links = rowEntries(visible).flatMap((entry) => {
    const to = navTarget(entry, org);
    return to === null ? [] : [{ entry, to }];
  });
  if (links.length === 0) return null;
  return (
    <nav aria-label={t('shell.nav.label')} className="dw-nav-row" data-testid="shell.nav">
      <ul>
        {links.map(({ entry, to }) => (
          <li key={entry.id}>
            <ShellNavLink entry={entry} to={to} count={badges.get(entry.id)!} className="dw-nav-link" />
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** The badge of a navigation entry (nothing at 0). */
export function NavBadge({
  count,
  testId,
  description,
}: {
  readonly count: number;
  readonly testId: string;
  readonly description?: string;
}) {
  const text = badgeText(count);
  if (text === null) return null;
  return (
    <>
      {' '}
      <span className="dw-count" data-testid={testId}>
        <span aria-hidden={description === undefined ? undefined : 'true'}>{text}</span>
        {description !== undefined && <span className="sr-only">{description}</span>}
      </span>
    </>
  );
}
