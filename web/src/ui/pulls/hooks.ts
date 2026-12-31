// Hooks of the pull-request rows (KOR-48): the status of a linked pull request – the hub's row, read lazily
// (`core/pulls/hubState.readStatuses`) once a row is shown (`core/pulls/status.ts` batches the rows of a view into one
// read; ADR-1316 P2), never for a link the hub
// knows as merged or closed (its outcome, contracts/changes/PR-LINKS.md) nor for one whose kept state the hub calls
// current other than a conflict (`readsByItself`, PR-LIST-OPEN); the kept state shows while a read runs – the fix
// feedback and the
// review verdict from the task's operation events (pulled once per task while the pull request is open) with the fresh
// read after a fix, and the title of a linked task (its row loaded once when the browser does not hold it).
import { useEffect, useMemo } from 'react';
import { ensureTask } from '../../core/attention/load';
import { OPERATION_KINDS } from '../../core/operations/kinds';
import { type PullRef, pullKey } from '../../core/pulls/address';
import { type Fixed, selectFixed } from '../../core/pulls/fixed';
import { checkPulls, refreshAfterFix, type StatusTarget } from '../../core/pulls/status';
import { selectVerdict, type Verdict } from '../../core/pulls/verdict';
import { displayOf, type Ended, type PullDisplay, readsByItself, type Stored } from '../../core/pulls/view';
import { lastState, pullStatus, type PullStatus, unread } from '../../core/pulls/state';
import type { PullWatch } from '../../core/store/slices/pulls';
import { selectTitle, type Title } from '../../core/tasks/directory';
import { pullOnce } from '../../core/tasks/pull';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

export interface PullView {
  readonly status: PullStatus | null;
  readonly display: PullDisplay;
  readonly fixed: Fixed | null;
  /** The newest review verdict of the task on the pull request (`core/pulls/verdict.ts`). */
  readonly verdict: Verdict | null;
  /** The head commit of the newest read state, null before one was read. */
  readonly head: string | null;
}

const MISSING: Title = { status: 'missing' };

/** The status, display and fix of a pull request linked to `target.task` (module comment); `pull` null, a link whose
 *  address does not open: nothing is read, and what the hub stored of the link shows.
 *  `ended`: the hub's outcome of the link - such a pull request is shown with it and not read by itself. `kept`: the
 *  merge state the platform keeps (`watch`) - shown at once, and read by itself only when `readsByItself` says so,
 *  in the background (PR-LIST-OPEN). `stored`: what the hub holds of the link (`storedOf`). */
export function usePull(
  target: StatusTarget & { readonly task: string },
  pull: PullRef | null,
  ended: Ended | null,
  kept: PullWatch | null,
  stored: Stored | null,
): PullView {
  const { app } = useAppEnv();
  const { org, wg, task } = target;
  const repo = pull?.repo ?? null;
  const number = pull?.number ?? 0;
  // one object per pull request, whatever object the caller passes
  const ref = useMemo(() => (repo === null ? null : { repo, number }), [repo, number]);
  const status = useStore((state) => (ref === null ? null : pullStatus(state.pulls, wg, pullKey(ref))), app.store);
  const display = displayOf(ref, status, ended, kept, stored);
  const known = !readsByItself(ended, kept, stored);
  // the head branch of the newest checked state: the fix feedback stays while the state is read again
  const last = lastState(status);
  const headRef = last?.found === true ? last.head_ref : null;
  const live = display.kind === 'found' && display.conflict !== null;
  const select = useMemo(
    () => (ref === null ? () => null : selectFixed(wg, task, ref, headRef)),
    [wg, task, ref, headRef],
  );
  const fixed = useStore(select, app.store);
  const selectReview = useMemo(() => (ref === null ? () => null : selectVerdict(wg, task, ref)), [wg, task, ref]);
  const verdict = useStore(selectReview, app.store);
  const head = last?.found === true ? last.head_sha : null;
  const commit = fixed?.commit ?? null;
  useEffect(() => {
    if (ref !== null && unread(status) && !known) checkPulls(app.tasks, { org, wg, task }, [ref]);
  }, [app, org, wg, task, ref, status, known]);
  useEffect(() => {
    if (live) pullOnce(app.tasks, org, wg, { kinds: OPERATION_KINDS, task }).catch(() => 0);
  }, [app, org, wg, task, live]);
  useEffect(() => {
    if (ref !== null && commit !== null) refreshAfterFix(app.tasks, { org, wg, task }, ref, commit);
  }, [app, org, wg, task, ref, commit]);
  return { status, display, fixed, verdict, head };
}

/** The title of a task the row links to (module comment). */
export function useTaskTitle(task: string): Title {
  const { app } = useAppEnv();
  const row = useStore((state) => state.tasks.tasks[task], app.store);
  const select = useMemo(
    () => (row === undefined ? () => MISSING : selectTitle(row.wg_id, row.task_id, row.title_event_id)),
    [row],
  );
  const title = useStore(select, app.store);
  useEffect(() => {
    if (row === undefined) void ensureTask(app.tasks, task);
  }, [app, task, row]);
  useEffect(() => {
    if (row !== undefined && title.status === 'missing')
      pullOnce(app.tasks, row.org_id, row.wg_id, { kinds: ['task.meta'], task }).catch(() => 0);
  }, [app, task, row, title.status]);
  return title;
}
