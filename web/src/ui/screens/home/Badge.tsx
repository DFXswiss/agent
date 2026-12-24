// The red counts of the navigation (06-web.md section 4.0, the prototype's `.count.attn`). On the entry Home
// (`AttentionBadge`), in both states of the switch `start_net_free`: the hub's number of the reader's tasks that wait for
// them - the same list and number as Home's card "Waiting for you" (`WAITING_KEY`: "My tasks" in the states "Waiting"
// and "Waiting for merge"), which Home shows in both states, so the badge and the card never disagree. That number is
// read with the counters of the task list, which the first load does not carry (the initial JS budget,
// `web/build/budget.ts`): the navigation that shows these badges loads with the first signed-in screen
// (`ui/shell/layout.tsx`), so `WaitingBadge.tsx` comes with it and shows nothing until the hub's number arrives. While the hub has the start page of net free on (ADR-1189), the entry "Tasks" also carries the
// number of the tasks waiting for a decision of the user (`TasksAttentionBadge`, `needs_decision_mine` of the counters),
// whose landing page lists them under the situation "Waiting for me" (`?situation=mine`). Nothing while a number is
// zero or unknown, and a grey dash while the hub counts the tasks of the entry Home again (KEPT-COUNTS,
// `WaitingBadge.tsx`); shown in the sidebar, on the icon of the icon rail and in the phone's bottom bar.
import { startNetFreeOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useSummary } from './hooks';
import { useI18n } from '../../i18n';
import { RedCount } from './RedCount';
import WaitingCount from './WaitingBadge';

function DecisionCount({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const summary = useSummary(org);
  const count = summary === null ? 0 : summary.needs_decision_mine;
  return <RedCount count={count} phrase={t('attention.badge', { count })} />;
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
