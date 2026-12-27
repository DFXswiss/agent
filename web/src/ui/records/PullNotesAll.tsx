// The list page of every note of tasks about one pull request in one organization (ADR-2925; `/github/:owner/:repo/pull/
// :number/notes/:org`), below the notes card of the pull request's page (`PullNotes.tsx`), which shows the newest five.
//
// - The notes come from the Agent API only (`core/records/notes.ts` `readNotes`), `NOTES_PAGE` a page, newest first; the
//   list asks for the page before the last note read (`before`) while the hub names one (`next`), by itself while
//   scrolling (`byScroll` of the shared list), also below a search or a filter. The hub knows no oldest first, so that
//   order reads every page, one at a time. While such a view is not read to its end, the page says how many notes it has
//   read. The texts are opened in the browser, page by page. A further page that fails keeps the notes read so far.
// - In the shared sub-page shell (`FullListPage`, list `pulls.notes`): search over the text, the class, the head and the
//   number of the author's task, the filter by class, the orders newest and oldest first, the way back.
// - An address whose pull request or organization is malformed says that it is none and reads nothing.
import '../../core/i18n/lazy/records';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { SEARCH_KEY, SORT_KEY } from '../../core/calm/query';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath, deepLinkRef } from '../../core/pulls/deeplink';
import { isUuid, type NoteClass, type PullNote } from '../../core/records/model';
import { readNotes } from '../../core/records/notes';
import { requestErrorCode } from '../../core/requests/client';
import type { FilterDef } from '../calm/FilterBar';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { useUrlFilters } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { useAppEnv } from '../shell/context';
import { NoteFacts, useNoteTexts } from './NoteFacts';

/** The notes of one page from the hub: each has its own sealed text to read. */
export const NOTES_PAGE = 20;
const CLASSES: readonly NoteClass[] = ['merge_blocker', 'task_todo', 'hint', 'measurement'];

const OLDEST = 'oldest';
/** What the address may choose: the hub knows none of it. */
const VIEW_KEYS = [SEARCH_KEY, 'class', SORT_KEY];

/** A note with what its row and the search need beside the hub's facts. */
interface Item {
  readonly org: string;
  readonly note: PullNote;
  /** Undefined while it is read, null when it cannot be opened here. */
  readonly text: string | null | undefined;
}

type Read =
  | { readonly kind: 'loading' }
  | {
      readonly kind: 'ready';
      readonly notes: readonly PullNote[];
      readonly next: string | null;
      /** The page after `next`: not asked for, being read, or its read failed. */
      readonly more: 'idle' | 'loading' | 'failed';
    }
  | { readonly kind: 'failed'; readonly code: string };

const NONE: readonly PullNote[] = [];
const NO_ITEMS: readonly Item[] = [];
const noteKey = (item: Item): string => item.note.id;
/** The hub's order (newest first, by the ID of a note). */
const newest = (a: Item, b: Item): number => b.note.id.localeCompare(a.note.id);
const same = (a: Item, b: Item): boolean => a.note === b.note && a.text === b.text;
const matches = (item: Item, values: Readonly<Record<string, string>>): boolean =>
  !values.class || item.note.class === values.class;

function Row({ item }: RowProps<Item>) {
  return <NoteFacts org={item.org} note={item.note} text={item.text} />;
}

/** The sub-page of the route (module comment). */
export function PullNotesAllScreen() {
  const { owner, repo, number, org } = useParams();
  const { t } = useI18n();
  const pull = useMemo(() => deepLinkRef({ owner, repo, number }), [owner, repo, number]);
  if (pull !== null && isUuid(org)) return <Notes key={`${pull.repo} ${pull.number} ${org}`} pull={pull} org={org} />;
  return (
    <FullListPage<Item>
      title={t('records.notes.all.title', { name: '' })}
      back={{ to: '/app', label: t('records.notes.all.back', { name: '' }) }}
      listId="pulls.notes"
      items={NO_ITEMS}
      getKey={noteKey}
      Row={Row}
      ready={false}
      testId="notes.all"
      empty={
        <p className="text-sm text-gray-700" data-testid="notes.all.invalid">
          {t('records.notes.all.invalid')}
        </p>
      }
    />
  );
}

function Notes({ pull, org }: { readonly pull: PullRef; readonly org: string }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [read, setRead] = useState<Read>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  /** The page being read, by the note before it: it is asked for once. */
  const asked = useRef<string | null>(null);
  const name = pullLabel(pull);

  useEffect(() => {
    let live = true;
    readNotes(app.tasks, org, pull, NOTES_PAGE).then(
      (page) => live && setRead({ kind: 'ready', notes: page.notes, next: page.next, more: 'idle' }),
      (caught: unknown) => live && setRead({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, pull, attempt]);

  const loadMore = useCallback(() => {
    if (read.kind !== 'ready' || read.next === null || asked.current === read.next) return;
    asked.current = read.next;
    setRead({ ...read, more: 'loading' });
    readNotes(app.tasks, org, pull, NOTES_PAGE, read.next).then(
      (page) => setRead({ kind: 'ready', notes: [...read.notes, ...page.notes], next: page.next, more: 'idle' }),
      () => {
        // the notes read so far stay; the end of the list says that the page failed
        asked.current = null;
        setRead({ ...read, more: 'failed' });
      },
    );
  }, [app, org, pull, read]);

  const { values: view, active } = useUrlFilters(VIEW_KEYS);
  const further = read.kind === 'ready' && read.next !== null;
  const whole = view[SORT_KEY] === OLDEST && further && read.more === 'idle';
  useEffect(() => {
    if (whole) loadMore();
  }, [whole, loadMore]);

  const again = () => {
    setRead({ kind: 'loading' });
    setAttempt((value) => value + 1);
  };

  const notes = read.kind === 'ready' ? read.notes : NONE;
  const texts = useNoteTexts(org, pull.repo, notes);
  const items = useMemo(() => notes.map((note) => ({ org, note, text: texts.get(note.id) })), [notes, org, texts]);
  const tasks = useStore((state) => state.tasks.tasks, app.store);
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      { id: 'newest', label: t('records.notes.all.sort.newest'), compare: newest },
      { id: OLDEST, label: t('records.notes.all.sort.oldest'), compare: (a, b) => newest(b, a) },
    ],
    [t],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: 'class',
        label: t('records.notes.all.class'),
        options: CLASSES.map((value) => ({ value, label: t(`records.class.${value}`) })),
      },
    ],
    [t],
  );
  const text = useCallback(
    ({ note, text: words }: Item) =>
      [t(`records.class.${note.class}`), note.head_sha, `#${tasks[note.task_id]?.number ?? ''}`, words ?? ''].join(' '),
    [t, tasks],
  );

  return (
    <FullListPage<Item>
      title={t('records.notes.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('records.notes.all.back', { name }) }}
      listId="pulls.notes"
      items={items}
      getKey={noteKey}
      Row={Row}
      same={same}
      text={text}
      searchLabel={t('records.notes.all.search')}
      searchPlaceholder={t('records.notes.all.search')}
      filters={filters}
      matches={matches}
      sorts={sorts}
      ready={read.kind === 'ready'}
      {...(further &&
        active.length > 0 && {
          intro: (
            <p className="text-sm text-gray-600" data-testid="notes.all.read" data-count={notes.length}>
              {t('records.notes.all.read', { count: formatNumber(notes.length, locale) })}
            </p>
          ),
        })}
      hasMore={further}
      loading={read.kind === 'ready' && read.more === 'loading'}
      failed={read.kind === 'ready' && read.more === 'failed'}
      onLoadMore={loadMore}
      byScroll
      testId="notes.all"
      empty={
        read.kind === 'failed' ? (
          <div
            role="alert"
            className="flex flex-col items-start gap-2"
            data-testid="notes.all.failed"
            data-code={read.code}
          >
            <p className="text-sm text-red-800">{t('records.notes.failed')}</p>
            <button
              type="button"
              className="min-h-11 min-w-11 text-left text-sm text-blue-800 underline"
              onClick={again}
              data-testid="notes.all.retry"
            >
              {t('records.retry')}
            </button>
          </div>
        ) : (
          <p className="text-sm text-gray-700" data-testid="notes.all.empty" data-status={read.kind}>
            {t(read.kind === 'loading' ? 'records.notes.all.loading' : 'records.notes.all.empty')}
          </p>
        )
      }
    />
  );
}
