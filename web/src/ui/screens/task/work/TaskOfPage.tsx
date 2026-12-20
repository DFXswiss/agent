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
import '../../../../core/i18n/lazy/watching';

/**
 * A read of a sub-page's list that failed, in words with "Read again" (`ChildrenScreen.tsx` says it the same way): above
 * the list for a further page, instead of the list for the first one - never as an empty list. The button goes while
 * the page is read again: the focus waits on the page's search field, never the body.
 */
export function FailedRead({
  textKey,
  code,
  retry,
  testId,
}: {
  readonly textKey: string;
  readonly code: string;
  readonly retry: () => void;
  readonly testId: string;
}) {
  const { t, error } = useI18n();
  return (
    <p
      className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
      role="alert"
      data-testid={testId}
      data-code={code}
    >
      <span>{t(textKey, { reason: error(code).title })}</span>
      <button
        type="button"
        className="min-h-11 rounded border border-theme-border px-4 text-theme-text"
        onClick={(event) => {
          event.currentTarget.closest('main')?.querySelector<HTMLElement>('input[type="search"]')?.focus();
          retry();
        }}
        data-testid={`${testId}.retry`}
      >
        {t('watching.retry')}
      </button>
    </p>
  );
}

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
