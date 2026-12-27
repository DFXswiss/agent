// The entries of a whiteboard on a page of its own (06-web.md section 6.1): every note, newest first, side by side as
// far as the width allows, as a `WindowedList` (`WINDOW` rows at first, `PAGE` more per move, at most `MAX_ROWS`:
// entries are heavy Markdown) memoized on their content; the hub's rows are read page by page while the list is
// scrolled.
import type { ListPaging } from '../../core/lists/window';
import type { BoardItem } from '../../core/whiteboards/project';
import { WindowedList } from '../lists/WindowedList';
import { entryAttributes, EntryItem, itemKey, NOTES, sameItem } from './EntryItem';

/** Entries rendered at first, added per move, and at most. */
export const WINDOW = 40;
export const PAGE = 20;
export const MAX_ROWS = 60;

export function BoardEntries({ items, paging }: { readonly items: readonly BoardItem[]; readonly paging: ListPaging }) {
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
      className={NOTES}
      rowAttributes={entryAttributes}
      rowHeight="lg"
      testId="whiteboard.list"
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
    />
  );
}
