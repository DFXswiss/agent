// The line of a task held by its urgency (ADR-1148 section 7.2), beside the line of a model switch (`ModelSwitchLine`):
// "Paused by its urgency “Normal”: the organization's free subscription quota is 4.5% (as of 14:05); the threshold of
// this urgency is 6%. It continues by itself once the figure is at 6% or above; a higher urgency lifts the pause at
// once when the figure reaches its threshold, and “Urgent” always does." The urgency and the threshold are the task's
// current ones, which decide the release (also after the urgency changed during the hold); the line never says that
// the figure is below the threshold, as a hold stands for its minimum time also above it (ADR-1148 section 3). Without
// a measured figure it says so. The hub names the hold with the task (`urgency_hold` of
// `GET /v1/tasks/{task}`, kept in the store by `loadTask`, `core/urgency/hold.ts`), read again with the task whenever
// the page reads it (`ModelSwitchLine` reads it on every change of state; a hold pauses and resumes the session).
// Every number is the hub's; nothing is shown without a hold or while the feature `urgency_quota_pause` is off.
import { useMemo } from 'react';
import { formatPercent } from '../../../core/monitoring/units';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { urgencyHold } from '../../../core/urgency/hold';
import { urgencyQuotaPauseOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useClock } from '../../settings/sections/model-quotas/summary';
import '../../../core/i18n/lazy/model';
import '../../../core/i18n/lazy/tickets';

export function UrgencyHoldLine({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const clock = useClock();
  const on = useStore(urgencyQuotaPauseOn, app.store);
  const served = useStore((state) => state.tasks.urgencyHolds[row.task_id] ?? null, app.store);
  const hold = useMemo(() => urgencyHold(served), [served]);
  if (!on || hold === null) return null;
  const percent = (value: number) => formatPercent(value / 100, locale);
  const threshold = percent(hold.threshold);
  const values = {
    urgency: t(`tickets.urgency.${hold.urgency}`),
    quota: t(`model.urgency.quota.${hold.variant}`),
    threshold,
  };
  const { figure } = hold;
  const paused =
    figure === null
      ? t('model.urgency.hold.none', values)
      : t('model.urgency.hold', { ...values, free: percent(figure.freePercent), time: clock(figure.measuredAt) });
  return (
    <p
      className="text-sm text-gray-700"
      role="status"
      data-testid="task.urgency-hold"
      data-urgency={hold.urgency}
      data-variant={hold.variant}
      data-measured={figure !== null}
    >
      {paused} {t('model.urgency.hold.continue', { threshold, urgent: t('tickets.urgency.urgent') })}
    </p>
  );
}
