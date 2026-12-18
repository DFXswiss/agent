// A tab bar whose active tab is the `tab` search parameter (`?tab=sessions`), so a tab is a link that survives a reload
// and the back button; the first tab is the default. A caller may name the tab it shows instead (`activeId`): the task
// page does so when an address asks for the terminal of a task of another agent program, which opens the chat
// (ADR-1027; carried over from #431). Used by the task page and the session detail.
import { type RefObject, useEffect, useRef, useState } from 'react';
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

/** The cue of a tab bar that is wider than its place (06-web.md section 12.3a: a tab is never cut without a sign): the
 *  edge where more tabs lie fades out over 48 px, so a cut tab reads as "more this way"; the bar scrolls sideways. */
export const SCROLL_CUE =
  'data-[more=end]:[mask-image:linear-gradient(90deg,#000_calc(100%-48px),transparent)] ' +
  'data-[more=start]:[mask-image:linear-gradient(90deg,transparent,#000_48px)] ' +
  'data-[more=both]:[mask-image:linear-gradient(90deg,transparent,#000_48px,#000_calc(100%-48px),transparent)]';

/** Where a scrolling bar has more tabs than it shows: `start`, `end`, `both` or nothing. The current tab is scrolled
 *  into view whenever it changes (`current`), so it is never the cut one. Read again on scroll and when the bar's size
 *  changes. */
export function useScrollCue(
  bar: RefObject<HTMLElement | null>,
  current: string,
): 'start' | 'end' | 'both' | undefined {
  const [more, setMore] = useState<'start' | 'end' | 'both' | undefined>(undefined);
  useEffect(() => {
    const node = bar.current;
    if (node === null) return undefined;
    const read = () => {
      const start = node.scrollLeft > 1;
      const end = node.scrollLeft + node.clientWidth < node.scrollWidth - 1;
      setMore(start && end ? 'both' : start ? 'start' : end ? 'end' : undefined);
    };
    const current = node.querySelector<HTMLElement>('[aria-current="page"]');
    if (current !== null && typeof current.scrollIntoView === 'function')
      current.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    read();
    node.addEventListener('scroll', read, { passive: true });
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(read) : null;
    observer?.observe(node);
    return () => {
      node.removeEventListener('scroll', read);
      observer?.disconnect();
    };
  }, [bar, current]);
  return more;
}

export function Tabs({
  tabs,
  label,
  testId,
  tone = 'light',
  activeId,
  className = '',
}: {
  readonly tabs: readonly TabLink[];
  readonly label: string;
  readonly testId: string;
  readonly tone?: keyof typeof TONES;
  /** The tab the page shows when it is not the one the address names (absent: the address decides). */
  readonly activeId?: string;
  /** Further classes of the bar (the task page lets it span its whole column). */
  readonly className?: string;
}) {
  const location = useLocation();
  const active = activeId ?? activeTab(location.search, tabs);
  const look = TONES[tone];
  const bar = useRef<HTMLElement>(null);
  const more = useScrollCue(bar, active);
  return (
    <nav
      ref={bar}
      aria-label={label}
      className={`${look.bar} ${SCROLL_CUE} ${className}`}
      data-more={more}
      data-testid={testId}
    >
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
