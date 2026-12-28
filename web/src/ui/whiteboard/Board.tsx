// One whiteboard (06-web.md section 6.1; shared by the org and workgroup screens and the task tab) as the DFX Work
// design's board: the entries newest first as sticky notes on a canvas (decrypted Markdown, author, time and "edited"),
// above it the inline "New entry" with the optional notification; Edit and Delete (in each note's row menu) and the
// form only with the board's write right (org level: admin; workgroup and task level: wg write) – without it the
// controls are not rendered and a notice says so; and the history drawer with the line diff. New entries of others
// appear live: their events arrive over the org channel and enter the projection.
//
// Beside other content (`preview`, the tab of a task) the board reads and shows its ten newest entries, and "Show all
// {n}" with the hub's number leads to the page of the board; the pages of a board show every entry
// (`BoardEntries.tsx`), read page by page while they are scrolled. The number is read again a moment after a newer
// entry arrives live.
//
// Volume (ADR-086 section 1): the board selects only the whiteboard events of its scope (`select.ts`), so chat traffic
// in a workgroup scope does not re-project it.
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  BOARD_FIRST,
  boardPaging,
  createEntry,
  deleteEntry,
  editEntry,
  loadBoard,
  loadBoardTotal,
  PAGE_SIZE,
} from '../../core/whiteboards/actions';
import { formatNumber } from '../../core/i18n';
import '../../core/i18n/lazy/calm';
import { COUNTED_MAX } from '../../core/org/pages';
import {
  boardKey,
  boardListPath,
  type BoardLocation,
  boardScope,
  canWriteBoard,
} from '../../core/whiteboards/location';
import { type BoardEntry, type BoardItem, neutralLabel, projectBoard } from '../../core/whiteboards/project';
import { searchMatches } from '../../core/calm/query';
import type { SortChoice } from '../calm/FullListPage';
import { useWholeList } from '../calm/orders';
import { Overview } from '../calm/Overview';
import { LIVE_LIST_DEBOUNCE_MS } from '../hooks/useLiveList';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { BoardEntries } from './BoardEntries';
import { Editor } from './Editor';
import { type EntryActions, entryAttributes, EntryContext, EntryItem, itemKey, NOTES } from './EntryItem';
import { History } from './History';
import { personName } from '../names/names';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT } from '../screens/task/look';
import { selectBoardEvents } from './select';

export interface BoardProps {
  /** Must be stable (memoized by the caller): a new object reloads the board. */
  readonly location: BoardLocation;
  /** The board as the design's card "Entries" with its count (the whiteboard page; the task tab has its own frame). */
  readonly card?: boolean;
  /** The board beside other content: its ten newest entries, with one link to its page. */
  readonly preview?: boolean;
  /** The search and the order of a page whose shell offers them (`calm/FullListPage.tsx`); absent: every entry, the
   *  newest first. */
  readonly list?: BoardList;
}

/** What a page chose to see of the board: `sorts` are the orders it offers, `sort` the chosen one (`OLDEST` or not). */
export interface BoardList {
  readonly query: string;
  readonly sort: string | null;
  readonly sorts: readonly SortChoice[];
}

/** The id of the order "oldest first". */
export const OLDEST = 'oldest';
const NO_SORTS: readonly SortChoice[] = [];

/** What the search of a page looks through: what the note says and who wrote it, or the sentence of a neutral note. */
function wordsOf(item: BoardItem, name: (principal: string) => string, t: ReturnType<typeof useI18n>['t']): string {
  if (item.type === 'entry') return `${item.deleted ? t('whiteboard.deleted') : item.text} ${name(item.author)}`;
  const label = neutralLabel(item);
  return t(label.key, label.params);
}

export function Board({ location, card = false, preview = false, list }: BoardProps) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const { state, userId } = useOrgView(location.org);
  const directory = useDirectory(location.org, state !== null);
  const key = boardKey(location);
  const { scopeId } = boardScope(location);
  const select = useMemo(() => selectBoardEvents(scopeId), [scopeId]);
  const scope = useStore(select, app.store);
  const load = useStore((s) => s.whiteboards.boards[key] ?? null, app.store);
  // a new round of the inline form after each saved entry: an empty field again
  const [round, setRound] = useState(0);
  const [history, setHistory] = useState<BoardEntry | null>(null);
  const reload = useCallback(
    () => void loadBoard(app.tasks, location, preview ? BOARD_FIRST : PAGE_SIZE),
    [app, location, preview],
  );
  useEffect(reload, [reload]);
  const rows = load?.rows;
  const checked = load?.checked ?? null;
  const more = load !== null && load.next !== null;
  const view = useMemo(
    () => projectBoard(scope, location, rows ?? [], checked, more),
    [scope, location, rows, checked, more],
  );
  // an entry newer than the hub's number (an own one, or one that arrived live): the number is read again
  const newest = view.items[0]?.seq ?? 0;
  const counted = load?.counted ?? null;
  const stale = counted !== null && newest > counted;
  useEffect(() => {
    if (!stale) return;
    const timer = setTimeout(() => void loadBoardTotal(app.tasks, location), LIVE_LIST_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [app, location, stale, newest]);
  const total = load?.total ?? null;
  const paging = useMemo(() => boardPaging(app.tasks, location, load), [app, location, load]);
  const writer = canWriteBoard(state, userId, location);
  const name = useCallback((principal: string) => personName(t, directory, principal), [directory, t]);
  // the entries a person edits here stay in the document, whatever the search and the window say: nothing typed is lost
  const [editing, setEditing] = useState<ReadonlySet<string>>(() => new Set());
  const edited = useCallback((item: BoardItem) => item.type === 'entry' && editing.has(item.id), [editing]);
  const onEditing = useCallback(
    (id: string, on: boolean) =>
      setEditing((known) => {
        const next = new Set(known);
        if (on) next.add(id);
        else next.delete(id);
        return next;
      }),
    [],
  );
  const query = list?.query.trim() ?? '';
  const oldest = list?.sort === OLDEST;
  // "oldest first" is an order of the whole board: its pages are read first, and no part of it is shown in that order
  // (the notes stay newest first until then)
  useWholeList(list?.sorts ?? NO_SORTS, paging);
  const unread = oldest && (checked === null || more);
  const reversed = oldest && !unread;
  const shown = useMemo(() => {
    const found =
      query === ''
        ? view.items
        : view.items.filter((item) => edited(item) || searchMatches(wordsOf(item, name, t), query, locale));
    return reversed ? [...found].reverse() : found;
  }, [view.items, query, reversed, edited, name, t, locale]);
  const actions: EntryActions = useMemo(
    () => ({
      writer,
      name,
      onEdit: (entry: BoardEntry, text: string) => editEntry(app.tasks, location, entry, text),
      onDelete: (entry: BoardEntry) => deleteEntry(app.tasks, location, entry),
      onHistory: (entry: BoardEntry) => setHistory(entry),
      onEditing,
    }),
    [writer, name, app, location, onEditing],
  );
  // the drawer stays open (with the entry as opened) while an event of the entry is being re-read by the reader
  const open = history === null ? null : (view.entries.get(history.id) ?? history);
  const body = (
    <>
      {!writer && (
        <p className="text-sm text-gray-600" data-testid="whiteboard.readonly">
          {t('whiteboard.readonly')}
        </p>
      )}
      {load?.status === 'error' && (
        <div role="alert" className="flex items-center gap-2 text-sm text-red-800" data-testid="whiteboard.error">
          <span>{error(load.code!).title}</span>
          <button type="button" className="min-h-11 min-w-11 underline" onClick={reload}>
            {t('whiteboard.reload')}
          </button>
        </div>
      )}
      {/* above the canvas: the entries read on while they are scrolled, so nothing stands below them */}
      {writer && (
        <Editor
          key={round}
          initial=""
          withNotify
          label={t('whiteboard.create')}
          labelTestId="whiteboard.create"
          onSave={async (text, notify) => {
            await createEntry(app.tasks, location, text, notify);
            setRound((value) => value + 1);
          }}
        />
      )}
      {/* the design's canvas: the notes on the page's ground, side by side as far as the width allows */}
      <div className="min-w-0 rounded-xl border border-gray-200 bg-gray-50 p-4" data-testid="whiteboard.canvas">
        {view.items.length === 0 && load?.status === 'ready' && (
          <p className="text-sm text-gray-600" data-testid="whiteboard.empty">
            {t('whiteboard.empty')}
          </p>
        )}
        {unread && load?.status !== 'error' && (
          <p className="pb-4 text-sm text-gray-600" role="status" data-testid="whiteboard.whole">
            {t('whiteboard.page.whole')}
          </p>
        )}
        <EntryContext.Provider value={actions}>
          {preview ? (
            <Overview
              total={total}
              bound={COUNTED_MAX}
              more={more || view.items.length > BOARD_FIRST}
              allTo={boardListPath(location)}
              testId="whiteboard.overview"
            >
              <ul className={NOTES} data-calm-list="" data-testid="whiteboard.list">
                {view.items.slice(0, BOARD_FIRST).map((item) => (
                  <li key={itemKey(item)} data-calm-item="" {...entryAttributes(item)}>
                    <EntryItem item={item} />
                  </li>
                ))}
              </ul>
            </Overview>
          ) : (
            <BoardEntries
              items={shown}
              edited={edited}
              paging={paging}
              // an empty board says so above: no second sentence of the search
              searched={query === '' || view.items.length === 0 ? null : view.items.length}
            />
          )}
        </EntryContext.Provider>
      </div>
      {open !== null && <History location={location} entry={open} name={name} onClose={() => setHistory(null)} />}
    </>
  );
  if (!card) {
    return (
      <section className="flex flex-col gap-4" data-testid="whiteboard.board" data-level={location.level}>
        {body}
      </section>
    );
  }
  return (
    <section
      className={CARD}
      aria-labelledby="whiteboard-entries"
      data-testid="whiteboard.board"
      data-level={location.level}
    >
      <div className={CARD_HEAD}>
        <h2 id="whiteboard-entries" className={CARD_TITLE}>
          {t('whiteboard.entries')}
        </h2>
        {/* the hub's number of the entries, none where it names none (rule E-58) */}
        {total !== null && (
          <span className={COUNT} data-testid="whiteboard.count">
            {total > COUNTED_MAX
              ? t('calm.list.over', { count: formatNumber(COUNTED_MAX, locale) })
              : formatNumber(total, locale)}
          </span>
        )}
      </div>
      <div className={CARD_BODY}>{body}</div>
    </section>
  );
}
