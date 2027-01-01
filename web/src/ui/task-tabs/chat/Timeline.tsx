// The chat timeline (06-web.md section 5.2): one row per item of `core/chat/timeline.ts`, rendered by the chat-item
// registry (`ui/chat-items/<kind>.tsx`); kinds without a renderer are not shown (an event kind newer than this client
// is skipped quietly). Unverifiable events are a neutral row with the reader's code, never content. Subagent items are
// indented and labelled with their place in the session tree ("Subagent 1.2"), except an item that can show a chart
// (`ChatItem.charts`, the memory timeline of a test run or work VM job): it keeps the label but no indentation, so its
// chart has the chat column's full width (ADR-3757).
//
// Long chats (HOT-05, ADR-086 section 1): runs of file changes are one `file-group` row (`core/chat/files.ts`); the
// rows are a `WindowedList` in follow mode at the end (`WINDOW` rows at first, `PAGE` more when the reader comes to an
// end, at most `MAX_ROWS`), memoized on their content (`sameItem`) so a new event renders only the new row. "Jump to the
// latest item" scrolls to and focuses the last row. The chat of the DFX Work design (`newestFirst`, the tab "Chat" and
// the session page) shows the same rows newest first, below its composer: the list's newest end is then its start.
//
// The tab "Claude Code" renders the same rows in Claude Code's look (`look="claude"`, ADR-105 addendum of 2026-12-02):
// its renderers (`ui/claude-items/<kind>.tsx`), a queued prompt after the turn it waited for, an edit drawn once as its
// file change, runs of tool calls folded into one `tool-group` row and a `turn` row
// after each finished turn (`core/chat/claude.ts`), one blank line between the items as Claude Code leaves it, a
// subagent's items indented by two columns per level without a frame, an unverifiable item as a dim line.
//
// The placeholder of an event the hub's cleanup removed (kind `event.removed`, the owner's decision of 2026-12-15) is a
// neutral row like an unverifiable one: „Eintrag entfernt (Aufräumen 2026-12)“, never content.
import '../../../core/i18n/lazy/chat-list';
import { type ItemSource, REMOVED_KIND, type TimelineItem } from '../../../core/chat/timeline';
import { deliveredOrder, editedFiles, groupTools, turns, withoutFileCalls } from '../../../core/chat/claude';
import { groupFiles, sameItem } from '../../../core/chat/files';
import type { ListPaging } from '../../../core/lists/window';
import { createContext, useContext, useMemo } from 'react';
import { useI18n } from '../../i18n';
import { WindowedList, type RowAttributes } from '../../lists/WindowedList';
import { chatItems, claudeItems, type ChatItem } from '../../registries/chat-items';
import { TaskPages } from '../../task-pages';
import { ClaudeLine } from '../terminal/look';
import { EventTime } from './EventTime';

const RENDERERS = chatItems();
const CLAUDE_RENDERERS = claudeItems();

export type Look = 'chat' | 'claude';

const LookContext = createContext<Look>('chat');

const renderers = (look: Look): ReadonlyMap<string, ChatItem> => (look === 'claude' ? CLAUDE_RENDERERS : RENDERERS);

/** Rows rendered at first and after "Jump to the latest item", rows added near an end, the cap. */
export const WINDOW = 100;
export const PAGE = 50;
export const MAX_ROWS = 150;

const SUBAGENT = 'ml-4 border-l-2 border-gray-200 pl-4 sm:ml-8';
const UNVERIFIABLE = 'rounded border border-dashed border-gray-300 px-4 py-2 text-sm text-gray-500';

function Row({ item }: { readonly item: TimelineItem }) {
  const { t } = useI18n();
  const look = useContext(LookContext);
  if (item.kind === 'unverifiable')
    return look === 'claude' ? (
      <ClaudeLine dim>{t('task.chat.unverifiable', { code: item.code! })}</ClaudeLine>
    ) : (
      <>
        <EventTime at={item.at} /> {t('task.chat.unverifiable', { code: item.code! })}
      </>
    );
  if (item.kind === REMOVED_KIND)
    return look === 'claude' ? (
      <ClaudeLine dim>{t('task.chat.removed')}</ClaudeLine>
    ) : (
      <>
        <EventTime at={item.at} /> {t('task.chat.removed')}
      </>
    );
  const renderer = renderers(look).get(item.kind)!;
  const subagent = item.subagent;
  return (
    <>
      {subagent !== null && look === 'chat' && (
        <span className="text-xs font-medium text-gray-600" data-testid="chat.item.subagent">
          {t('task.chat.subagent', { path: subagent.path.join('.') })}
        </span>
      )}
      <renderer.Component item={item} />
    </>
  );
}

const key = (item: TimelineItem): string => item.key;

/** The rows that come with the task and not with a page of its events: they stand whatever page is loaded, and older
 *  lines come in below them (`Eye.anchor`, `rowBelowInserted`). */
const STANDING: ReadonlySet<string> = new Set<ItemSource>(['countdown', 'transition', 'task']);

const standing = (item: TimelineItem): RowAttributes => (STANDING.has(item.source) ? { 'data-standing': true } : {});

function attributes(item: TimelineItem): RowAttributes {
  if (item.kind === 'unverifiable')
    return {
      className: UNVERIFIABLE,
      'data-testid': 'chat.item',
      'data-kind': 'unverifiable',
      'data-code': item.code!,
    };
  if (item.kind === REMOVED_KIND)
    return { className: UNVERIFIABLE, 'data-testid': 'chat.item', 'data-kind': REMOVED_KIND, 'data-seq': item.seq };
  return {
    // a row that can show a chart is never indented: the chart takes the chat column's full width (ADR-3757)
    className: item.subagent === null || RENDERERS.get(item.kind)?.charts === true ? '' : SUBAGENT,
    'data-testid': 'chat.item',
    'data-kind': item.kind,
    'data-seq': item.seq,
    ...standing(item),
  };
}

/** Claude Code's look: no frame, a subagent's items indented by two columns per level, a row that draws nothing hidden. */
function claudeAttributes(item: TimelineItem): RowAttributes {
  const depth = item.subagent === null ? 0 : item.subagent.depth;
  return {
    className: `empty:hidden ${CLAUDE_DEPTH[Math.min(depth, CLAUDE_DEPTH.length - 1)]!}`,
    'data-testid': 'chat.item',
    'data-kind': item.kind,
    ...(item.kind === 'unverifiable' ? { 'data-code': item.code! } : { 'data-seq': item.seq }),
    ...(item.subagent !== null && { 'data-subagent': item.subagent.path.join('.') }),
    ...standing(item),
  };
}

const NONE: ReadonlySet<string> = new Set();

/** The indent of a subagent's items per depth (two columns a level, as Claude Code nests below `⎿`). */
const CLAUDE_DEPTH = ['', 'pl-[2ch]', 'pl-[4ch]', 'pl-[6ch]', 'pl-[8ch]', 'pl-[10ch]'];

export function Timeline({
  items,
  empty,
  listId,
  pages,
  paging,
  look = 'chat',
  working = false,
  withdrawn = NONE,
  newestFirst = false,
  headAbove = false,
}: {
  readonly items: readonly TimelineItem[];
  readonly empty: string;
  readonly listId: 'task.chat' | 'session.chat';
  /** The address of the task whose list pages this reader can read (`task-pages.ts`): "Show all" leads below it. */
  readonly pages: string;
  /** Server paging of earlier items, when the loader offers it. */
  readonly paging?: ListPaging;
  /** The chat's cards or Claude Code's look (the tab "Claude Code"). */
  readonly look?: Look;
  /** The main session works: its last turn is not over yet (Claude Code's look). */
  readonly working?: boolean;
  /** Event IDs of withdrawn prompts: they start no turn (Claude Code's look). */
  readonly withdrawn?: ReadonlySet<string>;
  /** The newest item first, below a composer that stands above the list (the DFX Work design's conversation card);
   *  absent: the newest last, as a protocol reads (Claude Code's look). */
  readonly newestFirst?: boolean;
  /** The list stands below the head of a page that opens at that head (the support's view of a task): `WindowedList`. */
  readonly headAbove?: boolean;
}) {
  const claude = look === 'claude';
  const first = newestFirst && !claude;
  const rows = useMemo(() => {
    const known = renderers(look);
    const rendered = items.filter(
      (item) => item.kind === 'unverifiable' || item.kind === REMOVED_KIND || known.has(item.kind),
    );
    if (!claude) return first ? [...groupFiles(rendered)].reverse() : groupFiles(rendered);
    // Claude Code shows a queued prompt after the turn it waited for and draws an edit once, as its file change; its
    // normal view folds runs of tool calls into one line and ends a finished turn with a line; an edit's file change
    // stays its own `● Update(path)`, also when two edits follow without text between them
    const ordered = deliveredOrder(rendered, withdrawn);
    const edits = editedFiles(ordered);
    const files = groupFiles(withoutFileCalls(ordered), (item) => edits.has(item.key));
    return turns(groupTools(files), working, withdrawn);
  }, [items, look, claude, working, withdrawn, first]);
  return (
    <TaskPages.Provider value={pages}>
      <LookContext.Provider value={look}>
        <WindowedList
          listId={listId}
          items={rows}
          getKey={key}
          Row={Row}
          same={sameItem}
          newest={first ? 'start' : 'end'}
          headAbove={headAbove}
          size={WINDOW}
          page={PAGE}
          maxRows={MAX_ROWS}
          as="ol"
          className={claude ? 'flex flex-col gap-5' : 'flex flex-col gap-4'}
          rowAttributes={claude ? claudeAttributes : attributes}
          testId="chat.timeline"
          testIds={{ newest: 'chat.latest' }}
          newestLabel="chat-list.latest"
          {...(paging !== undefined && {
            hasMore: paging.hasMore,
            loading: paging.loading,
            failed: paging.failed,
            onLoadMore: paging.loadMore,
          })}
          empty={
            claude ? (
              <ClaudeLine dim testId="chat.empty">
                {empty}
              </ClaudeLine>
            ) : (
              <p className="text-sm text-gray-600" data-testid="chat.empty">
                {empty}
              </p>
            )
          }
        />
      </LookContext.Provider>
    </TaskPages.Provider>
  );
}
