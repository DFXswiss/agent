// The one page container of the app (06-web.md section 12.3a, "Page width"): every page of a signed-in person's work
// takes the whole content column beside the navigation with the same inset - 16 px below `md`, 24 px from `md`, 32 px
// beside the full sidebar from `lg` - and no maximum width, so its content starts at the same place on every page. The
// blocks of a page stand 16 px apart below `md` and 24 px from `md`. `PAGE` is the class of a page's `<main>`, `Page`
// the element itself; `PageHead` is the design's head of a page: the 26 px bold heading at the left, its tools or its
// primary action at the right, wrapping below the heading where the row is too narrow, 16 px above the first block;
// a link among the tools has its label centred in its box like a button. The magnifier of a filter card (`filter`)
// stands at the end of the heading's line, before the tools, and makes the head higher at no width (`FILTER_LINE`).
// The entry flow, the public offers and the error pages keep their own narrow column (06-web.md section 12.3a).
import type { ReactNode } from 'react';

/** The classes of a page's `<main>` (module comment). */
export const PAGE = 'flex w-full min-w-0 flex-col gap-4 p-4 md:gap-6 md:p-6 md:pb-8 lg:px-8';

/** The classes of a page's heading: 26 px bold with tight tracking. */
export const PAGE_TITLE = 'min-w-0 text-[26px] font-bold leading-8 tracking-tight [overflow-wrap:anywhere]';

const TOOLS =
  'flex min-w-0 max-w-full flex-wrap items-center gap-2 [&>a]:inline-flex [&>a]:items-center [&>a]:justify-center';

/** The heading with the magnifier at the right end of its line. Below `md` the classes `filter-head` and
 *  `filter-head-tools` (`src/index.css`) keep the tools on the line they have without the button, and
 *  `filter-head-lead` keeps the target of the heading's (i) clear of it. */
const FILTER_LINE = 'flex min-w-0 max-w-full grow items-center md:gap-4';

export interface PageHeadProps {
  /** The heading of the page (its `<h1>`). */
  readonly title: ReactNode;
  /** The tools or the primary action at the right of the heading. */
  readonly tools?: ReactNode;
  /** The (i) of the heading (`calm/Info.tsx`), beside it: what the page's introduction would explain. */
  readonly info?: ReactNode;
  /** The button that opens the page's filter card (`FilterToggle` of `calm/FilterCard.tsx`); the last of `tools` is then
   *  a quiet one with 16 px of padding, which gives way where the line is too short (`src/index.css`). */
  readonly filter?: ReactNode;
  readonly testId?: string;
}

export function PageHead({ title, tools, info, filter, testId = 'calm.page.head' }: PageHeadProps) {
  const marker = (name: string) => (filter === undefined ? '' : ` ${name}`);
  const heading = (
    <h1 className={info === undefined ? `${PAGE_TITLE} mr-auto` : PAGE_TITLE} data-testid={`${testId}.title`}>
      {title}
    </h1>
  );
  const lead =
    info === undefined ? (
      heading
    ) : (
      <div className={`mr-auto flex min-w-0 items-center gap-x-1${marker('filter-head-lead')}`}>
        {heading}
        {info}
      </div>
    );
  return (
    // the head is 16 px above the first block, as the design's head; the page's gap is 24 px from `md`
    <header
      className={`flex min-w-0 flex-wrap items-center gap-4 md:-mb-2${marker('filter-head')}`}
      data-testid={testId}
    >
      {filter === undefined ? (
        lead
      ) : (
        <div className={FILTER_LINE}>
          {lead}
          {filter}
        </div>
      )}
      {tools !== undefined && (
        // a link styled as a button (`Back to the tasks`, `All pull requests`) is a flex box here, so its label stands
        // in the middle of its touch height like a button's, not at its top
        <div className={`${TOOLS}${marker('filter-head-tools')}`} data-testid={`${testId}.tools`}>
          {tools}
        </div>
      )}
    </header>
  );
}

export interface PageProps {
  /** The head of the page (`PageHead`); a page with a head of its own puts it into `children`. */
  readonly head?: ReactNode;
  readonly children: ReactNode;
  /** Further classes of the page (`min-h-full` of a page whose last block fills the column). */
  readonly className?: string;
  readonly testId?: string;
  /** Further `data-*` attributes of the page. */
  readonly data?: Readonly<Record<`data-${string}`, string>>;
  /** The page is a full list of its own, which may be long (the Tasks page of the DFX Work design): it carries the
   *  marker of a full-list page the calm-page guard reads, as `FullListPage` does (`e2e/volume/calm.ts`). */
  readonly fullList?: boolean;
}

export function Page({ head, children, className, testId, data, fullList = false }: PageProps) {
  return (
    <main
      className={className === undefined ? PAGE : `${PAGE} ${className}`}
      data-testid={testId}
      {...(fullList && { 'data-calm-page': 'full-list' })}
      {...data}
    >
      {head}
      {children}
    </main>
  );
}
