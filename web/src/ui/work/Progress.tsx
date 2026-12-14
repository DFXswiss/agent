// The progress of a task's children (ADR-906 section 2; work package WM-06): the hub's count of the children by category
// (`children` of the caller's per-reader object, `core/work/reader.ts`), as a bar of the completed share in the colour
// of done and the words "2 of 5 children completed" (the begun and open counts are said to a screen reader). The bar
// fills only with what is completed: a begun share drawn into it made "0 of 1 children completed" look full, that is
// done. Every figure is the hub's; the client counts nothing
// (invariant 7). While the reader is not answered, or stale after a frame, the part shows an empty bar marked busy and
// says it is loading - never the value read before. A task without children shows nothing.
import { formatNumber } from '../../core/i18n';
import type { TaskChildren } from '../../core/work/reader';
import { useI18n } from '../i18n';
import { useReader, useWorkOn } from './hooks';
import '../../core/i18n/lazy/work';

const TRACK =
  'flex h-1.5 w-16 shrink-0 overflow-hidden rounded-full bg-theme-work-todo-surface outline outline-1 outline-theme-border';

/** The bar and the words of a count of children. */
export function ProgressBar({ counts, testId }: { readonly counts: TaskChildren; readonly testId: string }) {
  const { t, locale } = useI18n();
  const shown = (value: number) => formatNumber(value, locale);
  const share = (value: number) => `${(value / counts.total) * 100}%`;
  return (
    <span className="inline-flex min-w-0 items-center gap-2" data-testid={testId} data-total={counts.total}>
      <span className={TRACK} aria-hidden="true">
        {counts.completed > 0 && (
          <span
            className="h-full bg-theme-work-done-text"
            style={{ width: share(counts.completed) }}
            data-testid={`${testId}.done`}
          />
        )}
      </span>
      <span className="text-xs text-theme-text-muted">
        {t('work.progress.label', { completed: shown(counts.completed), total: shown(counts.total) })}
        <span className="sr-only">
          {` (${t('work.progress.detail', {
            todo: shown(counts.todo),
            inProgress: shown(counts.inProgress),
            completed: shown(counts.completed),
          })})`}
        </span>
      </span>
    </span>
  );
}

/** The progress of the children of `task` from its per-reader object (module comment). */
export function Progress({ task, testId = 'work.progress' }: { readonly task: string; readonly testId?: string }) {
  const { t } = useI18n();
  const on = useWorkOn();
  const reader = useReader(task);
  if (!on) return null;
  if (reader.status === 'loading') {
    return (
      <span className="inline-flex items-center" data-testid={`${testId}.loading`} aria-busy="true">
        <span className={`${TRACK} animate-pulse motion-reduce:animate-none`} aria-hidden="true" />
        <span className="sr-only">{t('work.progress.loading')}</span>
      </span>
    );
  }
  const counts = reader.reader.children;
  if (counts === undefined || counts.total === 0) return null;
  return <ProgressBar counts={counts} testId={testId} />;
}
