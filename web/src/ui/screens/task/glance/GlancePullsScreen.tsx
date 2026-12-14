// The full list of the pull requests of the task at a glance (TASK-GLANCE, calm pages C4, 06-web.md section 12.3c):
// route `/o/:org/t/:task/pulls`, the sub-page of the task page, whose head shows the first `SHOWN` of them and
// "Show all {n}" to here (`GlancePulls.tsx`). Every pull request the hub answers (`glance.pulls`, newest first, at most
// 100; "The newest 100 of n are shown" when the task has more), each as its card of the head (`PullCard`), in the shared
// sub-page shell: the way back to the task, a search over repository, number, title and branches (the text in the
// fragment `#q=`), the order (newest first, the hub's, or oldest first, `?sort=oldest`) and the windowed list.
// The glance is read as on the task page (`useGlance`: again on the task's frames, after a reconnect and every minute);
// the task's row is read first when the store does not hold it (a link opened directly), and a failure of that read is
// the page's error. While the hub has no glance (the switch `task_glance` off, an older hub) the page says so.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { parseTime } from '../../../../core/encoding/time';
import '../../../../core/i18n/lazy/glance';
import '../../../../core/i18n/lazy/tasks';
import type { AttentionRow } from '../../../../core/store/slices/attention';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { GlancePull } from '../../../../core/tasks/glance';
import { loadTask, sendErrorCode } from '../../../../core/tasks/send';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { LoadError } from '../../errors/pages';
import { PullCard, TabPulls, useTabPulls } from './GlancePulls';
import { useGlance } from './useGlance';

const keyOf = (pull: GlancePull): string => `${pull.repo}#${pull.number}`;

const textOf = (pull: GlancePull): string => `${pull.repo}#${pull.number} ${pull.title} ${pull.head} ${pull.base}`;

/** The hub's order (newest first): created, then number. */
const newest = (a: GlancePull, b: GlancePull): number =>
  parseTime(b.created_at) - parseTime(a.created_at) || b.number - a.number;

/** One pull request: its card of the task's head. */
function Row({ item }: RowProps<GlancePull>) {
  return <PullCard pull={item} />;
}

function PullsPage({ row, attention }: { readonly row: TaskRow; readonly attention: AttentionRow | null }) {
  const { t, error } = useI18n();
  const { read } = useGlance(row, attention);
  const sorts = useMemo<readonly SortDef<GlancePull>[]>(
    () => [
      { id: 'newest', label: t('glance.pulls.all.sort.newest'), compare: newest },
      { id: 'oldest', label: t('glance.pulls.all.sort.oldest'), compare: (a, b) => newest(b, a) },
    ],
    [t],
  );
  // which of them the task's tab "Pull requests" lists: their cards leave its facts to it (`GlancePulls.tsx`)
  const tab = useTabPulls(row.org_id, row.wg_id, row.task_id);
  const glance = read.status === 'ready' ? read.glance : null;
  const pulls = glance?.pulls ?? [];
  return (
    <TabPulls.Provider value={tab}>
      <FullListPage<GlancePull>
        title={t('glance.pulls.all.title')}
        back={{
          to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
          label: t('glance.pulls.all.back'),
        }}
        searchLabel={t('glance.pulls.all.search')}
        searchPlaceholder={t('glance.pulls.all.search')}
        listId="task.glance.pulls"
        items={pulls}
        getKey={keyOf}
        Row={Row}
        text={textOf}
        sorts={sorts}
        ready={glance !== null}
        testId="glance.pulls.page"
        intro={
          glance !== null && (
            <>
              {glance.pulls_total > pulls.length && (
                <p className="text-sm text-gray-600" data-testid="glance.pulls.cut">
                  {t('glance.pulls.cut', { shown: pulls.length, total: glance.pulls_total })}
                </p>
              )}
              {pulls.some((pull) => pull.stages.length > 0) && (
                <p className="text-xs text-gray-600">{t('glance.stage.note')}</p>
              )}
              {read.status === 'ready' && read.failed !== null && (
                <p className="text-sm text-red-800" role="alert" data-testid="glance.failed" data-code={read.failed}>
                  {t('glance.refresh.failed', { reason: error(read.failed).title })}
                </p>
              )}
            </>
          )
        }
        empty={
          <p className="text-sm text-gray-600" data-testid="glance.pulls.page.empty" data-state={read.status}>
            {read.status === 'loading'
              ? t('glance.pulls.all.loading')
              : read.status === 'off'
                ? t('glance.pulls.all.off')
                : t('glance.pulls.none')}
          </p>
        }
      />
    </TabPulls.Provider>
  );
}

export function GlancePullsScreen() {
  const { task } = useParams() as { readonly task: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  const attention = useStore((state) => state.attention.rows[task] ?? null, app.store);
  const [failed, setFailed] = useState<string | null>(null);
  const load = useCallback(
    () => loadTask(app.tasks, task).catch((failure: unknown) => setFailed(sendErrorCode(failure))),
    [app, task],
  );
  // the task's row, once, when a link opened this page directly (the task page keeps it in the store)
  const known = row !== null;
  useEffect(() => {
    if (!known) void load();
  }, [known, load]);
  const again = () => {
    setFailed(null);
    void load();
  };
  if (row !== null) return <PullsPage key={row.task_id} row={row} attention={attention} />;
  if (failed !== null) return <LoadError code={failed} testId="glance.pulls.error" retry={again} />;
  return (
    <p className="p-4" data-testid="glance.pulls.loading">
      {t('task.loading')}
    </p>
  );
}
