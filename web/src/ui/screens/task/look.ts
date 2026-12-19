// The look of the task page and the session page in the DFX Work design (06-web.md section 12.3a; the prototype's
// `pages/task.js`): class strings only, so the parts of both pages draw a card, its head, a fact and a button alike.
// Cards have a radius of 12 px and a 1 px line without shadow; buttons and rows a radius of 8 px; spacing is 8, 16, 24
// and 32 px; counts are mono and quiet. Every colour is a class the theme tokens take over (`theme/tokens.ts`).

import { PAGE as APP_PAGE } from '../../calm/Page';

/**
 * The page frame of the task page and the session page: the one page container of the app (`ui/calm/Page.tsx`, the
 * whole content column with the inset of every page, no maximum width), which is here also the size container of its
 * content: the two columns of the tab "Details" switch at 1100 px of content, as the prototype's `@container
 * task-content (min-width: 1100px)` does (`COLUMNS`).
 */
export const PAGE = `${APP_PAGE} [container-type:inline-size]`;

/** The two columns of the tab "Details" from 1100 px of content (the page's container, `PAGE`): 2 : 1, the right one at
 *  least 280 px; one column below. */
export const COLUMNS =
  'grid min-w-0 grid-cols-1 items-start gap-6 [@container_(min-width:1100px)]:grid-cols-[minmax(0,2fr)_minmax(280px,1fr)]';

/** A card: the surface with its line, radius 12 px, no shadow. The task page and the session page draw their cards with
 *  the shared `calm/Card.tsx`; `CARD`, `CARD_HEAD`, `CARD_TITLE`, `COUNT` and `TOOLS` stay for the pages of other areas
 *  that still build their cards from these classes. */
export const CARD = 'flex min-w-0 flex-col rounded-xl border border-gray-200 bg-white';

/** The head of a card: its title, a count and its tools on the right (16 px inset). */
export const CARD_HEAD = 'flex min-h-10 min-w-0 flex-wrap items-center gap-2 px-4 pt-4 pb-4';

/** The title of a card. */
export const CARD_TITLE = 'min-w-0 text-lg font-bold tracking-tight text-gray-900 [overflow-wrap:anywhere]';

/** The count beside a card's title: mono and quiet. */
export const COUNT = 'font-mono text-xs font-normal text-gray-500';

/** The tools of a card's head, on the right. */
export const TOOLS = 'ml-auto flex flex-wrap items-center gap-2';

/** The body of a card below its head (16 px inset, no top padding: the head has it). */
export const CARD_BODY = 'flex min-w-0 flex-col gap-4 px-4 pb-4';

/** The frame of a capped card table whose rows are a `WindowedList` (the design's `scroll` table, as `capped` of
 *  `calm/ResponsiveTable.tsx` draws it for a bounded table): from `md` the rows scroll in at most 480 px, by mouse and
 *  keyboard (the frame is focusable), under a head that is `sticky` at its top; below `md` the page scrolls as a whole.
 *  Its lower corners keep the card's radius. `CAPPED` reaches the card's edges from inside its body (`CARD_BODY`). */
export const CAPPED_FRAME = 'min-w-0 rounded-b-xl md:max-h-[480px] md:overflow-y-auto';
export const CAPPED = `-mx-4 -mb-4 ${CAPPED_FRAME}`;

/** A part of a card with a title of its own (the model, the handling and the monitor in the card "Agent"): a hairline
 *  above every part but the first. */
export const PART = 'flex min-w-0 flex-col gap-2 border-t border-gray-200 pt-4 first:border-t-0 first:pt-0';

/** The head of a part: its title and its quiet actions. */
export const PART_HEAD = 'flex min-h-8 min-w-0 flex-wrap items-center gap-2';

/** The title of a part. */
export const PART_TITLE = 'min-w-0 text-sm font-semibold text-gray-900';

/** The body of a part. */
export const PART_BODY = 'flex min-w-0 flex-col gap-4';

/** A list of facts: label above value, two columns from a small screen. */
export const FACTS = 'grid min-w-0 grid-cols-1 gap-x-6 gap-y-4 sm:grid-cols-2';

/** The label of a fact. */
export const FACT_LABEL = 'text-xs text-gray-500';

/** The value of a fact. */
export const FACT_VALUE = 'min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere]';

/** A secondary button: the surface with a line, radius 8 px. */
export const BUTTON =
  'inline-flex min-h-11 items-center justify-center rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50 disabled:opacity-50';

/** The primary button: the one solid blue of the theme under white text. */
export const PRIMARY =
  'inline-flex min-h-11 items-center justify-center rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-50';

/** A quiet action in a card's head ("Edit", "Add label"): no line, the secondary text, 44 px on a phone. */
export const QUIET =
  'inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg px-2 text-xs font-medium text-gray-600 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 md:min-h-8';

/** A link in the text colour of the theme's accent, underlined only on hover. */
export const LINK = 'inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline';
