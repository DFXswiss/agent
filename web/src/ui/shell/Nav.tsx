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
// count); a category shows the sum of its pages' badges.
//
// The column is the design's sidebar (06-web.md section 12.3a): the brand at its top (on the rail the logo alone), the
// entries as rows of 36 px with a 16 px icon (18 px on the rail) and 16 px between icon and label, the current row on
// the accent's surface in the accent's text, the workgroups below their sentence-case group label, and at its foot the
// person (`SidebarPerson`): the initials, from `lg` the own name and the active organization and a chevron, leading to
// the account. It stays in view while the page scrolls. A count of an entry (the community's unread messages) is the
// design's quiet count, monospace in the tertiary colour, left out on the rail; an entry's own badge (Home's decisions)
// keeps its look.
import { type ComponentType, lazy, Suspense, useId } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { workManagementOn } from '../../core/work/features';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { badgeText, inCategory, isCurrent, menuItems, type NavEntry, navEntries, useNavState } from '../nav';
import { SidebarWorkgroups } from '../responsive/Workgroups';
import { useI18n } from '../i18n';
import { useStore } from '../hooks/useStore';
import { Brand } from './Brand';
import { useAppEnv } from './context';
import { ShellIcon } from './icons';
import { Avatar, usePerson } from './person';

export { initials } from './person';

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
        current: item.pages.some((page) => isCurrent(page, pathname)) || inCategory(item.category, pathname),
        count: item.pages.reduce((sum, page) => sum + badges.get(page.id)!, 0),
        ...(Badge !== undefined && { Badge }),
      },
    ];
  });
}

/** The row of an entry: 36 px, the icon centred on the rail, from `lg` the row with its label (16 px inset, 16 px
 *  between icon and label); the link and the layer of its badges share it, so a badge lies exactly where it would inside
 *  the link. */
const ROW = 'flex h-9 min-w-9 items-center justify-center gap-4 lg:justify-start lg:px-4';
/** The entry's icon: 18 px on the rail, 16 px beside its label from `lg`. */
const ICON = 'h-[18px] w-[18px] lg:h-4 lg:w-4';

/** The sidebar from `md` (module comment): the brand, the navigation and the person, in view while the page scrolls. */
export function Nav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const links = useMenuLinks(entries, org);
  const ids = useId();
  return (
    <aside
      className="sticky top-0 hidden h-screen min-h-0 flex-col border-r border-gray-200 bg-white md:flex"
      data-testid="shell.sidebar"
    >
      <Brand
        className="flex min-w-0 shrink-0 items-center justify-center gap-4 pb-4 pt-6 [&_.dfx-logo]:h-[14px] [&_.dfx-logo]:w-11 lg:justify-start lg:px-6 lg:[&_.dfx-logo]:h-[22px] lg:[&_.dfx-logo]:w-[70px]"
        // "Agent" as the design's brand word: 18 px bold, tight, at the body's line height of 1.45
        textClassName="hidden whitespace-nowrap text-lg font-bold leading-[1.45] tracking-tight lg:inline"
      />
      {links.length > 0 && (
        <nav
          aria-label={t('shell.nav.label')}
          className="flex min-h-0 flex-1 flex-col overflow-y-auto p-2 lg:px-4"
          data-testid="shell.nav"
        >
          <ul className="flex flex-col gap-2 lg:gap-0">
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
                    <ShellIcon id={link.id} className={ICON} />
                    <span
                      id={label}
                      className="sr-only lg:not-sr-only lg:truncate"
                      data-testid={`shell.nav.${link.id}.label`}
                    >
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
                      <span className={`${ICON} shrink-0`} data-testid={`shell.nav.${link.id}.slot`} />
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
          <div className="hidden lg:block">
            {org !== null && <SidebarWorkgroups org={org} />}
            {org !== null && <TopicsSlot org={org} />}
          </div>
        </nav>
      )}
      <SidebarPerson />
    </aside>
  );
}

/** The topics of work management below the workgroups (ADR-906 section 10; WM-18): loaded on first use and only while
 *  the hub has work management on, so the first load carries none of it; off, nothing renders and nothing is read. A
 *  chunk that cannot be loaded leaves the place empty, never the sidebar broken. */
const SidebarTopics = lazy(() => import('../work/SidebarTopics'));

function TopicsSlot({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  if (!on) return null;
  return (
    <ChunkBoundary fallback={null}>
      <Suspense fallback={null}>
        <SidebarTopics org={org} />
      </Suspense>
    </ChunkBoundary>
  );
}

/** The person at the foot of the sidebar (the design's profile row): the initials in a circle, from `lg` the own name
 *  and the active organization beside them and a chevron; it leads to the account (`/settings`), current there. On the
 *  icon rail only the initials stay, the name is the tooltip. */
function SidebarPerson() {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const person = usePerson();
  const shown = person.name === '' ? t('shell.settings') : person.name;
  return (
    <div className="mt-auto shrink-0 border-t border-gray-200 p-2 lg:px-4" data-testid="shell.sidebar.person">
      <Link
        to="/settings"
        className="flex min-h-11 min-w-11 items-center justify-center gap-2 rounded p-2 text-sm text-gray-600 hover:bg-gray-50 aria-[current=page]:bg-blue-50 lg:min-h-14 lg:justify-start"
        title={shown}
        aria-current={pathname === '/settings' ? 'page' : undefined}
        data-testid="shell.sidebar.person.link"
      >
        <Avatar name={person.name} testId="shell.sidebar.person.initials" />
        <span className="sr-only min-w-0 flex-1 lg:not-sr-only lg:grid">
          <b className="truncate font-semibold text-gray-900">{shown}</b>
          {person.orgName !== null && (
            <span className="truncate text-xs text-gray-600" data-testid="shell.sidebar.person.org">
              {person.orgName}
            </span>
          )}
        </span>
        <ShellIcon id="chevron" className="hidden h-4 w-4 shrink-0 lg:block" />
      </Link>
    </div>
  );
}

/** The count of a navigation entry (nothing at 0): the design's quiet count for the eye - monospace, 11 px, the
 *  tertiary colour; left out on the icon rail (`rail`) -, a phrase for screen readers at every width. */
export function NavBadge({
  count,
  testId,
  rail = true,
}: {
  readonly count: number;
  readonly testId: string;
  /** Hidden below `lg`, where the sidebar is the icon rail (the More sheet shows it at every width: `false`). */
  readonly rail?: boolean;
}) {
  const { t } = useI18n();
  const text = badgeText(count);
  if (text === null) return null;
  return (
    <>
      <span
        aria-hidden="true"
        className={`ml-auto font-mono text-[11px] leading-4 text-gray-500${rail ? ' hidden lg:inline' : ''}`}
        data-testid={testId}
      >
        {text}
      </span>
      <span className="sr-only">{t('shell.nav.badge', { count })}</span>
    </>
  );
}
