// A closed list that belongs to the place it stands in and has no page of its own (the conditions of an act, what a
// person passes over with it, the subscriptions a comparison leaves out): ten entries at a time, page by page in the
// same place (06-web.md section 12.3c C3). `usePlacePages` cuts the list, `PageButtons` stands below it with "Back", the range and "Next". `all` says
// whether the person opened every page, for a button that waits for that.
import '../../core/i18n/lazy/lists';
import { useState } from 'react';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';

const BUTTON = `${KIT_BUTTON} disabled:opacity-50`;

export interface PlacePages {
  /** The entries of the page shown now. */
  readonly shown: readonly string[];
  /** The place of the first and the last of them in the whole list, counted from 1. */
  readonly from: number;
  readonly to: number;
  readonly total: number;
  /** Whether the person opened every page of exactly this list. */
  readonly all: boolean;
  /** Moves by one page. */
  readonly move: (by: 1 | -1) => void;
}

/** The pages of `items`. Another list starts anew: what it added was not seen yet. */
export function usePlacePages(items: readonly string[]): PlacePages {
  const list = items.join('\n');
  const [at, setAt] = useState({ list, page: 0, last: 0 });
  const { page, last } = at.list === list ? at : { page: 0, last: 0 };
  const start = page * OVERVIEW_LIMIT;
  const shown = items.slice(start, start + OVERVIEW_LIMIT);
  return {
    shown,
    from: start + 1,
    to: start + shown.length,
    total: items.length,
    all: (last + 1) * OVERVIEW_LIMIT >= items.length,
    move: (by) => setAt({ list, page: page + by, last: Math.max(last, page + by) }),
  };
}

/** The way through the pages; nothing while one page holds them all. */
export function PageButtons({ pages, testId }: { readonly pages: PlacePages; readonly testId: string }) {
  const { t } = useI18n();
  const { from, to, total, move } = pages;
  if (total <= OVERVIEW_LIMIT) return null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
      <button
        type="button"
        className={BUTTON}
        disabled={from === 1}
        onClick={() => move(-1)}
        data-testid={`${testId}.back`}
      >
        {t('lists.pages.back')}
      </button>
      <span role="status" data-testid={`${testId}.range`}>
        {t('lists.pages.range', { from: String(from), to: String(to), total: String(total) })}
      </span>
      <button
        type="button"
        className={BUTTON}
        disabled={to === total}
        onClick={() => move(1)}
        data-testid={`${testId}.next`}
      >
        {t('lists.pages.next')}
      </button>
    </div>
  );
}
