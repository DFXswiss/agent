// Navigation built from the discovered entries (`screens/<area>/nav.ts`, ADR-027 section 4): `:org` is filled with
// the active org; entries that need an org are hidden while none is active. Layout of 06-web.md section 12.1: below
// `md` the bottom navigation (`ui/responsive/BottomNav.tsx`) replaces it; from `md` to `lg` it is a row under the
// header, while the sidebar owns navigation from `lg`, with Home and Tasks first and the active org's workgroups
// below them. An entry is marked as the current page only on its own path (Home is not current on every org page), an
// entry with `nested` also on the pages below it ("Subscriptions" on its sub-page "Who used how much").
// Entries may hide themselves or show a badge (`NavEntry.hidden`/`badge`, e.g. the community's unread count).
import { NavLink } from 'react-router-dom';
import { badgeText, type NavEntry, navEntries, useNavState } from '../nav';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';

/** The link target of an entry for `org`, or null if it needs an org and there is none. */
export function navTarget(entry: NavEntry, org: string | null): string | null {
  if (!entry.to.includes(':org')) return entry.to;
  return org === null ? null : entry.to.replace(':org', encodeURIComponent(org));
}

export function Nav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const { visible, badges } = useNavState(entries, app.store);
  const links = visible.flatMap((entry) => {
    const to = navTarget(entry, org);
    const testIds =
      entry.id === 'settings'
        ? { anchor: 'shell.settings', title: 'shell.nav.settings' }
        : { anchor: `shell.nav.${entry.id}`, title: undefined };
    return to === null
      ? []
      : [{ id: entry.id, to, label: t(entry.labelKey), Badge: entry.Badge, end: entry.nested !== true, testIds }];
  });
  if (links.length === 0) return null;
  return (
    <nav
      aria-label={t('shell.nav.label')}
      className="hidden overflow-x-auto border-b border-[var(--border)] bg-[var(--surface)] md:block lg:hidden"
      data-testid="shell.nav"
    >
      <ul className="flex min-w-max gap-1 px-4">
        {links.map((link) => (
          <li key={link.id}>
            <NavLink
              className="flex min-h-11 min-w-11 items-center rounded px-2 text-sm font-medium text-[var(--text-secondary)] hover:bg-[var(--primary-soft)] hover:text-[var(--primary)] aria-[current=page]:bg-[var(--primary-soft)] aria-[current=page]:text-[var(--primary)]"
              to={link.to}
              end={link.end}
              data-testid={link.testIds.anchor}
            >
              <span data-testid={link.testIds.title}>{link.label}</span>
              <NavBadge count={badges.get(link.id)!} testId={`shell.nav.${link.id}.badge`} />
              {link.Badge !== undefined && org !== null && <link.Badge org={org} />}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** The badge of a navigation entry (nothing at 0). */
export function NavBadge({ count, testId }: { readonly count: number; readonly testId: string }) {
  const text = badgeText(count);
  if (text === null) return null;
  return (
    <span className="dw-count" data-testid={testId}>
      {text}
    </span>
  );
}
