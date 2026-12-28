// One note of a board (06-web.md sections 1 and 6.1, the sticky note of the DFX Work design): an entry with its
// decrypted Markdown, author, updated time and the "edited" marker; its row menu holds History for everybody and
// Edit/Delete only for writers (not rendered otherwise); a deleted entry as a
// muted row that keeps its history; unverifiable, locked and not yet loaded entries as neutral rows with the reason –
// never content.
//
// The row content of the board's `WindowedList` (ADR-086 section 1): the list renders the `<li>` with `entryAttributes`
// and memoizes the rows with `sameItem` (a projection builds new objects, the comparison is on the content); the
// actions come from `EntryContext` (stable while the board's writer right and directory are unchanged). The Markdown
// is parsed only once the row comes near the viewport (`Near`).
import { createContext, lazy, Suspense, useContext, useEffect, useState } from 'react';
import { sendErrorCode } from '../../core/tasks/send';
import {
  type BoardEntry,
  type BoardItem,
  type BoardNeutral,
  type BoardPlaceholder,
  neutralLabel,
} from '../../core/whiteboards/project';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { Near } from '../lists/near';
import type { RowAttributes } from '../lists/WindowedList';
import { LinkedText } from '../task-tabs/chat/LinkedText';
import { RowMenu } from '../calm/RowMenu';
import { BUTTON } from '../screens/task/look';
import { Editor } from './Editor';
import { Time } from './Time';

const Markdown = lazy(() => import('../task-tabs/chat/Markdown'));

/**
 * The entry until the Markdown chunk is loaded (or when it cannot be): plain text with its URLs as links. While the
 * chunk loads its keys stay text (`keys` false): the Markdown that replaces it a moment later links them, so each key
 * link is mounted once and keeps the focus and a press (WM-06).
 */
function PlainText({ text, keys = true }: { readonly text: string; readonly keys?: boolean }) {
  return (
    <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
      <LinkedText text={text} keys={keys} />
    </p>
  );
}

export interface EntryActions {
  readonly writer: boolean;
  readonly name: (principal: string) => string;
  readonly onEdit: (entry: BoardEntry, text: string) => Promise<void>;
  readonly onDelete: (entry: BoardEntry) => Promise<void>;
  readonly onHistory: (entry: BoardEntry) => void;
  /** A person began to edit the entry here (`on`), or ended it: the search of the page keeps it meanwhile. */
  readonly onEditing?: (id: string, on: boolean) => void;
}

/** The actions of the board's rows (provided by the board). */
export const EntryContext = createContext<EntryActions | null>(null);

function Neutral({ item }: { readonly item: Exclude<BoardItem, BoardEntry> }) {
  const { t } = useI18n();
  const label = neutralLabel(item);
  return <>{t(label.key, label.params)}</>;
}

function DeleteConfirm({
  entry,
  actions,
  onCancel,
}: {
  entry: BoardEntry;
  actions: EntryActions;
  onCancel: () => void;
}) {
  const { t, error } = useI18n();
  const [code, setCode] = useState<string | null>(null);
  const remove = async () => {
    setCode(null);
    try {
      await actions.onDelete(entry);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    }
  };
  return (
    <div className="flex flex-wrap items-center gap-2" role="group" data-testid="whiteboard.item.delete.dialog">
      <span className="w-full text-sm">{t('whiteboard.delete.confirm')}</span>
      <button
        type="button"
        className="inline-flex min-h-11 items-center justify-center rounded-lg bg-red-800 px-4 text-sm font-medium text-white"
        onClick={() => void remove()}
        data-testid="whiteboard.item.delete.confirm"
      >
        {t('whiteboard.delete.yes')}
      </button>
      <button type="button" className={BUTTON} onClick={onCancel} data-testid="whiteboard.item.delete.cancel">
        {t('whiteboard.delete.no')}
      </button>
      {code !== null && (
        <p role="alert" className="w-full text-sm text-red-800" data-testid="whiteboard.item.delete.error">
          {error(code).title}
        </p>
      )}
    </div>
  );
}

/** A note of the DFX Work design's board: its text with the row menu (History, Edit, Delete), below it who and when. */
function Entry({ entry, actions }: { readonly entry: BoardEntry; readonly actions: EntryActions }) {
  const { t } = useI18n();
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const { onEditing } = actions;
  useEffect(() => {
    if (!editing || onEditing === undefined) return;
    onEditing(entry.id, true);
    return () => onEditing(entry.id, false);
  }, [editing, onEditing, entry.id]);
  const changeable = actions.writer && !entry.deleted && !editing && !confirm;
  return (
    <>
      <div className="flex min-w-0 items-start gap-2">
        <div className="min-w-0 flex-1">
          {entry.deleted && (
            <p className="text-sm italic text-gray-600" data-testid="whiteboard.item.deleted">
              {t('whiteboard.deleted')}
            </p>
          )}
          {!entry.deleted && editing && (
            <Editor
              initial={entry.text}
              withNotify={false}
              onSave={async (text) => {
                await actions.onEdit(entry, text);
                setEditing(false);
              }}
              onCancel={() => setEditing(false)}
            />
          )}
          {!entry.deleted && !editing && (
            // the design's note has no title: a Markdown heading of the entry reads as its first line, in the note's text size
            <div
              className="text-sm [overflow-wrap:anywhere] [&_:is(h1,h2,h3,h4,h5,h6)]:m-0 [&_:is(h1,h2,h3,h4,h5,h6)]:text-sm [&_:is(h1,h2,h3,h4,h5,h6)]:font-semibold"
              data-testid="whiteboard.item.text"
            >
              <Near text={entry.text}>
                <ChunkBoundary fallback={<PlainText text={entry.text} />}>
                  <Suspense fallback={<PlainText text={entry.text} keys={false} />}>
                    <Markdown text={entry.text} />
                  </Suspense>
                </ChunkBoundary>
              </Near>
            </div>
          )}
        </div>
        {!editing && (
          <RowMenu
            name={entry.deleted ? t('whiteboard.item.actions') : entry.text.slice(0, 40)}
            testId="whiteboard.note"
            items={[
              {
                id: 'history',
                label: t('whiteboard.history'),
                testId: 'whiteboard.item.history',
                onSelect: () => actions.onHistory(entry),
              },
              ...(changeable
                ? [
                    {
                      id: 'edit',
                      label: t('whiteboard.edit'),
                      testId: 'whiteboard.item.edit',
                      onSelect: () => setEditing(true),
                    },
                    {
                      id: 'delete',
                      label: t('whiteboard.delete'),
                      danger: true,
                      testId: 'whiteboard.item.delete',
                      onSelect: () => setConfirm(true),
                    },
                  ]
                : []),
            ]}
          />
        )}
      </div>
      {confirm && !entry.deleted && (
        <DeleteConfirm entry={entry} actions={actions} onCancel={() => setConfirm(false)} />
      )}
      <p className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-xs text-gray-500">
        <span data-testid="whiteboard.item.author">{actions.name(entry.author)}</span>
        <Time at={entry.updatedAt} testId="whiteboard.item.time" />
        {entry.edited && <span data-testid="whiteboard.item.edited">{t('whiteboard.edited')}</span>}
      </p>
    </>
  );
}

/** The row content of a board item. */
export function EntryItem({ item }: { readonly item: BoardItem }) {
  const actions = useContext(EntryContext)!;
  return item.type === 'entry' ? <Entry entry={item} actions={actions} /> : <Neutral item={item} />;
}

/** The key of a board item (stable across projections). */
export const itemKey = (item: BoardItem): string => item.key;

/** The canvas of the notes: side by side as far as the width allows. */
export const NOTES = 'grid grid-cols-1 items-start gap-4 sm:grid-cols-[repeat(auto-fill,minmax(14rem,1fr))]';

// the design's sticky note: radius 8, a 1 px line on the surface; the row menu opens beyond the note, so the note
// keeps no paint containment of the list's rows
const ENTRY = 'flex min-w-0 flex-col gap-2 rounded-lg border p-4 ![content-visibility:visible]';
const NEUTRAL = 'rounded-lg border border-dashed border-gray-300 p-4 text-sm text-gray-600';

/** The `<li>` attributes of a board item: its look and the test hooks `whiteboard.item` with type, entry and code. */
export function entryAttributes(item: BoardItem): RowAttributes {
  if (item.type === 'entry')
    return {
      className: `${ENTRY} border-gray-200 ${item.deleted ? 'bg-gray-50' : 'bg-white'}`,
      'data-testid': 'whiteboard.item',
      'data-type': 'entry',
      'data-entry': item.id,
    };
  const { code } = neutralLabel(item);
  return {
    className: NEUTRAL,
    'data-testid': 'whiteboard.item',
    'data-type': item.type,
    ...(code !== undefined && { 'data-code': code }),
  };
}

/** Whether two builds of a board item render the same row (a projection builds new objects on every change). */
export function sameItem(a: BoardItem, b: BoardItem): boolean {
  if (a.type !== b.type || a.key !== b.key || a.seq !== b.seq) return false;
  if (a.type === 'entry') {
    const other = b as BoardEntry;
    return (
      a.text === other.text &&
      a.author === other.author &&
      a.updatedAt === other.updatedAt &&
      a.edited === other.edited &&
      a.deleted === other.deleted &&
      a.latestEventId === other.latestEventId
    );
  }
  if (a.type === 'missing') return a.ref === (b as BoardPlaceholder).ref;
  return a.ref === (b as BoardNeutral).ref && a.code === (b as BoardNeutral).code;
}
