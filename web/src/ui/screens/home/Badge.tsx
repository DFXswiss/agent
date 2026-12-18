// The red counts of the navigation (06-web.md section 4.0, the prototype's `.count.attn`). On the entry Home
// (`AttentionBadge`), in both states of the switch `start_net_free`: the hub's number of the reader's tasks that wait for
// them - the same list and number as Home's card "Waiting for you" (`WAITING_KEY`: "My tasks" in the states "Waiting"
// and "Waiting for merge"), which Home shows in both states, so the badge and the card never disagree. While the hub has
// the start page of net free on (ADR-1189), the entry "Tasks" also carries the number of the tasks waiting for a
// decision of the user (`TasksAttentionBadge`, `needs_decision_mine` of the counters), whose landing page lists them
// under the situation "Waiting for me" (`?situation=mine`). Nothing while a number is zero or unknown; shown in the
// sidebar, on the icon of the icon rail and in the phone's bottom bar.
import { badgeText } from '../../../core/attention/view';
import { startNetFreeOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { OrgState } from '../../../core/log/state';
import type { StoreState } from '../../../core/store';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { useOrgView } from '../tasks/hooks';
import { useTaskCounts } from '../tasks/TaskCounters';
import { WAITING_KEY } from './waiting';
import { useSummary } from './hooks';
import { useI18n } from '../../i18n';

/** The red count of an entry: the number, its phrase for screen readers. */
function RedCount({ count, phrase }: { readonly count: number; readonly phrase: string }) {
  if (count === 0) return null;
  return (
    <span
      // the prototype's red count (`.count.attn`): 18 px high, at least 20 px wide, 11 px semibold monospace on the red
      // pill; the red is the darker one, so the white figure keeps 4.5:1
      className="ml-1 inline-flex h-[18px] min-w-5 items-center justify-center rounded-full bg-red-700 px-1.5 font-mono text-[11px] font-semibold leading-none text-white"
      data-testid="shell.badge.attention"
      data-count={count}
    >
      <span aria-hidden="true">{badgeText(count)}</span>
      <span className="sr-only">{phrase}</span>
    </span>
  );
}

function DecisionCount({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const summary = useSummary(org);
  const count = summary === null ? 0 : summary.needs_decision_mine;
  return <RedCount count={count} phrase={t('attention.badge', { count })} />;
}

/** The hub's number of Home's card "Waiting for you" (module comment), read once the organization's log is verified -
 *  as the card is - and with the card's workgroups, so it is read with the page and again whenever a row of them
 *  changes; a read before the log is there could be refused or answered before the organization is known, and nothing
 *  would read it again. */
function WaitingCount({ org }: { readonly org: string }) {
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
  const count = loaded.counts?.total ?? 0;
  return <RedCount count={count} phrase={t('attention.badge.waiting', { count })} />;
}

/** The badge of the entry Home: the number of Home's card "Waiting for you", whatever the switch `start_net_free`
 *  says - Home shows that card in both states. */
export function AttentionBadge({ org }: { readonly org: string }) {
  return <WaitingCount org={org} />;
}

/** The badge of the entry "Tasks": while the start page of net free is on. */
export function TasksAttentionBadge({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const moved = useStore(startNetFreeOn, app.store);
  return moved ? <DecisionCount org={org} /> : null;
}
