// The line of a task held by its urgency (ADR-1148 section 7.2), beside the line of a model switch (`ModelSwitchLine`):
// "Paused by its urgency “Normal”: the organization's free Claude subscription quota is 4.5% (as of 14:05); the
// threshold of this urgency is 6%. It continues by itself." Behind the (i) beside it: it continues once the figure is
// at 6% or above and the pause has lasted at least 15 minutes; a higher urgency lifts the pause at once when the figure
// reaches its threshold, and “Urgent” always does.
// The urgency and the threshold are the task's
// current ones, which decide the release (also after the urgency changed during the hold); the line never says that
// the figure is below the threshold, as a hold stands for its minimum time also above it (ADR-1148 section 3). Without
// a measured figure it says so. The hub names the hold with the task (`urgency_hold` of
// `GET /v1/tasks/{task}`, kept in the store by `loadTask`, `core/urgency/hold.ts`), read again with the task whenever
// the page reads it (`ModelSwitchLine` reads it on every change of state) and, here, whenever the task's urgency or its
// attention record changes or a live `session` frame of its main session arrives: the live `task` frame carries the
// urgency of `PUT /v1/tasks/{task}/fields` (a raise that leaves the hold standing changes its threshold, not the
// session's state), the live `attention` frame the record the hub derives with every hold that begins or ends
// (`blocked/urgency_hold`, ADR-1148 section 6 point 4), and the `session` frame the hub sends with every such hold as
// well (`access._written`). The frame is the moment for a hold the record does not show - an open question stays above
// it (`needs_decision/question` before and after) and a session held while idle stays `suspended` - so the store counts
// the frames (`sessionFrames`), as the frame's row and newest transition are the same as before. No timer and no copy
// across reads.
// Every number is the hub's; nothing is shown without a hold or while the feature `urgency_quota_pause` is off.
import { useEffect, useMemo, useRef } from 'react';
import { formatPercent } from '../../../core/monitoring/units';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { loadTask } from '../../../core/tasks/send';
import { urgencyHold } from '../../../core/urgency/hold';
import { urgencyQuotaPauseOn } from '../../../core/work/features';
import { Info, InfoRow } from '../../calm/Info';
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
  const record = useStore((state) => {
    const found = state.attention.rows[row.task_id];
    return found === undefined ? '' : `${found.reason} ${found.seq}`;
  }, app.store);
  const main = row.main_session_id;
  const frames = useStore((state) => (main === null ? 0 : (state.tasks.sessionFrames[main] ?? 0)), app.store);
  // the page read the task when it opened: only a change of the urgency, of the record or a live frame of the main
  // session reads it again
  const moments = `${row.task_id} ${row.urgency ?? ''} ${record} ${main ?? ''} ${frames}`;
  const seen = useRef(moments);
  useEffect(() => {
    if (seen.current === moments) return;
    seen.current = moments;
    if (on) loadTask(app.tasks, row.task_id).catch(() => null);
  }, [app, on, row.task_id, moments]);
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
    <InfoRow
      info={
        <Info topic={t('model.urgency.hold.topic')} testId="task.urgency-hold.info">
          {t('model.urgency.hold.rule', { threshold, urgent: t('tickets.urgency.urgent') })}
        </Info>
      }
    >
      <p
        className="min-w-0 flex-1 text-sm text-gray-700"
        role="status"
        data-testid="task.urgency-hold"
        data-urgency={hold.urgency}
        data-variant={hold.variant}
        data-measured={figure !== null}
      >
        {paused} {t('model.urgency.hold.continue')}
      </p>
    </InfoRow>
  );
}
