// Navigation built from the discovered entries (`screens/<area>/nav.ts`, ADR-027 section 4): `:org` is filled with
// the active org; entries that need an org are hidden while none is active. Layout of 06-web.md section 12.1: below
// `md` the bottom navigation (`ui/responsive/BottomNav.tsx`) replaces it; from `md` to `lg` it is a narrow icon rail at
// the left, one column that never wraps: each entry is its icon in a 44 px target, the label (visually hidden) is the
// link's accessible name, exactly, and its tooltip (`title`, as the account entry of the header), and a badge sits on
// the icon's top-right corner, its phrase for screen readers the link's description (the badges lie in a layer over the
// link, not in it, so their visible number never contradicts the name: WCAG 2.5.3); from `lg` the same column is the full left sidebar with the labels, the entries first (Home and
// Tasks on top, KOR-32) and the workgroups of the active org below them. The main navigation is the top level of the navigation tree (ADR-642): the entries without a category
// and each category of the menu once (`menuItems`), which leads to its first visible page and is the current item on
// every page of it; the pages of a category are its sub-navigation (`CategoryNav.tsx`). An entry is marked as the
// current page only on its own path (Home is not current on every org page), an entry with `nested` also on the pages
// below it. Entries may hide themselves or show a badge (`NavEntry.hidden`/`badge`, e.g. the community's unread
// count); a category shows the sum of its pages' badges. At the foot of the column stands the person (the design's
// profile row, `SidebarPerson`): the initials, from `lg` the own name and the active organization, leading to the account.
import { type ComponentType, useId } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { orgEntry } from '../../core/store/slices/orgs';
import { badgeText, isCurrent, menuItems, type NavEntry, navEntries, useNavState } from '../nav';
import { SidebarWorkgroups } from '../responsive/Workgroups';
import { useDirectory } from '../screens/tasks/hooks';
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
    // a page's own badge stands on its category, as its count does (the decisions waiting for the user on "Tasks"
    // while the start page of net free is on, ADR-1189)
    const Badge = item.pages.find((page) => page.Badge !== undefined)?.Badge;
    return [
      {
        id: item.id,
        to: navTarget(reachable[0]!, org)!,
        label: t(item.category.labelKey),
        current: item.pages.some((page) => isCurrent(page, pathname)),
        count: item.pages.reduce((sum, page) => sum + badges.get(page.id)!, 0),
        ...(Badge !== undefined && { Badge }),
      },
    ];
  });
}

/** The row of an entry: a 44 px target with the icon centred in the rail, the full row from `lg`; the link and the layer
 *  of its badges share it, so a badge lies exactly where it would inside the link. */
const ROW = 'flex min-h-11 min-w-11 items-center justify-center gap-4 lg:justify-start lg:px-4';

export function Nav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const links = useMenuLinks(entries, org);
  const ids = useId();
  if (links.length === 0) return null;
  return (
    <nav
      aria-label={t('shell.nav.label')}
      className="hidden border-gray-200 bg-white md:flex md:h-full md:flex-col md:p-2 lg:col-span-1 lg:col-start-1 lg:row-start-2 lg:overflow-y-auto lg:border-r"
      data-testid="shell.nav"
    >
      <ul className="flex flex-col gap-1 lg:px-2">
        {links.map((link) => {
          const label = `${ids}-${link.id}-label`;
          // the badges' phrases are the description; empty without a badge, so the tooltip (`title`) never becomes a
          // second description that repeats the name
          const badges = `${ids}-${link.id}-badges`;
          return (
            <li key={link.id} className="relative">
              <Link
                className={`${ROW} rounded font-medium text-gray-600 hover:text-gray-900 aria-[current=page]:bg-blue-50 aria-[current=page]:text-blue-800`}
                to={link.to}
                title={link.label}
                aria-labelledby={label}
                aria-describedby={badges}
                aria-current={link.current ? 'page' : undefined}
                data-testid={`shell.nav.${link.id}`}
              >
                <ShellIcon id={link.id} />
                <span id={label} className="sr-only lg:not-sr-only" data-testid={`shell.nav.${link.id}.label`}>
                  {link.label}
                </span>
              </Link>
              {/* the badges lie over the link, not in it: a badge's number is visible text, and visible text inside a
                  link named by `aria-labelledby` must be part of its name (WCAG 2.5.3, axe
                  `label-content-name-mismatch`), while the name is the label, exactly. The layer repeats the link's row
                  without taking a pointer: below `lg` the badges sit on the top-right corner of a slot of the icon's
                  size and place; from `lg` the anchor dissolves and the badges stand at the row's end, after the label */}
              <span
                className={`${ROW} pointer-events-none absolute inset-0`}
                data-testid={`shell.nav.${link.id}.overlay`}
              >
                <span className="relative inline-flex lg:contents" data-testid={`shell.nav.${link.id}.anchor`}>
                  <span className="h-5 w-5 shrink-0" data-testid={`shell.nav.${link.id}.slot`} />
                  <span
                    id={badges}
                    className="absolute -top-2 left-3 flex items-center max-lg:[&>span]:ml-0 lg:static lg:order-last lg:ml-auto"
                    data-testid={`shell.nav.${link.id}.badges`}
                  >
                    <NavBadge count={link.count} testId={`shell.nav.${link.id}.badge`} />
                    {link.Badge !== undefined && org !== null && <link.Badge org={org} />}
                  </span>
                </span>
              </span>
            </li>
          );
        })}
      </ul>
      <div className="hidden lg:block">{org !== null && <SidebarWorkgroups org={org} />}</div>
      <SidebarPerson org={org} />
    </nav>
  );
}

/** The initials of a name: the first letter of its first two words, upper case ('' without a name). */
export function initials(name: string): string {
  return name
    .trim()
    .split(/\s+/)
    .filter((word) => word !== '')
    .slice(0, 2)
    .map((word) => [...word][0]!.toUpperCase())
    .join('');
}

/** The person at the foot of the sidebar (the design's profile row): the initials in a circle, from `lg` the own name
 *  and the active organization beside them and a chevron; it leads to the account (`/settings`), current there. On the
 *  icon rail only the initials stay, the name is the tooltip. */
function SidebarPerson({ org }: { readonly org: string | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { pathname } = useLocation();
  const verified = useStore((state) => org !== null && orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org ?? '', verified);
  // the newest verified own name in the active organization (as `selectOwnName`), '' until it is read
  const name = org === null || app.userId === null ? '' : (directory.ownNames.get(app.userId) ?? '');
  const shown = name === '' ? t('shell.settings') : name;
  return (
    <div
      className="mt-auto border-t border-gray-200 pt-2 lg:-mx-2 lg:-mb-2 lg:px-4 lg:pb-2"
      data-testid="shell.sidebar.person"
    >
      <Link
        to="/settings"
        className="flex min-h-11 min-w-11 items-center justify-center gap-2 rounded p-2 hover:bg-gray-50 aria-[current=page]:bg-blue-50 lg:min-h-14 lg:justify-start"
        title={shown}
        aria-current={pathname === '/settings' ? 'page' : undefined}
        data-testid="shell.sidebar.person.link"
      >
        <span
          className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-100 text-xs font-semibold text-gray-900"
          aria-hidden="true"
          data-testid="shell.sidebar.person.initials"
        >
          {initials(name)}
        </span>
        <span className="sr-only min-w-0 flex-1 lg:not-sr-only lg:grid">
          <b className="truncate font-semibold text-gray-900">{shown}</b>
          {org !== null && directory.orgName !== null && (
            <span className="truncate text-xs text-gray-600" data-testid="shell.sidebar.person.org">
              {directory.orgName}
            </span>
          )}
        </span>
        <ShellIcon id="chevron" className="hidden h-4 w-4 shrink-0 text-gray-500 lg:block" />
      </Link>
    </div>
  );
}

/** The badge of a navigation entry (nothing at 0): the number for the eye, a phrase for screen readers (as
 *  `AttentionBadge` of `screens/home/Badge.tsx`). */
export function NavBadge({ count, testId }: { readonly count: number; readonly testId: string }) {
  const { t } = useI18n();
  const text = badgeText(count);
  if (text === null) return null;
  return (
    <>
      <span
        aria-hidden="true"
        className="ml-auto min-w-5 rounded-full bg-red-700 px-2 text-center font-mono text-[11px] leading-[18px] text-white"
        data-testid={testId}
      >
        {text}
      </span>
      <span className="sr-only">{t('shell.nav.badge', { count })}</span>
    </>
  );
}
