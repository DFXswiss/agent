// A tab bar whose active tab is the `tab` search parameter (`?tab=sessions`), so a tab is a link that survives a reload
// and the back button; the first tab is the default. A caller may name the tab it shows instead (`activeId`): the task
// page does so when an address asks for the terminal of a task of another agent program, which opens the chat
// (ADR-1027; carried over from #431). Used by the task page and the session detail.
import { Link, useLocation } from 'react-router-dom';

export interface TabLink {
  readonly id: string;
  readonly label: string;
}

/** The active tab: the `tab` parameter when it names one of `tabs`, else the first. */
export function activeTab(search: string, tabs: readonly TabLink[]): string {
  const wanted = new URLSearchParams(search).get('tab');
  return tabs.find((tab) => tab.id === wanted)?.id ?? tabs[0]!.id;
}

/** The look of a tab bar: on a light page, or slim on the dark page of "Claude Code" (KONZEPT E-43). The light one is
 *  also the look of the sub-navigation of a category (`shell/CategoryNav.tsx`). */
export const TONES = {
  // the design's sub-navigation: 16 px inset per tab, medium weight, the current tab in the text colour on a 2 px line
  light: {
    bar: 'flex gap-1 overflow-x-auto border-b border-gray-200 [scrollbar-width:none]',
    // never narrower than its label: with many tabs the bar scrolls sideways (a touch target stays 44 px wide)
    tab: 'flex min-h-11 min-w-11 shrink-0 items-center justify-center whitespace-nowrap border-b-2 px-4 font-medium',
    active: 'border-blue-700 text-gray-900',
    other: 'border-transparent text-gray-600 hover:text-gray-900',
  },
  dark: {
    bar: 'flex gap-1 overflow-x-auto',
    tab: 'flex min-h-11 min-w-11 shrink-0 items-center justify-center whitespace-nowrap px-2',
    active: 'text-white',
    other: 'text-gray-400 hover:text-gray-200',
  },
} as const;

export function Tabs({
  tabs,
  label,
  testId,
  tone = 'light',
  activeId,
}: {
  readonly tabs: readonly TabLink[];
  readonly label: string;
  readonly testId: string;
  readonly tone?: keyof typeof TONES;
  /** The tab the page shows when it is not the one the address names (absent: the address decides). */
  readonly activeId?: string;
}) {
  const location = useLocation();
  const active = activeId ?? activeTab(location.search, tabs);
  const look = TONES[tone];
  return (
    <nav aria-label={label} className={look.bar} data-testid={testId}>
      {tabs.map((tab, index) => (
        <Link
          key={tab.id}
          to={{ pathname: location.pathname, search: index === 0 ? '' : `?tab=${tab.id}` }}
          aria-current={tab.id === active ? 'page' : undefined}
          className={`${look.tab} ${tab.id === active ? look.active : look.other}`}
          data-testid={`${testId}.${tab.id}`}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
