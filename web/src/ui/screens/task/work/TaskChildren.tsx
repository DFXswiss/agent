// The children of a task on the task page, with their progress (ADR-906 sections 2, 3 and 10; work package WM-08):
// the progress is the hub's count of the per-reader object (the shared `ProgressBar`), the rows are the hub's first
// `CHILDREN_SHOWN` children by rank (`core/work/children.ts`), each with the shared parts - type icon, the key before
// the title as the link to the child, the status lozenge, the person's avatar, the progress of its own children - and
// "Show all {n} children" leads to the full list on its sub-page (calm pages C3 and C4; D-906-5). A child the reader
// cannot read is neither listed nor counted: every row and figure is the hub's answer to this reader (invariant 2).
//
// A writer moves a child up or down among the shown ones by anchor (`POST /v1/tasks/rank`), a move of the shared drag and
// drop of work management (`ui/work/DragDrop.tsx`, `useDragDrop`): the child waits at its place with the pending mark
// until the hub answers, then the list is read again and shows the hub's order - the moved child at its new place, or
// at its old one with the refusal in words beside the list (`Refusal`). Its focus rule gives the arrow the move came
// from the focus at the child's new place, also after "Dismiss" (the first child's link where the child is no longer
// listed), and its live region says each event once (`Announcer`). A sub-task holds no children: it shows no section.
//
// A task moved to another topic answers first, and its sub-tasks follow in a job of the hub (inventory V39,
// `core/work/follow.ts`): while they follow, one calm line under the heading says how many are still to go, read again
// every `FOLLOW_POLL_MS` until the hub says the follow ended; a follow that failed says how many stayed behind and why.
// A finished follow, a task whose sub-tasks never followed it and a failed read show nothing (the children's own read
// says its failures). On a failed follow that left sub-tasks behind, a writer gets "Try again" beside the line
// (`POST /v1/tasks/{task}/follow/retry`): the hub's job takes the follow up again.
import {
  type ReactNode,
  type Ref,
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
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { Directory } from '../../../../core/tasks/directory';
import { sendErrorCode } from '../../../../core/tasks/send';
import { type Anchor, CHILDREN_SHOWN, loadChildren, rankTask, selectRowsOf } from '../../../../core/work/children';
import { HubError } from '../../../../core/net/signedFetch';
import { isRecord } from '../../../../core/registry';
import { FOLLOW_NOT_FAILED, FOLLOW_POLL_MS, type Follow, readFollow, retryFollow } from '../../../../core/work/follow';
import { ownTypeId, type WorkRow } from '../../../../core/work/naming';
import { levelOf } from '../../../../core/work/parents';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { Avatar } from '../../../work/Avatar';
import { isPending } from '../../../../core/work/dnd';
import { Announcer, PendingMark, Refusal, useDragDrop } from '../../../work/DragDrop';
import { useOwnType, useReader } from '../../../work/hooks';
import { Progress, ProgressBar } from '../../../work/Progress';
import { TaskKey } from '../../../work/TaskName';
import { RowLozenge, RowTypeIcon } from '../../../work/TicketParts';
import { useTitle, useTitles } from '../../tasks/hooks';
import { taskWords } from '../../../../core/work/label';
import { focusBack, useTaskWords } from './parts';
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
    /** The ref of an arrow: the focus rule of the drag and drop finds it at the child's new place. */
    readonly control: (step: Step) => Ref<HTMLButtonElement>;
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
      ref={moves!.control(step)}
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

/**
 * A line of the follow that a retry may give the focus. When it leaves while it holds the focus - the follow ended with
 * nothing left to show -, the focus goes to `keep`, an element that stays (the children's section), once the line is
 * gone and only while the focus fell to the body: never to the body, and never away from where the person put it
 * (06-web.md, "Focus and announcements"; as `ReadState` hands it to the page's heading).
 */
function HeldLine({
  line,
  keep,
  state,
  className,
  children,
}: {
  readonly line: RefObject<HTMLParagraphElement>;
  readonly keep: RefObject<HTMLElement>;
  readonly state: 'left' | 'running';
  readonly className: string;
  readonly children: ReactNode;
}) {
  useLayoutEffect(() => {
    // both are mounted: the line now, the section with the page, before the follow's first answer shows a line
    const node = line.current!;
    const stays = keep.current;
    return () => {
      if (node.contains(document.activeElement)) setTimeout(() => focusBack(stays));
    };
  }, [line, keep]);
  return (
    <p
      ref={line}
      tabIndex={-1}
      className={className}
      role="status"
      data-testid="task.children.follow"
      data-state={state}
    >
      {children}
    </p>
  );
}

/** What "Try again" on a failed follow is doing: nothing, sending, or refused with its words. */
type Retry = { readonly phase: 'idle' | 'sending' } | { readonly phase: 'refused'; readonly text: string };

/**
 * The follow of the sub-tasks of `task` after its move to `topic` (module comment): one calm line, or nothing. On a
 * failed follow with sub-tasks left behind a `writer` (the right of a move of the task) gets "Try again", which asks
 * the hub to take the follow up again (`retryFollow`); the button waits while it is sent, the refusal stays beside it
 * in words, and the hub's answer becomes the line, read again while the follow runs. The focus the button had goes to
 * that line, or to `keep` where there is none (`HeldLine`).
 */
export function FollowLine({
  task,
  topic,
  writer = false,
  keep,
}: {
  readonly task: string;
  readonly topic: string | null;
  readonly writer?: boolean;
  /** An element that stays while the line comes and goes: it takes the focus a leaving line or button had. */
  readonly keep: RefObject<HTMLElement>;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const [found, setFound] = useState<Follow | null>(null);
  const [round, setRound] = useState(0);
  const [retry, setRetry] = useState<Retry>({ phase: 'idle' });
  const live = useRef(true);
  // after a retry the focus goes from the button, which leaves with the failed state, to the line that replaced it, or
  // to `keep` when the follow ended at once and no line is shown
  const line = useRef<HTMLParagraphElement>(null);
  const retried = useRef(false);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  useEffect(() => {
    if (!retried.current) return;
    retried.current = false;
    // only a focus that fell to the body with the button moves: one the person moved meanwhile stays
    focusBack(line.current ?? keep.current);
  }, [found, keep]);
  useEffect(() => {
    let current = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = () => {
      readFollow(app.tasks, task).then(
        (next) => {
          if (!current) return;
          setFound(next);
          if (next?.state === 'running') timer = setTimeout(read, FOLLOW_POLL_MS);
        },
        () => current && setFound(null),
      );
    };
    read();
    return () => {
      current = false;
      clearTimeout(timer);
    };
    // a move of the task (its topic) starts a new follow, and so does a retry (`round`): read again
  }, [app, task, topic, round]);
  const again = () => {
    if (retry.phase === 'sending') return;
    setRetry({ phase: 'sending' });
    retryFollow(app.tasks, task).then(
      (next) => {
        if (!live.current) return;
        setRetry({ phase: 'idle' });
        retried.current = true;
        setFound(next);
        if (next.state === 'running') setRound((value) => value + 1);
      },
      (failure: unknown) => {
        if (!live.current) return;
        const code = sendErrorCode(failure);
        const stale =
          failure instanceof HubError && isRecord(failure.detail) && failure.detail.reason === FOLLOW_NOT_FAILED;
        setRetry({
          phase: 'refused',
          text: stale
            ? t('work.page.children.follow-retry-stale')
            : t('work.page.children.follow-retry-refused', { reason: error(code).title }),
        });
        // the follow as it is now: running again, done, or still failed
        setRound((value) => value + 1);
      },
    );
  };
  // nothing still to go - a follow that only sends the sub-tasks' frames (a move under another epic), or a failed one
  // whose sub-tasks all have the task's topic by now (each written to it) - shows no line; whatever the state says,
  // sub-tasks without the task's topic are never hidden (a `done` follow with some pending says how many)
  const refused =
    retry.phase === 'refused' ? (
      <p className="text-sm text-theme-danger-text" role="alert" data-testid="task.children.follow-retry-refused">
        {retry.text}
      </p>
    ) : null;
  if (found === null || found.pending === 0) return refused;
  const count = formatNumber(found.pending, locale);
  if (found.state === 'done') {
    return (
      <>
        <HeldLine line={line} keep={keep} state="left" className="text-sm text-theme-danger-text">
          {t('work.page.children.follow-left', { count, total: formatNumber(found.subtasks, locale) })}
        </HeldLine>
        {refused}
      </>
    );
  }
  if (found.state === 'running') {
    return (
      <>
        <HeldLine line={line} keep={keep} state="running" className="text-sm text-theme-text-muted">
          {t('work.page.children.follow-running', { count, total: formatNumber(found.subtasks, locale) })}
        </HeldLine>
        {refused}
      </>
    );
  }
  const sending = retry.phase === 'sending';
  return (
    <>
      <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text">
        <span role="status" data-testid="task.children.follow" data-state="failed">
          {t('work.page.children.follow-failed', {
            count,
            reason: t(`work.page.children.follow-reason.${found.reason!}`),
          })}
        </span>
        {writer && (
          <button
            type="button"
            className="min-h-11 rounded border border-theme-border px-4 text-theme-text aria-disabled:opacity-40"
            aria-label={t('work.page.children.follow-retry-name')}
            aria-disabled={sending || undefined}
            aria-busy={sending || undefined}
            onClick={again}
            data-testid="task.children.follow-retry"
          >
            {t('work.page.children.follow-retry')}
          </button>
        )}
      </p>
      {refused}
    </>
  );
}

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly ids: readonly string[] };

/** The first children of `task` by rank, as the hub answers them (a failed read is its error code). */
const readChildren = (context: Parameters<typeof loadChildren>[0], wg: string, task: string): Promise<Read> =>
  loadChildren(context, wg, task, null).then(
    (page): Read => ({ status: 'ready', ids: page.ids }),
    (failure: unknown): Read => ({ status: 'error', code: sendErrorCode(failure) }),
  );

/** The target of a move of a child: before or after the child the anchor names (`POST /v1/tasks/rank`). */
const anchorOf = (target: string): Anchor => {
  const [side, task] = target.split(' ') as [string, string];
  return side === 'before' ? { before: task } : { after: task };
};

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
  const list = useRef<HTMLOListElement>(null);
  const section = useRef<HTMLElement>(null);
  const subtask = level === 'subtask';
  const { task_id: taskId, wg_id: wg } = row;
  useEffect(() => {
    if (subtask) return;
    let live = true;
    void readChildren(app.tasks, wg, taskId).then((next) => live && setRead(next));
    return () => {
      live = false;
    };
  }, [app, taskId, wg, subtask, round]);
  // a child in words (its key before its title) for the live region and a refusal
  const words = (child: string) =>
    taskWords(app.store.getState(), app.store.getState().tasks.tasks[child]!, t('tasks.title.loading'));
  const drag = useDragDrop({
    // the arrows name their anchor: no handle or menu steps through targets here
    targets: NO_IDS,
    itemName: words,
    // the anchor itself: the children's own words name no target
    targetName: String,
    words: {
      pending: (child) => t('work.page.children.pending', { task: words(child) }),
      accepted: (child) => t('work.page.children.moved', { task: words(child) }),
    },
    // the hub's refusal of the place (`409`) in its words; any other failure said as one, with its reason
    refusal: {
      of: (failure) => {
        const code = sendErrorCode(failure);
        return { reason: code === 'conflict' ? 'rank' : code, conditions: [] };
      },
      text: (reason, _conditions, child) =>
        reason === 'rank'
          ? t('work.page.children.refused', { task: words(child) })
          : t('work.page.children.unmoved', { task: words(child), reason: error(reason).title }),
    },
    // the move resolves (or throws) once the list read again shows the hub's order: the focus rule finds the arrow
    // at the child's new place
    onMove: async (child, target) => {
      try {
        await rankTask(app.tasks, child, anchorOf(target));
      } finally {
        setRead(await readChildren(app.tasks, wg, taskId));
      }
    },
    // a child no longer listed: the first child's link, else (no child listed) the section itself
    focusFallback: () =>
      list.current?.querySelector<HTMLElement>('[data-testid="task.children.link"]') ?? section.current,
  });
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
  // "Read the children again" stays until the hub answers (a failure again keeps it, and its focus); once the children
  // are read it goes, and the focus it had goes to the section, never the body
  const retried = useRef(false);
  useEffect(() => {
    if (!retried.current || read.status === 'error') return;
    retried.current = false;
    focusBack(section.current);
  }, [read]);
  if (subtask) return null;
  // a move by anchor: up before the child above, down after the child below (the child's own place is its ID)
  const move = (child: TaskRow, step: Step, at: number) => {
    const target = step === 'up' ? `before ${ids[at - 1]!}` : `after ${ids[at + 1]!}`;
    drag.move(child.task_id, child.task_id, target, step);
  };
  const total = counts?.total ?? null;
  // the rows the list will show, as the hub counted them (0 while the count is not read)
  const expected = Math.min(total ?? 0, CHILDREN_SHOWN);
  return (
    <section
      ref={section}
      // focusable by the focus rule alone: where no child is listed any more after a refused move (`focusFallback`)
      tabIndex={-1}
      className="flex min-w-0 flex-col gap-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
      aria-labelledby={`${id}-heading`}
      data-testid="task.children"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={`${id}-heading`} className="text-sm font-semibold text-theme-text">
          {t('work.page.children.heading')}
        </h3>
        {counts !== null && counts.total > 0 && <ProgressBar counts={counts} testId="task.children.progress-all" />}
      </div>
      <FollowLine task={taskId} topic={row.topic_id ?? null} writer={writer} keep={section} />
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
            className="min-h-11 rounded border border-theme-border px-4 text-theme-text"
            onClick={() => {
              retried.current = true;
              setRound((value) => value + 1);
            }}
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
                        pending: isPending(drag.state, child.task_id),
                        busy: drag.state.phase === 'pending',
                        onMove: (step) => move(child, step, at),
                        control: (step) => drag.control(step, child.task_id),
                      }
                    : null
                }
              />
            </li>
          ))}
        </ol>
      )}
      <Refusal drag={drag} testId="task.children.refused" />

      {total !== null && total > CHILDREN_SHOWN && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-blue-800 underline"
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}/children`}
          data-testid="task.children.all"
        >
          {t('work.page.children.all', { count: formatNumber(total, locale) })}
        </Link>
      )}
      <Announcer drag={drag} testId="task.children.live" />
    </section>
  );
}

const NO_IDS: readonly string[] = [];
