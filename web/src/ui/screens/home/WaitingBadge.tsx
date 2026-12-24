// The red count of the entry Home (`Badge.tsx`, 06-web.md section 4.0): the hub's number of the reader's tasks that wait
// for them - the same list and number as Home's card "Waiting for you" (`WAITING_KEY`). Loaded lazily by the badge: the
// counters of the task list and the task modules they use are no part of the first load (the initial JS budget,
// `web/build/budget.ts`); until they are there the badge shows what it shows before the hub's number arrives - nothing.
// While the hub counts the tasks again (KEPT-COUNTS `counting`) it shows a grey dash instead (`PendingCount`), which
// does not read as zero and names no earlier number.
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { OrgState } from '../../../core/log/state';
import type { StoreState } from '../../../core/store';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import { useTaskCounts } from '../tasks/TaskCounters';
import { PendingCount, RedCount } from './RedCount';
import { WAITING_KEY } from './waiting';

/** The hub's number of Home's card "Waiting for you" (module comment), read once the organization's log is verified -
 *  as the card is - and with the card's workgroups, so it is read with the page and again whenever a row of them
 *  changes; a read before the log is there could be refused or answered before the organization is known, and nothing
 *  would read it again. */
export default function WaitingCount({ org }: { readonly org: string }) {
  const { state, userId } = useOrgView(org);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((value) => value + 1), []);
  if (state === null || userId === null) return null;
  // a read that failed is tried again after `RETRY_MS` (a new figure reads anew), never left at nothing until a reload
  // a new figure per organization: an organization that becomes active (joined after the page loaded, switched to)
  // starts with its own read, never the figure of the one before
  return <WaitingFigure key={`${org} ${attempt}`} org={org} state={state} userId={userId} onFailed={retry} />;
}

/** A selector of what the red count depends on among the loaded task rows of `org` (a text, so it changes only when a
 *  row of the organization appears or its state, status, person or owner changes). */
export function orgRows(org: string): (state: StoreState) => string {
  return (state) =>
    Object.values(state.tasks.tasks)
      .filter((row) => row.org_id === org)
      .map((row) => `${row.task_id}:${row.state}:${row.status ?? ''}:${row.assignee_id ?? ''}:${row.owner_id}`)
      .sort()
      .join();
}

/** How long the red count of Home waits before it reads a failed count again. */
export const RETRY_MS = 5_000;

function WaitingFigure(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly onFailed: () => void;
}) {
  const { org, state, userId, onFailed } = props;
  const { t } = useI18n();
  const wgs = useMemo(() => readableWorkgroups(state, userId), [state, userId]);
  const { app } = useAppEnv();
  // read again whenever the organization's log grows (a membership, a workgroup) or one of its task rows changes - a
  // new task, its state, its person -, wherever in the app the row arrived, not only for the rows of the card's list
  const rows = useStore(
    useMemo(() => orgRows(org), [org]),
    app.store,
  );
  const loaded = useTaskCounts([org], WAITING_KEY, [], wgs, [], `${state.seq} ${rows}`);
  useEffect(() => {
    if (!loaded.failed) return undefined;
    const timer = setTimeout(onFailed, RETRY_MS);
    return () => clearTimeout(timer);
  }, [loaded.failed, onFailed]);
  // while the hub counts the tasks again (KEPT-COUNTS) no badge would read as zero: a quiet mark says it is counting
  if (loaded.counting !== undefined && !loaded.failed) return <PendingCount phrase={t('tasks.dashboard.counting')} />;
  const count = loaded.counts?.total ?? 0;
  return <RedCount count={count} phrase={t('attention.badge.waiting', { count })} />;
}
