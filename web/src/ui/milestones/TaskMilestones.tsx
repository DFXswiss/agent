// The milestones a task belongs to, on its tab "Details" (ADR-1049 section 9, rule E-61): only the way to them - the
// titles of its open and its ended milestones as links to their pages, at most ten (C3), from the hub's lists for the
// task (`GET …/milestones?task=`: the milestones that hold the task or one of its pull requests), the open ones first;
// of the ended ones only as many are read as the open ones leave of the ten.
// "Show all {n}" leads to the full list of the task's milestones (`/o/:org/milestones/all?task=`), `{n}` the hub's
// `counts.all` of that query; the page counts nothing itself. Their states and figures are shown in the one place of
// milestones. Nothing while the hub has the feature off, while the task belongs to none, or when the reads fail.
import '../../core/i18n/lazy/milestone';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { MilestonePage } from '../../core/milestones/api';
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

interface TaskRef {
  readonly org: string;
  readonly task: string;
}

function Links({ org, task }: TaskRef) {
  // each read is keyed by its query: the same query reads once per opening of the tab
  const open = useMilestoneList(org, { state: 'open', task, limit: OVERVIEW_LIMIT }).value;
  if (open === null || open.counts.all === 0) return null;
  const room = OVERVIEW_LIMIT - open.items.length;
  if (room <= 0 || open.counts.ended === 0) return <Titles org={org} task={task} open={open} ended={[]} />;
  return <WithEnded org={org} task={task} open={open} room={room} />;
}

/** The open milestones with as many ended ones after them as there is room for. */
function WithEnded({ open, room, ...of }: TaskRef & { readonly open: MilestonePage; readonly room: number }) {
  const ended = useMilestoneList(of.org, { state: 'ended', task: of.task, limit: room }).value;
  return ended === null ? null : <Titles {...of} open={open} ended={ended.items} />;
}

function Titles({
  org,
  task,
  open,
  ended,
}: TaskRef & { readonly open: MilestonePage; readonly ended: MilestonePage['items'] }) {
  const { t, locale } = useI18n();
  const name = useMilestoneName();
  const all = open.counts.all;
  const items = [...open.items, ...ended].slice(0, OVERVIEW_LIMIT);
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
