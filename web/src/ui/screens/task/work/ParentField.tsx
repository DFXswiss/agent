// The parent of a task in the detail column of the task page, with its picker (ADR-906 section 2, "Hierarchy in three
// levels"; work package WM-08). The parent is shown as the shared part that names a task - its key before its title -
// and links to it; an epic has none. A writer changes it in the picker: the hub's tasks one level above in the task's
// workgroup (`core/work/parents.ts`), found by a key (resolved through the hub), by a number (the hub's query) or by a
// word of the title (over the tasks read, which the hub bounds by pages; while fewer candidates match than the
// picker shows, or a search has found no task titled exactly so, it reads the next page by itself, up to the bound of
// the picker, and says how many tasks were searched), and "Remove the parent" where the level allows none. The hub
// judges the choice again (`409 conflict`, `hierarchy`), which the field says in words. The picker never lists a task
// the reader cannot read: every row it shows is one the hub answered to this reader.
//
// Focus: opening the picker gives the focus to its search field; Escape, "Cancel" and a choice close it and give the
// focus back to "Change the parent", which keeps it while the write waits and after the hub's answer.
import {
  type KeyboardEvent,
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../../core/i18n';
import type { OrgTypes } from '../../../../core/store/slices/work';
import type { StoreState } from '../../../../core/store/store';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { loadTask, sendErrorCode } from '../../../../core/tasks/send';
import { queryPage, selectRowsOf } from '../../../../core/work/children';
import { taskWords } from '../../../../core/work/label';
import type { Level } from '../../../../core/work/codes';
import { ownTypeId, type WorkRow } from '../../../../core/work/naming';
import {
  levelIn,
  levelOf,
  PARENT_LEVEL,
  PARENT_PAGE,
  PARENT_PAGES,
  parentQuery,
  typedNumber,
} from '../../../../core/work/parents';
import { loadTypes } from '../../../../core/work/types';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { isWhole, matching } from '../../../lists/choices';
import { useAppEnv } from '../../../shell/context';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { useOwnType } from '../../../work/hooks';
import { TaskKey } from '../../../work/TaskName';
import { useRowInfo, useTitle, useTitles } from '../../tasks/hooks';
import { ScanWords } from '../../tasks/TaskTable';
import { DetailItem, focusBack, refusedText, useTaskWords } from './parts';
import { useFieldWrite } from './useFieldWrite';
import { useKeyLookup } from './useKeyLookup';
import '../../../../core/i18n/lazy/work';

const NO_TYPES: OrgTypes = { status: 'loading', types: {} };
const NO_IDS: readonly string[] = [];

/** Candidates the picker shows at most. */
const CANDIDATES = 8;

/** How long the typing rests before the picker's live region says where a search stands. */
export const ANNOUNCE_REST_MS = 400;

/** `text` once it stood for `ANNOUNCE_REST_MS` (null: a search runs, the last settled text stays). */
function useSettled(text: string | null): string {
  const [settled, setSettled] = useState('');
  useEffect(() => {
    if (text === null) return;
    const timer = setTimeout(() => setSettled(text), ANNOUNCE_REST_MS);
    return () => clearTimeout(timer);
  }, [text]);
  return settled;
}

/** The parent as a link: its key before its title. */
function ParentLink({ parent, linkRef }: { readonly parent: TaskRow; readonly linkRef: RefObject<HTMLAnchorElement> }) {
  const words = useTaskWords(parent);
  const { t } = useI18n();
  const title = useTitle(parent);
  return (
    <Link
      ref={linkRef}
      className="inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]"
      to={`/o/${encodeURIComponent(parent.org_id)}/t/${encodeURIComponent(parent.task_id)}`}
      aria-label={words}
      data-testid="task.parent.link"
    >
      <span>
        <TaskKey row={parent} />
        {title.status === 'verified' ? title.text : t('tasks.title.loading')}
      </span>
    </Link>
  );
}

/** The pages read of one query (`query`, the hub part it was read with): a changed query starts at its own first page
 *  and never continues another query's cursor. */
type Page = {
  readonly query: string;
  readonly ids: readonly string[];
  readonly next: string | null;
  readonly pages: number;
} & (
  { readonly status: 'loading' } | { readonly status: 'error'; readonly code: string } | { readonly status: 'ready' }
);

/** A number's own read: the tasks one level above with that number, or the failure of the read. */
type Numbered = { readonly number: number } & (
  { readonly status: 'ready'; readonly ids: readonly string[] } | { readonly status: 'error'; readonly code: string }
);

/** Where the picker looks: the organization and the workgroup of the parent, the task it picks for (null: a task not
 *  captured yet, the capture form's, WM-18) and its words for the list's name. */
export interface PickerScope {
  readonly org: string;
  readonly wg: string;
  readonly task: string | null;
  readonly words: string;
}

/** The picker of a new parent (module comment); the capture form uses it too, with its own test ids (`prefix`). */
export function ParentPicker({
  scope,
  level,
  types,
  onChoose,
  onRemove,
  onClose,
  prefix = 'task.parent',
}: {
  readonly scope: PickerScope;
  readonly level: Level;
  readonly types: OrgTypes['types'];
  readonly onChoose: (parent: TaskRow) => void;
  readonly onRemove: (() => void) | null;
  readonly onClose: () => void;
  readonly prefix?: string;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const id = useId();
  const task = scope.words;
  const row = { org_id: scope.org, wg_id: scope.wg, task_id: scope.task };
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const number = typedNumber(text);
  const lookup = useKeyLookup(row.org_id, text);
  const query = useMemo(() => parentQuery(row.task_id, level, types), [row.task_id, level, types]);
  // the pages of the tasks one level above, and a number's own read
  const [read, setPage] = useState<Page>({ status: 'loading', query, ids: [], next: null, pages: 0 });
  const [numbered, setNumbered] = useState<Numbered | null>(null);
  const [round, setRound] = useState(0);
  const [numberRound, setNumberRound] = useState(0);
  // the cursor of the next page and the query it belongs to: a further page of the same query is read by `round`
  // alone, never because the cursor changed; a changed query (the organization's own types arrived) starts anew
  const cursor = useRef<{ readonly query: string; readonly next: string | null } | null>(null);
  useEffect(() => input.current?.focus(), []);
  useEffect(() => {
    let live = true;
    const own = cursor.current !== null && cursor.current.query === query;
    queryPage(app.tasks, row.wg_id, { query, before: own ? cursor.current!.next : null, limit: PARENT_PAGE }).then(
      (found) => {
        if (!live) return;
        cursor.current = { query, next: found.next };
        setPage((was) => {
          const kept = own && was.query === query ? was : { ids: [], pages: 0 };
          return { status: 'ready', query, ids: [...kept.ids, ...found.ids], next: found.next, pages: kept.pages + 1 };
        });
      },
      (failure: unknown) =>
        live &&
        setPage((was) => ({
          ...(was.query === query ? was : { ids: [], next: null, pages: 0 }),
          query,
          status: 'error',
          code: sendErrorCode(failure),
        })),
    );
    return () => {
      live = false;
    };
  }, [app, row.wg_id, query, round]);
  // the pages shown are those of the current query only (an earlier query's answer shows nothing of it)
  const page: Page = read.query === query ? read : { status: 'loading', query, ids: [], next: null, pages: 0 };
  useEffect(() => {
    if (number === null) return;
    let live = true;
    const timer = setTimeout(() => {
      queryPage(app.tasks, row.wg_id, {
        query: parentQuery(row.task_id, level, types, number),
        before: null,
        limit: 1,
      }).then(
        (found) => live && setNumbered({ number, status: 'ready', ids: found.ids }),
        // a failed read is said as a failure with a retry, never as "no task matches"
        (failure: unknown) => live && setNumbered({ number, status: 'error', code: sendErrorCode(failure) }),
      );
    }, 250);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [app, row.wg_id, row.task_id, level, types, number, numberRound]);
  const pageRows = useStore(
    useMemo(() => selectRowsOf(page.ids), [page.ids]),
    app.store,
  );
  useTitles(pageRows);
  const info = useRowInfo(pageRows);
  const mine = numbered !== null && numbered.number === number ? numbered : null;
  const numberFailed = mine?.status === 'error' ? mine.code : null;
  const numberRows = useStore(
    useMemo(() => selectRowsOf(mine?.status === 'ready' ? mine.ids : NO_IDS), [mine]),
    app.store,
  );
  useTitles(numberRows);
  const titleOf = (candidate: TaskRow): string | null => {
    const title = info.get(candidate.task_id)?.title;
    return title?.status === 'verified' ? title.text : null;
  };
  const candidates: readonly TaskRow[] =
    lookup.status === 'found'
      ? lookup.row.wg_id === row.wg_id && lookup.row.task_id !== row.task_id && levelIn(lookup.row, types) === level
        ? [lookup.row]
        : []
      : number !== null
        ? numberRows
        : lookup.status !== 'none'
          ? []
          : matching(
              pageRows,
              (candidate) => {
                const title = titleOf(candidate);
                return title === null ? [] : [title];
              },
              text,
              locale,
            ).slice(0, CANDIDATES);
  // the task titled exactly as searched stands first once it is read; until then eight others may hide it, so the
  // search is over with it, not with a full list
  const first = candidates[0] === undefined ? null : titleOf(candidates[0]);
  const unmet = text.trim() !== '' && (first === null || !isWhole(first, text, locale));
  // too few candidates among the tasks read so far, or not the one searched for: the next page is read by itself, up to
  // the bound of the picker
  const further = () => {
    setPage((was) => ({ ...was, status: 'loading' }));
    setRound((value) => value + 1);
  };
  const reads = lookup.status === 'none' && number === null;
  const wants =
    reads &&
    page.status === 'ready' &&
    page.next !== null &&
    page.pages < PARENT_PAGES &&
    (candidates.length < CANDIDATES || unmet);
  const onward = useRef(further);
  useLayoutEffect(() => {
    onward.current = further;
  });
  useEffect(() => {
    if (wants) onward.current();
  }, [wants, page.pages]);
  const notAbove = lookup.status === 'found' && candidates.length === 0;
  const searching = lookup.status === 'resolving' || (number !== null && mine === null);
  const busy = searching || (candidates.length === 0 && page.status === 'loading');
  const statusText =
    lookup.status === 'missed'
      ? t(`work.key.${lookup.reason}`, { key: lookup.key })
      : notAbove
        ? t('work.page.parent.not-above', { key: lookup.key })
        : lookup.status === 'found' && lookup.former
          ? t('work.page.parent.former', { key: lookup.key })
          : numberFailed !== null
            ? t('work.page.parent.failed', { reason: error(numberFailed).title })
            : busy
              ? t('work.page.parent.searching')
              : candidates.length === 0 && number === null && page.status === 'error'
                ? ''
                : candidates.length === 0
                  ? t('work.page.parent.no-match')
                  : '';
  const announced = useSettled(busy ? null : statusText);
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    onClose();
  };
  return (
    <div
      className="flex w-full min-w-0 flex-col gap-2 rounded border border-theme-border bg-theme-surface p-2"
      onKeyDown={onKey}
      data-testid={`${prefix}.picker`}
    >
      <label htmlFor={`${id}-search`} className="text-xs text-theme-text-muted">
        {t('work.page.parent.search')}
      </label>
      <input
        ref={input}
        id={`${id}-search`}
        type="search"
        className="min-h-11 min-w-0 rounded border border-gray-300 px-2"
        value={text}
        placeholder={t('work.page.parent.placeholder')}
        onChange={(event) => setText(event.target.value)}
        aria-controls={`${id}-list`}
        data-testid={`${prefix}.search`}
      />
      <ul
        id={`${id}-list`}
        className="flex flex-col gap-1"
        aria-label={t('work.page.parent.candidates', { task })}
        aria-busy={searching || page.status === 'loading'}
        data-testid={`${prefix}.candidates`}
      >
        {candidates.map((candidate) => (
          <li key={candidate.task_id}>
            <Candidate row={candidate} onChoose={onChoose} prefix={prefix} />
          </li>
        ))}
      </ul>
      <p className="text-sm text-theme-text-body" data-testid={`${prefix}.status`}>
        {statusText}
      </p>
      {/* the live region says a search once it settled, never "Searching" with every key */}
      <LiveRegion text={announced} testId={`${prefix}.announce`} />
      {numberFailed !== null && (
        <button
          type="button"
          className="min-h-11 self-start rounded border border-theme-border px-4 text-sm text-theme-text"
          onClick={() => {
            // the button goes while the number is read again: the focus waits on the search field, never the body
            input.current?.focus();
            setNumbered(null);
            setNumberRound((value) => value + 1);
          }}
          data-testid={`${prefix}.number.retry`}
        >
          {t('work.page.parent.retry')}
        </button>
      )}
      {reads && (
        <ScanWords
          said={
            page.next === null && page.status === 'ready'
              ? t('work.page.parent.all')
              : t('work.page.parent.searched', { count: formatNumber(page.ids.length, locale) })
          }
          failed={
            page.status === 'error'
              ? { text: t('work.page.parent.failed', { reason: error(page.code).title }), code: page.code }
              : null
          }
          onRetry={() => {
            // the button goes while the page is read again: the focus waits on the search field, never the body
            input.current?.focus();
            further();
          }}
          testId={`${prefix}.scan`}
        />
      )}
      <div className="flex flex-wrap gap-2">
        {onRemove !== null && (
          <button
            type="button"
            className="min-h-11 rounded border border-theme-border px-4 text-sm"
            onClick={onRemove}
            data-testid={`${prefix}.remove`}
          >
            {t('work.page.parent.remove')}
          </button>
        )}
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-4 text-sm"
          onClick={onClose}
          data-testid={`${prefix}.cancel`}
        >
          {t('work.page.parent.cancel')}
        </button>
      </div>
    </div>
  );
}

/** One task the picker offers: its key before its title. */
function Candidate({
  row,
  onChoose,
  prefix,
}: {
  readonly row: TaskRow;
  readonly onChoose: (parent: TaskRow) => void;
  readonly prefix: string;
}) {
  const words = useTaskWords(row);
  return (
    <button
      type="button"
      className="min-h-11 w-full rounded border border-theme-border px-2 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus [overflow-wrap:anywhere]"
      onClick={() => onChoose(row)}
      data-testid={`${prefix}.candidate`}
      data-task={row.task_id}
    >
      {words}
    </button>
  );
}

const noRow = (): null => null;

/** The parent of `row` with its picker for a writer (module comment). */
export function ParentField({ row, writer }: { readonly row: WorkRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const own = useOwnType(row.org_id, ownTypeId(row));
  const level = levelOf(row, own);
  const above = PARENT_LEVEL[level];
  const parentId = row.parent_id ?? null;
  const parent = useStore(
    parentId === null ? noRow : (state: StoreState) => state.tasks.tasks[parentId] ?? null,
    app.store,
  );
  // a parent the store does not hold is read (a tree lives in one workgroup: its reader reads it); a failed read is
  // said with "Try again", never left as "loading"
  const [unread, setUnread] = useState<{ readonly parent: string; readonly code: string } | null>(null);
  const [parentRound, setParentRound] = useState(0);
  // "Read the parent again" stays while the parent is read again (focusable, ignoring activation), so its focus never
  // falls to the body; once the parent arrives, the focus it had goes to the parent's link
  const [rereading, setRereading] = useState(false);
  const link = useRef<HTMLAnchorElement>(null);
  const missing = parentId !== null && parent === null;
  useEffect(() => {
    if (!missing) return;
    let live = true;
    loadTask(app.tasks, parentId!).then(
      () => undefined,
      (failure: unknown) => {
        if (!live) return;
        setUnread({ parent: parentId, code: sendErrorCode(failure) });
        setRereading(false);
      },
    );
    return () => {
      live = false;
    };
  }, [app, parentId, missing, parentRound]);
  const parentFailed = unread !== null && unread.parent === parentId && parent === null ? unread.code : null;
  const retried = useRef(false);
  useEffect(() => {
    if (parent === null || !retried.current) return;
    // the parent arrived after a retry: the retry's focus, lost with its button, goes to the parent's link
    retried.current = false;
    focusBack(link.current);
  }, [parent]);
  const types = useStore(
    writer ? (state: StoreState) => state.work.types[row.org_id] ?? NO_TYPES : () => NO_TYPES,
    app.store,
  );
  const [picking, setPicking] = useState(false);
  useEffect(() => {
    if (picking) void loadTypes(app.tasks, row.org_id);
  }, [app, picking, row.org_id]);
  const button = useRef<HTMLButtonElement>(null);
  const task = useTaskWords(row);
  const { pending, refused, said, write, dismiss } = useFieldWrite(row);
  if (above === null) {
    return (
      <DetailItem label={t('work.page.parent.label')} testId="task.parent">
        <span className="text-theme-text-muted">{t('work.page.parent.epic')}</span>
      </DetailItem>
    );
  }
  const close = () => {
    setPicking(false);
    button.current?.focus();
  };
  const change = (next: TaskRow | null, name: string) => {
    close();
    void write(
      { parent_id: next === null ? null : next.task_id },
      {
        pending:
          next === null
            ? t('work.page.parent.removing', { task })
            : t('work.page.parent.pending', { task, parent: name }),
        accepted:
          next === null
            ? t('work.page.parent.removed', { task })
            : t('work.page.parent.accepted', { task, parent: name }),
        refused: (found) =>
          refusedText(t, found, task, name, 'field', {
            hierarchy: next === null ? 'work.page.parent.refused.removed' : 'work.page.parent.refused.hierarchy',
          }),
      },
      () => button.current,
    );
  };
  return (
    <DetailItem label={t('work.page.parent.label')} testId="task.parent">
      {parentId === null ? (
        <span className="text-theme-text-muted" data-testid="task.parent.none">
          {t('work.page.parent.none')}
        </span>
      ) : parentFailed !== null ? (
        <span className="flex flex-wrap items-center gap-2 text-theme-danger-text" data-code={parentFailed}>
          <span data-testid="task.parent.failed">
            {t('work.page.parent.unread', { reason: error(parentFailed).title })}
          </span>
          <button
            type="button"
            className="min-h-11 rounded border border-theme-border px-4 text-sm text-theme-text aria-disabled:cursor-progress"
            aria-disabled={rereading || undefined}
            onClick={() => {
              if (rereading) return;
              retried.current = true;
              setRereading(true);
              setParentRound((round) => round + 1);
            }}
            data-testid="task.parent.retry"
          >
            {t('work.page.parent.read-again')}
          </button>
        </span>
      ) : parent === null ? (
        // the parent's row is being read
        <span className="text-theme-text-muted" data-testid="task.parent.unread">
          {t('tasks.title.loading')}
        </span>
      ) : (
        <ParentLink parent={parent} linkRef={link} />
      )}
      {writer && (
        <button
          ref={button}
          type="button"
          className="min-h-11 rounded border border-theme-border px-4 text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:cursor-progress"
          aria-expanded={picking}
          aria-disabled={pending || undefined}
          aria-label={`${t('work.page.parent.change')} – ${task}`}
          onClick={() => {
            if (!pending) setPicking((was) => !was);
          }}
          data-testid="task.parent.change"
        >
          {t('work.page.parent.change')}
        </button>
      )}
      {pending && <PendingMark testId="task.parent.pending" />}
      {picking && (
        <ParentPicker
          scope={{ org: row.org_id, wg: row.wg_id, task: row.task_id, words: task }}
          level={above}
          types={types.types}
          onChoose={(next) => change(next, taskWords(app.store.getState(), next, t('tasks.title.loading')))}
          onRemove={parentId !== null && level !== 'subtask' ? () => change(null, t('work.page.parent.none')) : null}
          onClose={close}
        />
      )}
      {refused !== null && (
        <RefusalBox
          text={refused.text}
          reason={refused.refused.reason}
          onDismiss={() => {
            dismiss();
            button.current?.focus();
          }}
          testId="task.parent.refused"
        />
      )}
      <LiveRegion text={said.text} round={said.round} testId="task.parent.live" />
    </DetailItem>
  );
}
