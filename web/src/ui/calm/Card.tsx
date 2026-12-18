// A card of the DFX Work design (06-web.md section 12.3a, "Cards"): radius 12, a 1 px line, the surface, no shadow.
// Its head holds the card's title (one `<h2>`, never a repetition of the page's heading), the number of its rows in the
// quiet monospace and its tools at the right; the body follows without an inset of its own, so a table inside it
// (`ResponsiveTable` without `card`) reaches the card's edges. A card without a title has no head. Neither this frame
// nor `ResponsiveTable`'s own `card` clips, so the menu of a last row opens past the lower edge in both.
import type { ReactNode } from 'react';

/** The frame of a card. It clips nothing, so the menu of a row (`RowMenu`) opens past the card's lower edge. */
export const CARD = 'min-w-0 rounded-lg border border-gray-200 bg-white';

/** The inset of a card's body that is no table: 16 px, 16 px under the head. */
export const CARD_BODY = 'flex min-w-0 flex-col gap-4 px-4 pb-4';

/** The title of a card (its one `<h2>`). */
export const CARD_TITLE = 'm-0 min-w-0 text-lg font-bold tracking-tight text-gray-900';

/** A section that is a card by its own markup (its `<section>` with an `<h2>` of `CARD_TITLE` first): the frame with
 *  its 16 px inset, for a settings section that keeps its own heading and landmark. */
export const CARD_SECTION = `${CARD} flex flex-col gap-4 p-4`;

/** The design's form in a card (`proto-form`): its fields one under the other, each at most 560 px wide, the buttons
 *  left below them. */
export const CARD_FORM = 'flex w-full min-w-0 max-w-[560px] flex-col gap-4';
/** A field of such a form (radius 10) and its label above it. */
export const FORM_FIELD =
  'min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 bg-white px-3 text-sm md:min-h-10';
export const FORM_AREA = 'min-h-24 w-full min-w-0 rounded-[10px] border border-gray-300 bg-white p-3 font-mono text-sm';
export const FORM_LABEL = 'flex min-w-0 flex-col gap-1 text-xs font-medium text-gray-600';

/** The head of a card, as the design's section head: 16 px above and at the sides, 8 px below (`HEAD_BELOW`), at
 *  least 40 px high, its parts 8 px apart. */
const HEAD = 'flex min-h-10 min-w-0 flex-wrap items-center gap-2 px-4 pt-4';
/** The space under the head: 8 px before a table or list that starts with its own inset, 16 px before a body whose
 *  first line is text or a control (the design's settings, task details and billing cards). */
const HEAD_BELOW = { 8: 'pb-2', 16: 'pb-4' } as const;

export interface CardProps {
  /** The title of the card (its `<h2>`, 18 px bold with tight tracking); absent: the card has no head. */
  readonly title?: string;
  /** The number beside the title (rows of the card), 12 px in the quiet monospace. */
  readonly count?: number | string | null;
  /** The tools at the right of the head, 8 px apart. */
  readonly tools?: ReactNode;
  /** The (i) of the card's title (`calm/Info.tsx`), beside it: what a sentence under the title would explain. */
  readonly info?: ReactNode;
  /** The space under the head in px: 8 (default) or 16 (`HEAD_BELOW`). */
  readonly headBelow?: 8 | 16;
  /** The ID of the title: the card is then a region named by it. */
  readonly titleId?: string;
  readonly children: ReactNode;
  readonly testId?: string;
}

export function Card({ title, count, tools, info, headBelow = 8, titleId, children, testId }: CardProps) {
  return (
    <section
      className={CARD}
      data-testid={testId}
      {...(titleId !== undefined && title !== undefined && { 'aria-labelledby': titleId })}
    >
      {(title !== undefined || tools !== undefined) && (
        <div className={`${HEAD} ${HEAD_BELOW[headBelow]}`} data-testid={testId && `${testId}.head`}>
          {title !== undefined && (
            <h2 id={titleId} className={CARD_TITLE}>
              {title}
            </h2>
          )}
          {title !== undefined && info}
          {count !== undefined && count !== null && count !== '' && (
            <span className="font-mono text-xs font-normal text-gray-500" data-testid={testId && `${testId}.count`}>
              {count}
            </span>
          )}
          {tools !== undefined && <div className="ml-auto flex flex-wrap items-center gap-2">{tools}</div>}
        </div>
      )}
      {children}
    </section>
  );
}
