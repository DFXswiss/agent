// The one shared part that names a task (ADR-906 section 2, "Keys everywhere"; section 10; work package WM-06): its key
// before its title - `<prefix>-<number>`, or the handle `#<number>` where its topic has no keys - wherever the web client
// names a task. The base has no one place that names a task (the title and `#<number>` are rendered where they are
// needed), so every such place renders `TaskKey` before the title it shows; where the title is a link the key stands
// inside that link, where it is not the key is a link of its own (`KeyLink`).
//
// While the hub has work management off - or for an older hub - `TaskKey` renders nothing and every place looks and
// behaves exactly as before (invariant 11). What a reader who cannot open the organization's sealed events sees instead
// of a key is the handle (invariant 16; `taskLabel` of `core/work/naming.ts`, the one place that decides it).
import { Link } from 'react-router-dom';
import type { TaskRow } from '../../core/store/slices/tasks';
import { type TaskLabel, taskLabel } from '../../core/work/naming';
import { useI18n } from '../i18n';
import { useWorkNames, useWorkOn } from './hooks';
import '../../core/i18n/lazy/work';

/** The key or handle of `row` for this reader; null while work management is off. */
export function useTaskLabel(row: TaskRow): TaskLabel | null {
  const on = useWorkOn();
  const names = useWorkNames(row.org_id);
  return on ? taskLabel(row, names) : null;
}

const KEY = 'shrink-0 whitespace-nowrap font-semibold tabular-nums text-theme-text-muted';

/**
 * The key or handle of a task, before its title (module comment); nothing while work management is off or the task
 * has neither (a row of a hub before numbers). `trailing`: a space after it, so the title that follows reads apart.
 */
export function TaskKey({
  row,
  className = KEY,
  testId = 'work.key',
}: {
  readonly row: TaskRow;
  readonly className?: string;
  readonly testId?: string;
}) {
  const label = useTaskLabel(row);
  if (label === null || label.kind === 'none') return null;
  return (
    <>
      <span className={className} data-testid={testId} data-kind={label.kind}>
        {label.text}
      </span>{' '}
    </>
  );
}

/** The path of a task's page (its tab "Details", as the rows open it). */
export const taskPath = (row: Pick<TaskRow, 'org_id' | 'task_id'>): string =>
  `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`;

/**
 * The key of a task as a link to its page, for a place whose title is no link (the task page's own heading, a history
 * entry); nothing while work management is off.
 */
export function KeyLink({ row, testId = 'work.key.link' }: { readonly row: TaskRow; readonly testId?: string }) {
  const { t } = useI18n();
  const label = useTaskLabel(row);
  if (label === null || label.kind === 'none') return null;
  return (
    <Link
      to={taskPath(row)}
      className="inline-flex min-h-6 shrink-0 items-center rounded font-semibold tabular-nums text-theme-accent-text underline-offset-2 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
      aria-label={t('work.key.label', { key: label.text })}
      data-testid={testId}
      data-kind={label.kind}
    >
      {label.text}
    </Link>
  );
}
