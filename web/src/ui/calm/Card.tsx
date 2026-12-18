// A card of the DFX Work design (06-web.md section 12.3a, "Cards"): radius 12, a 1 px line, the surface, no shadow.
// Its head holds the card's title (one `<h2>`, never a repetition of the page's heading), the number of its rows in the
// quiet monospace and its tools at the right; the body follows without an inset of its own, so a table inside it
// (`ResponsiveTable` without `card`) reaches the card's edges. A card without a title has no head. A table with row
// menus stands in this card rather than in `ResponsiveTable`'s own `card`, whose frame clips what overflows it.
import type { ReactNode } from 'react';

/** The frame of a card. It clips nothing, so the menu of a row (`RowMenu`) opens past the card's lower edge. */
export const CARD = 'min-w-0 rounded-lg border border-gray-200 bg-white';

/** The inset of a card's body that is no table: 16 px, 16 px under the head. */
export const CARD_BODY = 'flex min-w-0 flex-col gap-4 px-4 pb-4';

export interface CardProps {
  /** The title of the card (its `<h2>`); absent: the card has no head. */
  readonly title?: string;
  /** The number beside the title (rows of the card), in the quiet monospace. */
  readonly count?: number | string | null;
  /** The tools at the right of the head. */
  readonly tools?: ReactNode;
  readonly children: ReactNode;
  readonly testId?: string;
}

export function Card({ title, count, tools, children, testId }: CardProps) {
  return (
    <section className={CARD} data-testid={testId}>
      {(title !== undefined || tools !== undefined) && (
        <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-2 px-4 pb-2 pt-4">
          {title !== undefined && <h2 className="min-w-0 text-base font-bold tracking-tight">{title}</h2>}
          {count !== undefined && count !== null && (
            <span className="font-mono text-xs text-gray-500" data-testid={testId && `${testId}.count`}>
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
