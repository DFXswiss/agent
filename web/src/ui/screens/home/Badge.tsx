// The red counts of the navigation (06-web.md section 4.0, the prototype's `.count.attn`). On the entry Home
// (`AttentionBadge`): the hub's number of the reader's tasks that wait for them - the same list and number as Home's
// card "Waiting for you" (`WAITING_KEY`: "My tasks" in the states "Waiting" and "Waiting for merge"), so the badge and
// the card never disagree. While the hub has the start page of net free on (`start_net_free`, ADR-1189) the start page
// lists no task, and the entry "Tasks" carries the number of the tasks waiting for a decision of the user instead
// (`TasksAttentionBadge`, `needs_decision_mine` of the counters), whose landing page lists them under the situation
// "Waiting for me" (`?situation=mine`); never both. Nothing while the number is zero or unknown; shown in the sidebar,
// on the icon of the icon rail and in the phone's bottom bar.
import { badgeText } from '../../../core/attention/view';
import { startNetFreeOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useMemo } from 'react';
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

/** The hub's number of Home's card "Waiting for you" (module comment). */
function WaitingCount({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const wgs = useMemo(
    () => (state === null || userId === null ? [] : readableWorkgroups(state, userId)),
    [state, userId],
  );
  const count = useTaskCounts([org], WAITING_KEY, [], wgs).counts?.total ?? 0;
  return <RedCount count={count} phrase={t('attention.badge.waiting', { count })} />;
}

/** The badge of the entry Home: while the start page of net free is off. */
export function AttentionBadge({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const moved = useStore(startNetFreeOn, app.store);
  return moved ? null : <WaitingCount org={org} />;
}

/** The badge of the entry "Tasks": while the start page of net free is on. */
export function TasksAttentionBadge({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const moved = useStore(startNetFreeOn, app.store);
  return moved ? <DecisionCount org={org} /> : null;
}
