// The parent of a task in the detail column of the task page, with its picker (ADR-906 section 2, "Hierarchy in three
// levels"; work package WM-08). The parent is shown as the shared part that names a task - its key before its title -
// and links to it; an epic has none. A writer changes it in the picker: the hub's tasks one level above in the task's
// workgroup (`core/work/parents.ts`), found by a key (resolved through the hub), by a number (the hub's query) or by a
// word of the title (over the tasks read, which the hub bounds by pages; "Search further" reads one more page, with
// the number of tasks searched), and "Remove the parent" where the level allows none. The hub judges the choice again
// (`409 conflict`, `hierarchy`), which the field says in words. The picker never lists a task the reader cannot read:
// every row it shows is one the hub answered to this reader.
//
// Focus: opening the picker gives the focus to its search field; Escape, "Cancel" and a choice close it and give the
// focus back to "Change the parent", which keeps it while the write waits and after the hub's answer.
import { type KeyboardEvent, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { selectTaskRows } from '../../../../core/attention/view';
import { formatNumber } from '../../../../core/i18n';
import type { OrgTypes } from '../../../../core/store/slices/work';
import type { StoreState } from '../../../../core/store/store';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../../core/tasks/send';
import { queryPage } from '../../../../core/work/children';
import { taskWords } from '../../../../core/work/label';
import type { Level } from '../../../../core/work/codes';
import type { WorkRow } from '../../../../core/work/naming';
import {
  levelOf,
  PARENT_LEVEL,
  PARENT_PAGE,
  PARENT_PAGES,
  parentQuery,
  typedNumber,
} from '../../../../core/work/parents';
import { pullTaskRows } from '../../../../core/work/rows';
import { loadTypes } from '../../../../core/work/types';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { PendingMark } from '../../../work/DragDrop';
import { useOwnType } from '../../../work/hooks';
import { TaskKey, useTaskLabel } from '../../../work/TaskName';
import { useRowInfo, useTitle, useTitles } from '../../tasks/hooks';
import { DetailItem, RefusedNote, refusedText, Said, useTaskWords } from './parts';
import { useFieldWrite } from './useFieldWrite';
import { useKeyLookup } from './useKeyLookup';
import '../../../../core/i18n/lazy/work';

const NO_TYPES: OrgTypes = { status: 'loading', types: {} };

/** The parent as a link: its key before its title. */
function ParentLink({ parent }: { readonly parent: TaskRow }) {
  const words = useTaskWords(parent);
  const { t } = useI18n();
  const title = useTitle(parent);
  return (
    <Link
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

type Page =
  | {
      readonly status: 'loading';
      readonly ids: readonly string[];
      readonly next: string | null;
      readonly pages: number;
    }
  | {
      readonly status: 'error';
      readonly code: string;
      readonly ids: readonly string[];
      readonly next: string | null;
      readonly pages: number;
    }
  | { readonly status: 'ready'; readonly ids: readonly string[]; readonly next: string | null; readonly pages: number };

/** The picker of a new parent (module comment). */
function Picker({
  row,
  level,
  types,
  onChoose,
  onRemove,
  onClose,
}: {
  readonly row: WorkRow;
  readonly level: Level;
  readonly types: OrgTypes['types'];
  readonly onChoose: (parent: TaskRow) => void;
  readonly onRemove: (() => void) | null;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const id = useId();
  const task = useTaskWords(row);
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const number = typedNumber(text);
  const lookup = useKeyLookup(row.org_id, text);
  // the pages of the tasks one level above, and a number's own read
  const [page, setPage] = useState<Page>({ status: 'loading', ids: [], next: null, pages: 0 });
  const [numbered, setNumbered] = useState<{ number: number; ids: readonly string[] } | null>(null);
  const [round, setRound] = useState(0);
  // the cursor of the next page: a further page is read on request (`round`), never because the cursor changed
  const cursor = useRef<string | null>(null);
  useEffect(() => input.current?.focus(), []);
  const query = useMemo(() => parentQuery(row.task_id, level, types), [row.task_id, level, types]);
  useEffect(() => {
    let live = true;
    queryPage(app.tasks, row.wg_id, { query, before: cursor.current, limit: PARENT_PAGE }).then(
      (found) => {
        if (!live) return;
        cursor.current = found.next;
        setPage((was) => ({
          status: 'ready',
          ids: [...was.ids, ...found.ids],
          next: found.next,
          pages: was.pages + 1,
        }));
      },
      (failure: unknown) => live && setPage((was) => ({ ...was, status: 'error', code: sendErrorCode(failure) })),
    );
    return () => {
      live = false;
    };
  }, [app, row.wg_id, query, round]);
  useEffect(() => {
    if (number === null) return;
    let live = true;
    const timer = setTimeout(() => {
      queryPage(app.tasks, row.wg_id, { query: parentQuery(row.task_id, level, types, number), before: null, limit: 1 })
        .then((found) => live && setNumbered({ number, ids: found.ids }))
        .catch(() => live && setNumbered({ number, ids: [] }));
    }, 250);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [app, row.wg_id, row.task_id, level, types, number]);
  const pageRows = useStore(
    useMemo(() => selectTaskRows(page.ids), [page.ids]),
    app.store,
  );
  useTitles(pageRows);
  const info = useRowInfo(pageRows);
  const numberRows = useStore(
    useMemo(
      () => selectTaskRows(numbered !== null && numbered.number === number ? numbered.ids : []),
      [numbered, number],
    ),
    app.store,
  );
  useTitles(numberRows);
  const own = (candidate: WorkRow) =>
    levelOf(candidate, candidate.issue_type === 'custom' ? (types[candidate.type_id ?? ''] ?? null) : null);
  const words = text.trim().toLowerCase();
  const candidates: readonly TaskRow[] =
    lookup.status === 'found'
      ? lookup.row.wg_id === row.wg_id && lookup.row.task_id !== row.task_id && own(lookup.row) === level
        ? [lookup.row]
        : []
      : number !== null
        ? numberRows
        : lookup.status !== 'none'
          ? []
          : pageRows
              .filter((candidate) => {
                const title = info.get(candidate.task_id)?.title;
                return words === '' || (title?.status === 'verified' && title.text.toLowerCase().includes(words));
              })
              .slice(0, 8);
  const notAbove = lookup.status === 'found' && candidates.length === 0;
  const searching =
    lookup.status === 'resolving' || (number !== null && (numbered === null || numbered.number !== number));
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    onClose();
  };
  return (
    <div
      className="flex w-full min-w-0 flex-col gap-2 rounded border border-theme-border bg-theme-surface p-2"
      onKeyDown={onKey}
      data-testid="task.parent.picker"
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
        data-testid="task.parent.search"
      />
      <ul
        id={`${id}-list`}
        className="flex flex-col gap-1"
        aria-label={t('work.page.parent.candidates', { task })}
        aria-busy={searching || page.status === 'loading'}
        data-testid="task.parent.candidates"
      >
        {candidates.map((candidate) => (
          <li key={candidate.task_id}>
            <Candidate row={candidate} onChoose={onChoose} />
          </li>
        ))}
      </ul>
      <p className="text-sm text-theme-text-body" role="status" data-testid="task.parent.status">
        {lookup.status === 'missed'
          ? t(`work.key.${lookup.reason}`, { key: lookup.key })
          : notAbove
            ? t('work.page.parent.not-above', { key: lookup.key })
            : lookup.status === 'found' && lookup.former
              ? t('work.page.parent.former', { key: lookup.key })
              : searching || (candidates.length === 0 && page.status === 'loading')
                ? t('work.page.parent.searching')
                : candidates.length === 0
                  ? t('work.page.parent.no-match')
                  : ''}
      </p>
      {lookup.status === 'none' && number === null && (
        <div className="flex flex-wrap items-center gap-2 text-sm text-theme-text-muted" data-testid="task.parent.scan">
          {page.status === 'error' ? (
            <span className="text-theme-danger-text" data-code={page.code}>
              {t('work.page.parent.failed', { reason: error(page.code).title })}
            </span>
          ) : (
            <span>
              {page.next === null && page.status === 'ready'
                ? t('work.page.parent.all')
                : t('work.page.parent.searched', { count: formatNumber(page.ids.length, locale) })}
            </span>
          )}
          {(page.status === 'error' || (page.next !== null && page.pages < PARENT_PAGES)) && (
            <button
              type="button"
              className="min-h-11 rounded border border-theme-border px-3 text-theme-text"
              disabled={page.status === 'loading'}
              onClick={() => {
                setPage((was) => ({ ...was, status: 'loading' }));
                setRound((value) => value + 1);
              }}
              data-testid="task.parent.further"
            >
              {t('work.page.parent.further')}
            </button>
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        {onRemove !== null && (
          <button
            type="button"
            className="min-h-11 rounded border border-theme-border px-3 text-sm"
            onClick={onRemove}
            data-testid="task.parent.remove"
          >
            {t('work.page.parent.remove')}
          </button>
        )}
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-3 text-sm"
          onClick={onClose}
          data-testid="task.parent.cancel"
        >
          {t('work.page.parent.cancel')}
        </button>
      </div>
    </div>
  );
}

/** One task the picker offers: its key before its title. */
function Candidate({ row, onChoose }: { readonly row: TaskRow; readonly onChoose: (parent: TaskRow) => void }) {
  const words = useTaskWords(row);
  return (
    <button
      type="button"
      className="min-h-11 w-full rounded border border-theme-border px-2 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus [overflow-wrap:anywhere]"
      onClick={() => onChoose(row)}
      data-testid="task.parent.candidate"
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
  const { t } = useI18n();
  const own = useOwnType(row.org_id, row.issue_type === 'custom' ? (row.type_id ?? null) : null);
  const level = levelOf(row, own);
  const above = PARENT_LEVEL[level];
  const parentId = row.parent_id ?? null;
  const parent = useStore(
    parentId === null ? noRow : (state: StoreState) => state.tasks.tasks[parentId] ?? null,
    app.store,
  );
  // a parent the store does not hold is read once per sign-in (a tree lives in one workgroup: its reader reads it)
  useEffect(() => {
    if (parentId !== null && parent === null) pullTaskRows(app.tasks, [parentId]);
  }, [app, parentId, parent]);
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
  const label = useTaskLabel(row);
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
        pending: t('work.dnd.pending', { task, target: name }),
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
      ) : parent === null ? (
        // the parent's row is read (`pullTaskRows`): a tree lives in one workgroup, so its reader reads it
        <span className="text-theme-text-muted" data-testid="task.parent.unread">
          {t('tasks.title.loading')}
        </span>
      ) : (
        <ParentLink parent={parent} />
      )}
      {writer && (
        <button
          ref={button}
          type="button"
          className="min-h-11 rounded border border-theme-border px-3 text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:cursor-progress"
          aria-expanded={picking}
          aria-disabled={pending || undefined}
          aria-label={
            label === null || label.kind === 'none'
              ? t('work.page.parent.change')
              : `${t('work.page.parent.change')} – ${label.text}`
          }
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
        <Picker
          row={row}
          level={above}
          types={types.types}
          onChoose={(next) => change(next, taskWords(app.store.getState(), next, t('tasks.title.loading')))}
          onRemove={parentId !== null && level !== 'subtask' ? () => change(null, t('work.page.parent.none')) : null}
          onClose={close}
        />
      )}
      {refused !== null && (
        <RefusedNote
          text={refused.text}
          reason={refused.refused.reason}
          onDismiss={() => {
            dismiss();
            button.current?.focus();
          }}
          testId="task.parent.refused"
        />
      )}
      <Said said={said} testId="task.parent.live" />
    </DetailItem>
  );
}
