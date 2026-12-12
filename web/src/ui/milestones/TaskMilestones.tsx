// The milestones a task belongs to, on its tab "Details" (ADR-1049 section 9): their titles as links to their pages,
// from the hub's list for the task (`GET …/milestones?task=`: the milestones that hold the task or one of its pull
// requests), open and ended ones. Nothing while the hub has the feature off, while the task belongs to none, or when
// the read fails (the milestones are shown on their own pages; this is only the way there).
import '../../core/i18n/lazy/milestone';
import { Link } from 'react-router-dom';
import { milestonesOn } from '../../core/work/features';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { MilestoneStateLabel, milestonePath, useMilestoneList, useMilestoneName } from '../screens/milestones/parts';
import { useAppEnv } from '../shell/context';

export function TaskMilestones({ org, task }: { readonly org: string; readonly task: string }) {
  const { app } = useAppEnv();
  const on = useStore(milestonesOn, app.store);
  return on ? <Links org={org} task={task} /> : null;
}

function Links({ org, task }: { readonly org: string; readonly task: string }) {
  const { t } = useI18n();
  const name = useMilestoneName();
  // the read is keyed by its query: the same query reads once per opening of the tab
  const open = useMilestoneList(org, { state: 'open', task });
  const ended = useMilestoneList(org, { state: 'ended', task });
  const items = [...(open.value?.items ?? []), ...(ended.value?.items ?? [])];
  if (items.length === 0) return null;
  return (
    <section className="flex min-w-0 flex-col gap-1" data-testid="task.details.milestones">
      <h2 className="text-sm text-gray-600">{t('milestone.task-details.heading')}</h2>
      <ul className="flex min-w-0 flex-col gap-1">
        {items.map(({ milestone, profile }) => (
          <li
            key={milestone.id}
            className="flex min-w-0 flex-wrap items-center gap-x-3"
            data-testid="task.details.milestone"
          >
            <Link
              className="inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]"
              to={milestonePath(org, milestone.id)}
              data-testid="task.details.milestone.link"
            >
              {name(profile)}
            </Link>
            <MilestoneStateLabel milestone={milestone} testId="task.details.milestone.state" />
          </li>
        ))}
      </ul>
    </section>
  );
}
