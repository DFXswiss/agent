// The task of a sub-page of the task page (`/o/:org/t/:task/...`; WM-17's watchers and work logs): the row from the
// store, read once when a link opened the page directly; a failed read is said as a failure with "Try again", never
// as an empty list.
import { type ReactNode, useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { loadTask, sendErrorCode } from '../../../../core/tasks/send';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { LoadError } from '../../errors/pages';

export function TaskOfPage({
  testId,
  children,
}: {
  readonly testId: string;
  readonly children: (row: TaskRow) => ReactNode;
}) {
  const { task } = useParams() as { readonly task: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  const [failed, setFailed] = useState<string | null>(null);
  const load = useCallback(
    () => loadTask(app.tasks, task).catch((failure: unknown) => setFailed(sendErrorCode(failure))),
    [app, task],
  );
  const known = row !== null;
  useEffect(() => {
    if (!known) void load();
  }, [known, load]);
  if (row !== null) return <>{children(row)}</>;
  if (failed !== null)
    return (
      <LoadError
        code={failed}
        testId={`${testId}.error`}
        retry={() => {
          setFailed(null);
          void load();
        }}
      />
    );
  return (
    <p className="p-4" data-testid={`${testId}.loading`}>
      {t('task.loading')}
    </p>
  );
}
