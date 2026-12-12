// Navigation built from the discovered entries (`screens/<area>/nav.ts`, ADR-027 section 4): `:org` is filled with
// the active org; entries that need an org are hidden while none is active. Layout of 06-web.md section 12.1: below
// `md` the bottom navigation (`ui/responsive/BottomNav.tsx`) replaces it; from `md` to `lg` it is a narrow icon rail at
// the left, one column that never wraps: each entry is its icon in a 44 px target, the label stays the link's
// accessible name (visually hidden) and is its tooltip (`title`, as the account entry of the header), and a badge sits
// on the icon's corner; from `lg` the same column is the full left sidebar with the labels, the entries first (Home and
// Tasks on top, KOR-32) and the workgroups of the active org below them. The main navigation is the top level of the navigation tree (ADR-642): the entries without a category
// and each category of the menu once (`menuItems`), which leads to its first visible page and is the current item on
// every page of it; the pages of a category are its sub-navigation (`CategoryNav.tsx`). An entry is marked as the
// current page only on its own path (Home is not current on every org page), an entry with `nested` also on the pages
// below it. Entries may hide themselves or show a badge (`NavEntry.hidden`/`badge`, e.g. the community's unread
// count); a category shows the sum of its pages' badges.
import type { ComponentType } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { badgeText, isCurrent, menuItems, type NavEntry, navEntries, useNavState } from '../nav';
import { SidebarWorkgroups } from '../responsive/Workgroups';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';
import { ShellIcon } from './icons';

/** The link target of an entry for `org`, or null if it needs an org and there is none. */
export function navTarget(entry: NavEntry, org: string | null): string | null {
  if (!entry.to.includes(':org')) return entry.to;
  return org === null ? null : entry.to.replace(':org', encodeURIComponent(org));
}

/** One link of the main navigation. */
export interface MenuLink {
  readonly id: string;
  readonly to: string;
  readonly label: string;
  readonly current: boolean;
  readonly count: number;
  readonly Badge?: ComponentType<{ readonly org: string }>;
}

/** The links of the main navigation for the active org and the current path (module comment). */
export function useMenuLinks(entries: readonly NavEntry[], org: string | null): MenuLink[] {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { pathname } = useLocation();
  const { visible, badges } = useNavState(entries, app.store);
  return menuItems(visible).flatMap((item): MenuLink[] => {
    if (item.kind === 'entry') {
      const to = navTarget(item.entry, org);
      if (to === null) return [];
      const { entry } = item;
      return [
        {
          id: entry.id,
          to,
          label: t(entry.labelKey),
          current: isCurrent(entry, pathname),
          count: badges.get(entry.id)!,
          ...(entry.Badge !== undefined && { Badge: entry.Badge }),
        },
      ];
    }
    const reachable = item.pages.filter((page) => navTarget(page, org) !== null);
    if (reachable.length === 0) return [];
    return [
      {
        id: item.id,
        to: navTarget(reachable[0]!, org)!,
        label: t(item.category.labelKey),
        current: item.pages.some((page) => isCurrent(page, pathname)),
        count: item.pages.reduce((sum, page) => sum + badges.get(page.id)!, 0),
      },
    ];
  });
}

export function Nav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const links = useMenuLinks(entries, org);
  if (links.length === 0) return null;
  return (
    <nav
      aria-label={t('shell.nav.label')}
      className="hidden border-gray-200 bg-white md:block md:p-2 lg:col-span-1 lg:col-start-1 lg:row-start-2 lg:overflow-y-auto lg:border-r"
      data-testid="shell.nav"
    >
      <ul className="flex flex-col gap-1 lg:px-2">
        {links.map((link) => (
          <li key={link.id}>
            <Link
              className="relative flex min-h-11 min-w-11 items-center justify-center gap-3 rounded font-medium text-gray-600 hover:bg-gray-50 hover:text-gray-900 aria-[current=page]:bg-blue-50 aria-[current=page]:text-blue-800 lg:justify-start lg:px-3"
              to={link.to}
              title={link.label}
              aria-current={link.current ? 'page' : undefined}
              data-testid={`shell.nav.${link.id}`}
            >
              <ShellIcon id={link.id} />
              <span className="sr-only lg:not-sr-only" data-testid={`shell.nav.${link.id}.label`}>
                {link.label}
              </span>
              <span
                className="absolute right-0.5 top-0.5 flex items-center max-lg:[&>span]:ml-0 lg:static lg:ml-auto"
                data-testid={`shell.nav.${link.id}.badges`}
              >
                <NavBadge count={link.count} testId={`shell.nav.${link.id}.badge`} />
                {link.Badge !== undefined && org !== null && <link.Badge org={org} />}
              </span>
            </Link>
          </li>
        ))}
      </ul>
      <div className="hidden lg:mt-4 lg:block">{org !== null && <SidebarWorkgroups org={org} />}</div>
    </nav>
  );
}

/** The badge of a navigation entry (nothing at 0). */
export function NavBadge({ count, testId }: { readonly count: number; readonly testId: string }) {
  const text = badgeText(count);
  if (text === null) return null;
  return (
    <span
      className="ml-auto min-w-5 rounded-full bg-red-700 px-1.5 text-center font-mono text-[11px] leading-[18px] text-white"
      data-testid={testId}
    >
      {text}
    </span>
  );
}
