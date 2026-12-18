// U-WEB-ui-nav-rail (06-web.md sections 12.1 and 12.3a): from `md` to `lg` the main navigation is a narrow icon rail at
// the left that never wraps – one column, each entry its icon in a row of the design's 36 px with the label as its
// accessible name (visually hidden) and as its tooltip, the badges on the icon's corner, the current page marked – and
// from `lg` the same column is the full sidebar with the labels, in the design's sidebar with the brand and the person. The geometry at 861, 960, 1099 and 1280 px is checked by
// `e2e/shell.spec.ts`.
import { cleanup, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { setSession } from '../../src/core/store/slices/me';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { I18nProvider } from '../../src/ui/i18n';
import type { NavEntry } from '../../src/ui/nav';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { appStandIn } from './app-stand-in';

const ME = '0190f000-0000-7000-8000-0000000000e1';

/** A badge component of an entry, built like Home's count of decisions (KOR-39, `AttentionBadge`): the number for
 *  the eye, a phrase for screen readers. */
function Decisions({ org }: { readonly org: string }) {
  return (
    <span className="ml-1" data-testid="decisions" data-org={org}>
      <span aria-hidden="true">7</span>
      <span className="sr-only">7 waiting</span>
    </span>
  );
}

/** Home with its badge component, the category "Tasks", Community with a count, the category "Monitoring" with two
 *  counted pages. */
const ENTRIES: NavEntry[] = [
  { id: 'home', order: 10, to: '/o/:org', labelKey: 'home.nav', Badge: Decisions },
  { id: 'tasks', order: 15, to: '/o/:org/tasks', labelKey: 'shell.page.tasks', category: 'work' },
  { id: 'pulls', order: 16, to: '/o/:org/pulls', labelKey: 'shell.page.pulls', category: 'work' },
  { id: 'community', order: 40, to: '/community', labelKey: 'community.nav', badge: () => 3 },
  { id: 'monitoring', order: 60, to: '/o/:org/monitoring', labelKey: 'shell.page.monitoring', category: 'watch' },
  { id: 'audit', order: 61, to: '/o/:org/audit', labelKey: 'shell.page.audit', category: 'watch', badge: () => 120 },
];

function rail(path: string, options: { org?: string | null; entries?: NavEntry[] } = {}) {
  const store = createStore();
  setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
  setPhase(store, 'unlocked');
  const org = options.org === undefined ? 'o1' : options.org;
  if (org !== null) setActiveOrg(store, org);
  const element = <Nav entries={options.entries ?? ENTRIES} />;
  const router = createMemoryRouter(
    [
      { path: '/x', element },
      { path: '/o/:org', element },
      { path: '/o/:org/*', element },
    ],
    { initialEntries: [path] },
  );
  render(
    <AppEnvProvider value={{ app: appStandIn({ store }), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return screen.getByTestId('shell.nav');
}

describe('the icon rail between md and lg', () => {
  it('renders every entry as an icon link with its label as accessible name and tooltip', () => {
    const nav = rail('/o/o1/tasks');
    const links = within(nav).getAllByRole('link');
    expect(links.map((link) => link.dataset.testid)).toEqual([
      'shell.nav.home',
      'shell.nav.work',
      'shell.nav.community',
      'shell.nav.watch',
    ]);
    const label = (id: string) => screen.getByTestId(`shell.nav.${id}.label`).textContent;
    expect(['home', 'work', 'community', 'watch'].map(label)).toEqual([
      'Home',
      'Tasks',
      'Community',
      'Monitoring and audit',
    ]);
    for (const link of links) {
      const id = link.dataset.testid!.slice('shell.nav.'.length);
      // the icon of the entry, the label hidden visually only in the rail and shown again from `lg`
      expect(within(link).getByTestId(`shell.icon.${id}`)).toHaveAttribute('aria-hidden', 'true');
      expect(within(link).getByTestId(`shell.nav.${id}.label`)).toHaveClass('sr-only', 'lg:not-sr-only');
      expect(link).toHaveAttribute('title', label(id));
      // the name is exactly the label: a badge's number never joins it
      expect(link).toHaveAccessibleName(label(id)!);
      // and the link's own text is exactly its label: a badge's number is visible text, which a link named by
      // `aria-labelledby` must carry in its name (WCAG 2.5.3, axe `label-content-name-mismatch`), so the badges lie
      // in a layer over the link, never in it
      expect(link).toHaveTextContent(new RegExp(`^${label(id)}$`));
      expect(within(link).queryByTestId(`shell.nav.${id}.badges`)).toBeNull();
      // the design's 36 px row, centred in the rail, the full row from `lg`
      expect(link).toHaveClass('h-9', 'min-w-9', 'justify-center', 'lg:justify-start', 'lg:px-4');
    }
  });

  it('keeps the badges on the corner of the icon, from `lg` after the label', () => {
    rail('/o/o1/tasks');
    const community = screen.getByTestId('shell.nav.community.badges');
    // anchored to a slot of the icon's size and place, not to the whole link; from `lg` the wrapper dissolves
    const anchor = screen.getByTestId('shell.nav.community.anchor');
    expect(anchor).toHaveClass('relative', 'inline-flex', 'lg:contents');
    expect(community.parentElement).toBe(anchor);
    expect(within(anchor).getByTestId('shell.nav.community.slot')).toHaveClass(
      'h-[18px]',
      'w-[18px]',
      'lg:h-4',
      'lg:w-4',
      'shrink-0',
    );
    expect(screen.getByTestId('shell.nav.community')).not.toHaveClass('relative');
    // the slot's layer repeats the link's row over it, without taking a pointer, as a sibling of the link in its item
    const link = screen.getByTestId('shell.nav.community');
    const overlay = screen.getByTestId('shell.nav.community.overlay');
    expect(overlay.parentElement).toBe(link.parentElement);
    expect(link.parentElement).toHaveClass('relative');
    expect(overlay).toHaveClass('pointer-events-none', 'absolute', 'inset-0', 'lg:px-4');
    const row = ['flex', 'h-9', 'min-w-9', 'items-center', 'justify-center', 'gap-4', 'lg:justify-start'];
    expect(link).toHaveClass(...row);
    expect(overlay).toHaveClass(...row);
    expect(within(overlay).getByTestId('shell.nav.community.anchor')).toBe(anchor);
    expect(community).toHaveClass('absolute', '-top-2', 'left-3', 'lg:static', 'lg:order-last', 'lg:ml-auto');
    // the number for the eye only, its phrase as the link's description
    const badge = within(community).getByTestId('shell.nav.community.badge');
    expect(badge).toHaveTextContent(/^3$/);
    expect(badge).toHaveAttribute('aria-hidden', 'true');
    // the design's quiet count: monospace, tertiary, left out on the rail
    expect(badge).toHaveClass('font-mono', 'text-gray-500', 'hidden', 'lg:inline');
    expect(badge).not.toHaveClass('bg-red-700');
    expect(screen.getByTestId('shell.nav.community')).toHaveAccessibleName('Community');
    expect(screen.getByTestId('shell.nav.community')).toHaveAccessibleDescription('3 new');
    // a category shows the sum of its pages' counts, capped at 99+ for the eye, the full count for screen readers
    expect(screen.getByTestId('shell.nav.watch.badge')).toHaveTextContent(/^99\+$/);
    expect(screen.getByTestId('shell.nav.watch')).toHaveAccessibleName('Monitoring and audit');
    expect(screen.getByTestId('shell.nav.watch')).toHaveAccessibleDescription('120 new');
    // the badge component of an entry sits in the same corner, without its own margin in the rail; its phrase is the
    // description as well
    const home = screen.getByTestId('shell.nav.home.badges');
    expect(home).toHaveClass('max-lg:[&>span]:ml-0');
    expect(within(home).getByTestId('decisions')).toHaveAttribute('data-org', 'o1');
    expect(screen.getByTestId('shell.nav.home')).toHaveAccessibleName('Home');
    expect(screen.getByTestId('shell.nav.home')).toHaveAccessibleDescription('7 waiting');
    expect(screen.queryByTestId('shell.nav.home.badge')).toBeNull();
    // without a badge the description is empty: the tooltip does not repeat the name as a description
    expect(screen.queryByTestId('shell.nav.work.badge')).toBeNull();
    expect(screen.getByTestId('shell.nav.work')).toHaveAttribute('title', 'Tasks');
    // its description points at the empty badge container (jsdom's accname library then falls back to `title`,
    // Chromium and Playwright do not: `e2e/shell.spec.ts` checks the empty description in the browser)
    const work = screen.getByTestId('shell.nav.work');
    const empty = screen.getByTestId('shell.nav.work.badges');
    expect(work).toHaveAttribute('aria-describedby', empty.id);
    expect(empty).toBeEmptyDOMElement();
  });

  it('describes nothing and renders no badge component while no organization is active', () => {
    const nav = rail('/x', { org: null });
    // the entries that need an org are left out; Community's count still describes it
    expect(
      within(nav)
        .getAllByRole('link')
        .map((link) => link.dataset.testid),
    ).toEqual(['shell.nav.community']);
    expect(screen.getByTestId('shell.nav.community')).toHaveAccessibleDescription('3 new');
    // an entry with a badge component but no org: neither the component nor a description
    cleanup();
    rail('/x', {
      org: null,
      entries: [{ id: 'lone', order: 1, to: '/x', labelKey: 'community.nav', Badge: Decisions }],
    });
    expect(screen.queryByTestId('decisions')).toBeNull();
    expect(screen.getByTestId('shell.nav.lone.badges')).toBeEmptyDOMElement();
    expect(screen.getByTestId('shell.nav.lone')).toHaveAccessibleName('Community');
  });

  it('marks the current page', () => {
    rail('/o/o1/audit');
    expect(screen.getByTestId('shell.nav.watch')).toHaveAttribute('aria-current', 'page');
    for (const id of ['home', 'work', 'community']) {
      expect(screen.getByTestId(`shell.nav.${id}`)).not.toHaveAttribute('aria-current');
    }
  });

  it('is one column that never wraps, and from `lg` the full sidebar as before', () => {
    const nav = rail('/o/o1');
    // the design's sidebar: the whole height, in view while the page scrolls, the brand above the navigation and the
    // person below it
    const side = screen.getByTestId('shell.sidebar');
    expect(side).toHaveClass('sticky', 'top-0', 'hidden', 'md:flex', 'h-screen', 'flex-col', 'border-r', 'bg-white');
    expect(side.firstElementChild).toBe(screen.getByTestId('shell.brand'));
    expect(side.lastElementChild).toBe(screen.getByTestId('shell.sidebar.person'));
    expect(screen.getByTestId('shell.brand.text')).toHaveClass('hidden', 'lg:inline');
    expect(nav).toHaveClass('flex', 'flex-1', 'overflow-y-auto', 'p-2', 'lg:px-4');
    expect(nav).not.toHaveClass('border-b', 'col-span-2');
    const list = within(nav).getByRole('list');
    expect(list).toHaveClass('flex', 'flex-col', 'gap-2', 'lg:gap-0');
    expect(list).not.toHaveClass('flex-wrap');
    expect(screen.getByTestId('shell.nav.home')).toHaveClass(
      'rounded',
      'font-medium',
      'aria-[current=page]:bg-blue-50',
      'aria-[current=page]:text-blue-800',
    );
    // the workgroups of the active org stay in the full sidebar only
    expect(nav.lastElementChild).toHaveClass('hidden', 'lg:block');
    expect(nav.lastElementChild).not.toBe(list);
  });
});
