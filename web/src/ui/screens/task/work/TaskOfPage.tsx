// The shared parts of the sub-pages of the task page (`/o/:org/t/:task/...`: WM-08's children, WM-17's watchers and
// work logs). `TaskOfPage`: the task's row from the store, read once when a link opened the page directly; a failed read
// is said as a failure with "Try again", never as an empty list, and belongs to the task it was for (another address
// reads its own task, without the retries of the one before and the focus they waited to give), and the task's title,
// which these pages say in their heading, read once when a link opened the page directly. `FailedRead`: a read
// of the page's list that failed, in words with its retry.
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { selectTitle, TITLE_KIND } from '../../../../core/tasks/directory';
import { pullOnce } from '../../../../core/tasks/pull';
import { loadTask, sendErrorCode } from '../../../../core/tasks/send';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useFocusAfter } from '../../../a11y/focusAfter';
import { LoadError } from '../../errors/pages';
import '../../../../core/i18n/lazy/watching';

/**
 * A read of a sub-page's list that failed, in words with its retry: above the list for a further page, instead of the
 * list for the first one - never as an empty list. The button goes while the page is read again: the focus waits on the
 * page's search field, never the body. `retryKey` and `retryTestId` name the button where a page names it its own way
 * (the children's "Try again", `task.children.page.retry`); `on` `text` puts the test ID on the sentence instead of the
 * whole line, as the children's page of WM-08 had it (its markup stays exactly as before).
 */
export function FailedRead({
  textKey,
  code,
  retry,
  testId,
  retryKey = 'watching.retry',
  retryTestId = `${testId}.retry`,
  on = 'line',
}: {
  readonly textKey: string;
  readonly code: string;
  readonly retry: () => void;
  readonly testId: string;
  readonly retryKey?: string;
  readonly retryTestId?: string;
  /** Where the test ID stands: the whole line (default) or its sentence alone. */
  readonly on?: 'line' | 'text';
}) {
  const { t, error } = useI18n();
  return (
    <p
      className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
      role="alert"
      data-testid={on === 'line' ? testId : undefined}
      data-code={code}
    >
      <span data-testid={on === 'text' ? testId : undefined}>{t(textKey, { reason: error(code).title })}</span>
      <button
        type="button"
        className="min-h-11 rounded border border-theme-border px-4 text-theme-text"
        onClick={(event) => {
          event.currentTarget.closest('main')?.querySelector<HTMLElement>('input[type="search"]')?.focus();
          retry();
        }}
        data-testid={retryTestId}
      >
        {t(retryKey)}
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
  // the failure of a read belongs to its task: another address shows its own task's read, never this failure
  const [failure, setFailure] = useState<{ readonly task: string; readonly code: string } | null>(null);
  const failed = failure !== null && failure.task === task ? failure.code : null;
  // the page's task now: a late answer for a task the address no longer names changes nothing of this page
  const current = useRef(task);
  useEffect(() => {
    current.current = task;
  }, [task]);
  const load = useCallback(
    () =>
      loadTask(app.tasks, task).catch((thrown: unknown) => {
        if (current.current === task) setFailure({ task, code: sendErrorCode(thrown) });
      }),
    [app, task],
  );
  const known = row !== null;
  useEffect(() => {
    if (!known) void load();
  }, [known, load]);
  // the title is an event of its own: only this task's are read, and only while the store has none
  const untitled = useStore(
    (state) => row !== null && selectTitle(row.wg_id, row.task_id, row.title_event_id)(state).status === 'missing',
    app.store,
  );
  const org = row?.org_id;
  const wg = row?.wg_id;
  useEffect(() => {
    // without an answer the heading keeps saying that the title is loading; the page's list does not wait for it
    if (untitled && org !== undefined && wg !== undefined)
      pullOnce(app.tasks, org, wg, { kinds: [TITLE_KIND], task }).catch(() => 0);
  }, [app, untitled, org, wg, task]);
  const focusAfter = useFocusAfter();
  // after "Try again" the line that says the task is read takes the focus at once (focusable only then: the page reads
  // as before until a retry); once the task is read the page's search field takes it, after another failure the new
  // "Try again" - never the body
  const [retried, setRetried] = useState(0);
  // the retries and the element they wait to focus belong to their task: another address starts without them
  const [retriedFor, setRetriedFor] = useState(task);
  if (retriedFor !== task) {
    setRetriedFor(task);
    setRetried(0);
  }
  // the element a retry waits to focus is dropped with its task: a target that names none replaces it
  useEffect(() => () => focusAfter(() => null), [task, focusAfter]);
  const loading = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    // the line is there only while the task is read (a fast answer may come first: then the page takes the focus)
    if (retried > 0) loading.current?.focus();
  }, [retried]);
  if (row !== null) return <>{children(row)}</>;
  if (failed !== null)
    return (
      <LoadError
        code={failed}
        testId={`${testId}.error`}
        retry={() => {
          setFailure(null);
          setRetried((was) => was + 1);
          // looked up in this page's own elements only: its error page (`<testId>.error`) and its list page (`<testId>`)
          focusAfter(
            () =>
              document.querySelector<HTMLElement>(`[data-testid="${testId}.error"] [data-testid="load-error.retry"]`) ??
              document.querySelector<HTMLElement>(`[data-testid="${testId}"] input[type="search"]`),
          );
          void load();
        }}
      />
    );
  return (
    <p ref={loading} className="p-4" data-testid={`${testId}.loading`} {...(retried > 0 && { tabIndex: -1 })}>
      {t('task.loading')}
    </p>
  );
}
