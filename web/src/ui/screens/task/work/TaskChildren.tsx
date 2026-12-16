// The children of a task on the task page, with their progress (ADR-906 sections 2, 3 and 10; work package WM-08):
// the progress is the hub's count of the per-reader object (the shared `ProgressBar`), the rows are the hub's first
// `CHILDREN_SHOWN` children by rank (`core/work/children.ts`), each with the shared parts - type icon, the key before
// the title as the link to the child, the status lozenge, the person's avatar, the progress of its own children - and
// "Show all {n} children" leads to the full list on its sub-page (calm pages C3 and C4; D-906-5). A child the reader
// cannot read is neither listed nor counted: every row and figure is the hub's answer to this reader (invariant 2).
//
// A writer moves a child up or down among the shown ones by anchor (`POST /v1/tasks/rank`): the child waits at its
// place with a pending mark until the hub answers, then the list is read again and shows the hub's order - the moved
// child at its new place, or at its old one with the refusal in words. The control the move came from keeps the focus
// at the child's new place. A sub-task holds no children: it shows no section.
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../../core/i18n';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { Directory } from '../../../../core/tasks/directory';
import { sendErrorCode } from '../../../../core/tasks/send';
import { type Anchor, CHILDREN_SHOWN, loadChildren, rankTask, selectRowsOf } from '../../../../core/work/children';
import { ownTypeId, type WorkRow } from '../../../../core/work/naming';
import { levelOf } from '../../../../core/work/parents';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { Avatar } from '../../../work/Avatar';
import { PendingMark } from '../../../work/DragDrop';
import { useOwnType, useReader } from '../../../work/hooks';
import { Progress, ProgressBar } from '../../../work/Progress';
import { TaskKey } from '../../../work/TaskName';
import { RowLozenge, RowTypeIcon } from '../../../work/TicketParts';
import { useTitle, useTitles } from '../../tasks/hooks';
import { taskWords } from '../../../../core/work/label';
import { RefusedNote, Said, useSaid, useTaskWords } from './parts';
import '../../../../core/i18n/lazy/work';

/** A move of a child: its arrow and what it asks the hub. */
type Step = 'up' | 'down';

/** One child: the shared parts of a row (module comment), with "Move up" and "Move down" for a writer. */
export function ChildRow({
  row,
  directory,
  moves,
}: {
  readonly row: TaskRow;
  readonly directory: Directory;
  /** The moves of a writer, null for a reader. */
  readonly moves: {
    readonly up: boolean;
    readonly down: boolean;
    readonly pending: boolean;
    readonly busy: boolean;
    readonly onMove: (step: Step) => void;
  } | null;
}) {
  const { t } = useI18n();
  const work = row as WorkRow;
  const title = useTitle(row);
  const text = title.status === 'verified' ? title.text : t('tasks.title.loading');
  const words = useTaskWords(row);
  const assignee = row.assignee_id ?? null;
  const arrow = (step: Step) => (
    <button
      type="button"
      className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-theme-text-muted hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:opacity-40"
      aria-label={t(`work.page.children.${step}`, { task: words })}
      aria-disabled={!moves![step] || moves!.busy || undefined}
      onClick={() => {
        if (moves![step] && !moves!.busy) moves!.onMove(step);
      }}
      data-testid={`task.children.${step}`}
      data-task={row.task_id}
    >
      <svg viewBox="0 0 16 16" className="h-4 w-4" aria-hidden="true" focusable="false">
        <path
          d={step === 'up' ? 'M4 10l4-4 4 4' : 'M4 6l4 4 4-4'}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      </svg>
    </button>
  );
  return (
    <>
      <RowTypeIcon row={work} testId="task.children.type" />
      <Link
        // at least 12rem: a narrow row wraps its parts below the title, never the title into a column of letters
        className="flex min-h-11 min-w-0 grow basis-48 items-center text-blue-800 underline [overflow-wrap:anywhere]"
        to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`}
        data-testid="task.children.link"
      >
        <span>
          <TaskKey row={row} />
          {text}
        </span>
      </Link>
      <span className="flex min-w-0 flex-wrap items-center gap-2">
        <RowLozenge row={work} testId="task.children.status" />
        {assignee !== null && (
          <Avatar userId={assignee} name={personName(t, directory, assignee)} testId="task.children.avatar" />
        )}
        <Progress task={row.task_id} testId="task.children.progress" />
        {moves?.pending && <PendingMark testId="task.children.pending" />}
        {moves !== null && (
          <>
            {arrow('up')}
            {arrow('down')}
          </>
        )}
      </span>
    </>
  );
}

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly ids: readonly string[] };

/** The children of `row` (module comment). */
export function TaskChildren({
  row,
  writer,
  directory,
}: {
  readonly row: WorkRow;
  readonly writer: boolean;
  readonly directory: Directory;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const id = useId();
  const own = useOwnType(row.org_id, ownTypeId(row));
  const level = levelOf(row, own);
  const reader = useReader(row.task_id);
  const counts = reader.status === 'ready' ? (reader.reader.children ?? null) : null;
  const [read, setRead] = useState<Read>({ status: 'loading' });
  const [round, setRound] = useState(0);
  const [moving, setMoving] = useState<string | null>(null);
  const [refused, setRefused] = useState<{ readonly text: string; readonly reason: string } | null>(null);
  const [said, say] = useSaid();
  const list = useRef<HTMLOListElement>(null);
  const wanted = useRef<{ readonly task: string; readonly step: Step } | null>(null);
  // the control the last move came from: "Dismiss" of its refusal gives the focus back to it (06-web.md 5.2e, 12.3a)
  const origin = useRef<{ readonly task: string; readonly step: Step } | null>(null);
  const subtask = level === 'subtask';
  const { task_id: taskId, wg_id: wg } = row;
  useEffect(() => {
    if (subtask) return;
    let live = true;
    loadChildren(app.tasks, wg, taskId, null).then(
      (page) => live && setRead({ status: 'ready', ids: page.ids }),
      (failure: unknown) => live && setRead({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, taskId, wg, subtask, round]);
  // a change of the children (the hub's count of the per-reader object, read again after a child's frame): the list is
  // read again - not at the first answer, which the list's own read already covers
  const countKey = counts === null ? null : `${counts.total} ${counts.todo} ${counts.inProgress} ${counts.completed}`;
  const seen = useRef<string | null>(null);
  useEffect(() => {
    if (countKey === null) return;
    if (seen.current !== null && seen.current !== countKey) setRound((value) => value + 1);
    seen.current = countKey;
  }, [countKey]);
  const ids = read.status === 'ready' ? read.ids : NO_IDS;
  const rows = useStore(
    useMemo(() => selectRowsOf(ids), [ids]),
    app.store,
  );
  useTitles(rows);
  // after a move the control it came from takes the focus at the child's new place
  useEffect(() => {
    const target = wanted.current;
    if (target === null || moving !== null) return;
    const control = list.current?.querySelector<HTMLElement>(
      `[data-testid="task.children.${target.step}"][data-task="${target.task}"]`,
    );
    if (control) {
      control.focus();
      wanted.current = null;
    }
  }, [rows, moving]);
  if (subtask) return null;
  const move = async (child: TaskRow, step: Step, at: number) => {
    const anchor: Anchor = step === 'up' ? { before: ids[at - 1]! } : { after: ids[at + 1]! };
    const words = taskWords(app.store.getState(), child, t('tasks.title.loading'));
    wanted.current = { task: child.task_id, step };
    origin.current = wanted.current;
    setRefused(null);
    setMoving(child.task_id);
    // each event said once, as every part does: pending, then moved or refused
    say(t('work.page.children.pending', { task: words }));
    try {
      await rankTask(app.tasks, child.task_id, anchor);
      say(t('work.page.children.moved', { task: words }));
    } catch (failure) {
      // the hub's refusal of the place (`409`) in its words; any other failure said as one, with its reason
      const code = sendErrorCode(failure);
      const text =
        code === 'conflict'
          ? t('work.page.children.refused', { task: words })
          : t('work.page.children.unmoved', { task: words, reason: error(code).title });
      setRefused({ text, reason: code === 'conflict' ? 'rank' : code });
      say(text);
    } finally {
      setMoving(null);
      setRound((value) => value + 1);
    }
  };
  const total = counts?.total ?? null;
  // the rows the list will show, as the hub counted them (0 while the count is not read)
  const expected = Math.min(total ?? 0, CHILDREN_SHOWN);
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-labelledby={`${id}-heading`} data-testid="task.children">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={`${id}-heading`} className="text-sm font-semibold text-theme-text">
          {t('work.page.children.heading')}
        </h3>
        {counts !== null && counts.total > 0 && <ProgressBar counts={counts} testId="task.children.progress-all" />}
      </div>
      {read.status === 'loading' && (
        <p className={expected > 0 ? 'sr-only' : 'text-sm text-theme-text-muted'} data-testid="task.children.loading">
          {t('work.page.children.loading')}
        </p>
      )}
      {read.status === 'loading' && expected > 0 && (
        // the space of the rows the hub counted, kept while they are read, so the page below does not jump (calm pages):
        // each row wraps as a child's row does - its type, its title of at least 12rem, then its status and the rest
        // (wider for a writer, with the arrows) - so it takes two lines where a narrow column wraps the child's row
        <ol
          className="flex min-w-0 flex-col divide-y divide-theme-border"
          aria-hidden="true"
          data-testid="task.children.skeleton"
        >
          {Array.from({ length: expected }, (_, at) => (
            <li
              key={at}
              className="flex min-w-0 flex-wrap items-center gap-x-2 py-1"
              data-testid="task.children.skeleton.row"
            >
              <span className="h-4 w-4 shrink-0 rounded bg-theme-surface-sunken" />
              <span className="min-h-11 grow basis-48 rounded bg-theme-surface-sunken" />
              <span
                className={`h-11 shrink-0 rounded bg-theme-surface-sunken ${writer ? 'w-64' : 'w-36'}`}
                data-testid="task.children.skeleton.parts"
              />
            </li>
          ))}
        </ol>
      )}
      {read.status === 'error' && (
        <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" data-code={read.code}>
          <span data-testid="task.children.failed">
            {t('work.page.children.failed', { reason: error(read.code).title })}
          </span>
          <button
            type="button"
            className="min-h-11 rounded border border-theme-border px-3 text-theme-text"
            onClick={() => setRound((value) => value + 1)}
            data-testid="task.children.retry"
          >
            {t('work.page.children.retry')}
          </button>
        </p>
      )}
      {read.status === 'ready' && rows.length === 0 && (
        <p className="text-sm text-theme-text-muted" data-testid="task.children.empty">
          {t('work.page.children.empty')}
        </p>
      )}
      {rows.length > 0 && (
        <ol ref={list} className="flex min-w-0 flex-col divide-y divide-theme-border" data-testid="task.children.list">
          {rows.map((child, at) => (
            <li
              key={child.task_id}
              className="flex min-w-0 flex-wrap items-center gap-x-2 py-1"
              data-testid="task.children.item"
              data-task={child.task_id}
            >
              <ChildRow
                row={child}
                directory={directory}
                moves={
                  writer
                    ? {
                        up: at > 0,
                        down: at < rows.length - 1,
                        pending: moving === child.task_id,
                        busy: moving !== null,
                        onMove: (step) => void move(child, step, at),
                      }
                    : null
                }
              />
            </li>
          ))}
        </ol>
      )}
      {refused !== null && (
        <RefusedNote
          text={refused.text}
          reason={refused.reason}
          onDismiss={() => {
            setRefused(null);
            // back to the arrow the refused move came from, where its child stands now; the child's link when the
            // child is no longer listed
            // (a refusal is only ever said for a move, so `origin` names it)
            const from = origin.current!;
            const control = list.current?.querySelector<HTMLElement>(
              `[data-testid="task.children.${from.step}"][data-task="${from.task}"]`,
            );
            (control ?? list.current?.querySelector<HTMLElement>('[data-testid="task.children.link"]'))?.focus();
          }}
          testId="task.children.refused"
        />
      )}
      {total !== null && total > CHILDREN_SHOWN && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-blue-800 underline"
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}/children`}
          data-testid="task.children.all"
        >
          {t('work.page.children.all', { count: formatNumber(total, locale) })}
        </Link>
      )}
      <Said said={said} testId="task.children.live" />
    </section>
  );
}

const NO_IDS: readonly string[] = [];
