// The red counts of the navigation (06-web.md section 4.0, the prototype's `.count.attn`). On the entry Home
// (`AttentionBadge`), in both states of the switch `start_net_free`: the hub's number of the reader's tasks that wait for
// them - the same list and number as Home's card "Waiting for you" (`WAITING_KEY`: "My tasks" in the states "Waiting"
// and "Waiting for merge"), which Home shows in both states, so the badge and the card never disagree. That number is
// read with the counters of the task list, which the first load does not carry (the initial JS budget,
// `web/build/budget.ts`): `WaitingBadge.tsx` is loaded lazily and shows nothing until then, as the badge does before the
// hub's number arrives. While the hub has the start page of net free on (ADR-1189), the entry "Tasks" also carries the
// number of the tasks waiting for a decision of the user (`TasksAttentionBadge`, `needs_decision_mine` of the counters),
// whose landing page lists them under the situation "Waiting for me" (`?situation=mine`). Nothing while a number is
// zero or unknown; shown in the sidebar, on the icon of the icon rail and in the phone's bottom bar.
import { lazy, Suspense } from 'react';
import { startNetFreeOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useSummary } from './hooks';
import { useI18n } from '../../i18n';
import { RedCount } from './RedCount';

const WaitingCount = lazy(() => import('./WaitingBadge'));

function DecisionCount({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const summary = useSummary(org);
  const count = summary === null ? 0 : summary.needs_decision_mine;
  return <RedCount count={count} phrase={t('attention.badge', { count })} />;
}

/** The badge of the entry Home: the number of Home's card "Waiting for you", whatever the switch `start_net_free`
 *  says - Home shows that card in both states. */
export function AttentionBadge({ org }: { readonly org: string }) {
  return (
    <Suspense fallback={null}>
      <WaitingCount org={org} />
    </Suspense>
  );
}

/** The badge of the entry "Tasks": while the start page of net free is on. */
export function TasksAttentionBadge({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const moved = useStore(startNetFreeOn, app.store);
  return moved ? <DecisionCount org={org} /> : null;
}
