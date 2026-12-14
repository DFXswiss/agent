// The milestones a task belongs to, on its tab "Details" (ADR-1049 section 9, rule E-61): only the way to them - the
// titles of its open and its ended milestones as links to their pages, at most ten (C3), from the hub's lists for the
// task (`GET …/milestones?task=`: the milestones that hold the task or one of its pull requests), the open ones first.
// "Show all {n}" leads to the full list of the task's milestones (`/o/:org/milestones/all?task=`), `{n}` the hub's
// `counts.all` of that query; the page counts nothing itself. Their states and figures are shown in the one place of
// milestones. Nothing while the hub has the feature off, while the task belongs to none, or when the reads fail.
import '../../core/i18n/lazy/milestone';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { milestonesOn } from '../../core/work/features';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { milestonePath, useMilestoneList, useMilestoneName } from '../screens/milestones/parts';
import { useAppEnv } from '../shell/context';

const LINK = 'inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]';

export function TaskMilestones({ org, task }: { readonly org: string; readonly task: string }) {
  const { app } = useAppEnv();
  const on = useStore(milestonesOn, app.store);
  return on ? <Links org={org} task={task} /> : null;
}

function Links({ org, task }: { readonly org: string; readonly task: string }) {
  const { t, locale } = useI18n();
  const name = useMilestoneName();
  // each read is keyed by its query: the same query reads once per opening of the tab
  const open = useMilestoneList(org, { state: 'open', task, limit: OVERVIEW_LIMIT });
  const ended = useMilestoneList(org, { state: 'ended', task, limit: OVERVIEW_LIMIT });
  if (open.value === null || ended.value === null) return null;
  const all = open.value.counts.all;
  if (all === 0) return null;
  const items = [...open.value.items, ...ended.value.items].slice(0, OVERVIEW_LIMIT);
  return (
    <section className="flex min-w-0 flex-col gap-1" data-testid="task.details.milestones">
      <h2 className="text-sm text-gray-600">{t('milestone.task-details.heading')}</h2>
      <ul className="flex min-w-0 flex-col gap-1">
        {items.map(({ milestone, profile }) => (
          <li key={milestone.id} className="min-w-0" data-testid="task.details.milestone">
            <Link className={LINK} to={milestonePath(org, milestone.id)} data-testid="task.details.milestone.link">
              {name(profile)}
            </Link>
          </li>
        ))}
      </ul>
      {all > OVERVIEW_LIMIT && (
        <Link
          className={`${LINK} self-start text-sm`}
          to={milestonePath(org, undefined, `all?task=${encodeURIComponent(task)}`)}
          data-testid="task.details.milestones.all"
          data-total={all}
        >
          {t('milestone.task-details.all', { count: formatNumber(all, locale) })}
        </Link>
      )}
    </section>
  );
}
