// Tab "Pull requests" of a task (KOR-48, ADR-084 sections 1, 3 and 5): the one table of the pull requests linked to this
// task (`LinkList`: the ones its sessions created and the ones a person linked by address) with their state as the
// design's ring and word, their checks, author and age, "Fix conflicts" (writers), "Conflicts fixed, branch updated" with
// the merge commit after a fix, and for writers "Paste a pull-request address" that links to this task - the
// prototype's single table. Shown once the task's row is known (the task page loads it). While the hub answers the task
// at a glance and the task has pull requests, "Where each change is" leads to their cards with the reviews, the CI and
// the stages of the release flow (`/o/:org/t/:task/pulls`, `GlancePullsScreen.tsx`).
import { Link } from 'react-router-dom';
import { useStore } from '../../hooks/useStore';
import { useGlanceNow } from '../../screens/task/glance/context';
import { glancePullsPath } from '../../screens/task/glance/GlancePulls';
import { QUIET } from '../../screens/task/look';
import { useI18n } from '../../i18n';
import { LinkForm } from '../../pulls/LinkForm';
import { LinkList } from '../../pulls/LinkList';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useOrgView } from '../../screens/tasks/hooks';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/glance';

export function PullsTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[taskId], app.store);
  const { state, userId } = useOrgView(orgId);
  const glance = useGlanceNow();
  if (row === undefined || state === null)
    return (
      <p className="text-sm text-gray-600" data-testid="task.pulls.loading">
        {t('pulls.loading')}
      </p>
    );
  const writer = userId !== null && state.canWriteWg(userId, row.wg_id);
  return (
    <section className="flex flex-col gap-4" aria-label={t('pulls.tab')} data-testid="task.pulls">
      {glance !== null && glance.pulls_total > 0 && (
        <Link
          className={`${QUIET} -ml-2 self-start`}
          to={glancePullsPath(orgId, taskId)}
          data-testid="task.pulls.stages"
        >
          {t('glance.pulls.stages')}
        </Link>
      )}
      {writer && <LinkForm org={orgId} wg={row.wg_id} task={taskId} />}
      {/* last: the table reads on while it is scrolled, so nothing stands below it */}
      <LinkList org={orgId} wg={row.wg_id} task={taskId} writer={writer} />
    </section>
  );
}
