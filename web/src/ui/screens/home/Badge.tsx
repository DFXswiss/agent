// The badge of the tasks that wait for a decision of the user (06-web.md section 4.0): the number of them
// (`needs_decision_mine` of the counters); nothing while it is zero or unknown. Shown in the sidebar, on the icon of the
// icon rail and in the phone's bottom bar, on the navigation entry Home (`AttentionBadge`). While the hub has the start
// page of net free on (`start_net_free`, ADR-1189) the start page lists no task, so the same badge stands on the entry
// "Tasks" instead (`TasksAttentionBadge`), whose landing page lists these tasks under the situation "Needs my decision"
// (`?situation=mine`, the same counter); never on both.
import { badgeText } from '../../../core/attention/view';
import { startNetFreeOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useSummary } from './hooks';
import { useI18n } from '../../i18n';

function DecisionCount({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const summary = useSummary(org);
  const count = summary === null ? 0 : summary.needs_decision_mine;
  if (count === 0) return null;
  return (
    <span
      className="ml-1 inline-flex min-w-5 items-center justify-center rounded-full bg-red-700 px-1 text-xs text-white"
      data-testid="shell.badge.attention"
      data-count={count}
    >
      <span aria-hidden="true">{badgeText(count)}</span>
      <span className="sr-only">{t('attention.badge', { count })}</span>
    </span>
  );
}

/** The badge of the entry Home: while the start page of net free is off. */
export function AttentionBadge({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const moved = useStore(startNetFreeOn, app.store);
  return moved ? null : <DecisionCount org={org} />;
}

/** The badge of the entry "Tasks": while the start page of net free is on. */
export function TasksAttentionBadge({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const moved = useStore(startNetFreeOn, app.store);
  return moved ? <DecisionCount org={org} /> : null;
}
