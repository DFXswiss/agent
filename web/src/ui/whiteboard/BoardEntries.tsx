// The entries of a whiteboard on a page of its own (06-web.md section 6.1): every note, newest first, side by side as
// far as the width allows, as a `WindowedList` (`WINDOW` rows at first, `PAGE` more per move, at most `MAX_ROWS`:
// entries are heavy Markdown) memoized on their content; the hub's rows are read page by page while the list is
// scrolled. A page with a search and an order (`BoardProps.list`) gives the entries it chose, in its order.
import '../../core/i18n/lazy/calm';
import type { ListPaging } from '../../core/lists/window';
import type { BoardItem } from '../../core/whiteboards/project';
import { useI18n } from '../i18n';
import { WindowedList } from '../lists/WindowedList';
import { entryAttributes, EntryItem, itemKey, NOTES, sameItem } from './EntryItem';

/** Entries rendered at first, added per move, and at most. */
export const WINDOW = 40;
export const PAGE = 20;
export const MAX_ROWS = 60;

export function BoardEntries({
  items,
  edited,
  paging,
  searched = null,
}: {
  readonly items: readonly BoardItem[];
  /** Whether a person edits the entry here: its row stays in the document wherever the window stands. */
  readonly edited: (item: BoardItem) => boolean;
  readonly paging: ListPaging;
  /** While a search narrows the entries: how many it looks through. */
  readonly searched?: number | null;
}) {
  const { t } = useI18n();
  return (
    <WindowedList
      listId="whiteboard.entries"
      items={items}
      getKey={itemKey}
      Row={EntryItem}
      same={sameItem}
      newest="start"
      size={WINDOW}
      page={PAGE}
      maxRows={MAX_ROWS}
      kept={edited}
      className={NOTES}
      rowAttributes={entryAttributes}
      rowHeight="lg"
      testId="whiteboard.list"
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      {...(searched !== null && {
        loaded: searched,
        // the hub stores no number of the hits (KONZEPT E-101)
        uncounted: true,
        // while the hub has a further page the sentence is one of the entries read so far, as on every full list
        empty: (
          <p className="text-sm text-gray-600" data-testid="whiteboard.none">
            {t(paging.hasMore ? 'calm.list.none.loaded' : 'calm.list.none')}
          </p>
        ),
      })}
    />
  );
}
