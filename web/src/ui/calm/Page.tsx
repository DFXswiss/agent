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

/** The heading with the magnifier at its right. Below `md` the 44 px of the button are taken from space that is empty
 *  anyway, so the tools wrap at exactly the width at which they wrap without it: 16 px are the gap before the tools,
 *  28 px the free end of the last tool (`HEAD_LAST_TOOL`), by which the tools reach over their box. */
const FILTER_LINE = 'flex min-w-0 max-w-full grow items-center max-md:-mr-4 md:gap-4';

/** For the last tool of a head with a filter card, a quiet one with 16 px of padding: below `md` its padding is 4 px
 *  and the 24 px it saves stand behind it, so it is as wide as before and its last 28 px are empty. */
export const HEAD_LAST_TOOL = 'max-md:mr-6 max-md:px-1';

export interface PageHeadProps {
  /** The heading of the page (its `<h1>`). */
  readonly title: ReactNode;
  /** The tools or the primary action at the right of the heading. */
  readonly tools?: ReactNode;
  /** The (i) of the heading (`calm/Info.tsx`), beside it: what the page's introduction would explain. */
  readonly info?: ReactNode;
  /** The button that opens the page's filter card (`FilterToggle` of `calm/FilterCard.tsx`); the last of `tools` then
   *  carries `HEAD_LAST_TOOL`. */
  readonly filter?: ReactNode;
  readonly testId?: string;
}

export function PageHead({ title, tools, info, filter, testId = 'calm.page.head' }: PageHeadProps) {
  const heading = (
    <h1 className={info === undefined ? `${PAGE_TITLE} mr-auto` : PAGE_TITLE} data-testid={`${testId}.title`}>
      {title}
    </h1>
  );
  const lead =
    info === undefined ? (
      heading
    ) : (
      <div className="mr-auto flex min-w-0 items-center gap-x-1">
        {heading}
        {info}
      </div>
    );
  return (
    // the head is 16 px above the first block, as the design's head; the page's gap is 24 px from `md`
    <header className="flex min-w-0 flex-wrap items-center gap-4 md:-mb-2" data-testid={testId}>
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
        <div className={`${TOOLS}${filter === undefined ? '' : ' max-md:-mr-7'}`} data-testid={`${testId}.tools`}>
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
