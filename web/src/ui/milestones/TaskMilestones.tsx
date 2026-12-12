// The milestones a task belongs to, on its tab "Details" (ADR-1049 section 9, rule E-61): only the way to them - the
// titles of its open milestones as links to their pages, at most ten (one read of ten, C3), from the hub's list for
// the task (`GET …/milestones?task=`: the milestones that hold the task or one of its pull requests). Their states,
// figures and the ended ones are shown in the one place of milestones: "Show all" leads to the full list of the task's
// milestones (`/o/:org/milestones/all?task=`) whenever the hub names more open ones or the task has ended ones.
// Nothing while the hub has the feature off, while the task belongs to none, or when the reads fail.
import '../../core/i18n/lazy/milestone';
import { Link } from 'react-router-dom';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { milestonesOn } from '../../core/work/features';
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
  const { t } = useI18n();
  const name = useMilestoneName();
  // the read is keyed by its query: the same query reads once per opening of the tab
  const open = useMilestoneList(org, { state: 'open', task, limit: OVERVIEW_LIMIT });
  // whether the task belongs to an ended milestone at all: one row is enough
  const ended = useMilestoneList(org, { state: 'ended', task, limit: 1 });
  const items = open.value?.items ?? [];
  const more = (open.value?.nextCursor ?? null) !== null || (ended.value?.items.length ?? 0) > 0;
  if (items.length === 0 && !more) return null;
  return (
    <section className="flex min-w-0 flex-col gap-1" data-testid="task.details.milestones">
      <h2 className="text-sm text-gray-600">{t('milestone.task-details.heading')}</h2>
      {items.length > 0 && (
        <ul className="flex min-w-0 flex-col gap-1">
          {items.map(({ milestone, profile }) => (
            <li key={milestone.id} className="min-w-0" data-testid="task.details.milestone">
              <Link className={LINK} to={milestonePath(org, milestone.id)} data-testid="task.details.milestone.link">
                {name(profile)}
              </Link>
            </li>
          ))}
        </ul>
      )}
      {more && (
        <Link
          className={`${LINK} self-start text-sm`}
          to={milestonePath(org, undefined, `all?task=${encodeURIComponent(task)}`)}
          data-testid="task.details.milestones.all"
        >
          {t('milestone.task-details.all')}
        </Link>
      )}
    </section>
  );
}
