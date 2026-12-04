// The usage strip of a task (06-web.md section 5.2, ADR-010): tokens (input, output, cache) and cost over all sessions
// of the task (main session and subagents), the cost with its basis ("provider" for the cost OpenRouter reports, "list
// price" for API keys, "subscription equivalent" for subscriptions), and the main session's context-window share. Every
// figure is the hub's: the summary of `GET /v1/tasks/{task}/consumption` (`useConsumption` of the tab "Consumption"),
// read when the strip opens, when the task changes its state, after a reconnect and whenever a live `session` frame
// brings a newer usage counter of one of the task's sessions (slice `usage`); numbers and money through Intl with the
// active locale. Until the hub knows a counter of the task (and while it is read) the strip says there is no usage
// yet. Rendered by the chat's usage slot (`UsageSlot.tsx`).
import { formatMoney, formatNumber } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import type { StoreState } from '../../../core/store/store';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useConsumption } from '../consumption/ConsumptionTab';
import type { UsageStripProps } from './UsageSlot';
import '../../../core/i18n/lazy/model';

/** The newest `updated_at` of the usage counters of `task`'s sessions the client holds: a newer one reads again. */
export function newestCounter(state: StoreState, task: string): string | null {
  let newest: string | null = null;
  for (const entry of Object.values(state.usage.bySession))
    if (entry.task === task && (newest === null || entry.usage.updated_at > newest)) newest = entry.usage.updated_at;
  return newest;
}

export function UsageStrip({ taskId }: UsageStripProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const row = useStore((state) => state.tasks.tasks[taskId], app.store);
  const counter = useStore((state) => newestCounter(state, taskId), app.store);
  // no reading every minute: the strip's figures change only with a usage counter, and each one comes as a frame
  const [read] = useConsumption(taskId, row?.state_at, false, counter);
  const total = read.status === 'ready' ? read.found.total : null;
  if (total === null || total.valueBases.length === 0)
    return (
      <p className="px-4 py-1 text-sm text-gray-600" data-testid="usage.none">
        {t('model.usage.none')}
      </p>
    );
  const number = (value: number) => formatNumber(value, locale);
  return (
    <dl
      className="flex flex-wrap gap-x-4 gap-y-1 px-4 py-1 text-sm text-gray-700"
      aria-label={t('model.usage.label')}
      data-testid="usage.strip"
    >
      <div className="flex gap-1">
        <dt>{t('model.usage.tokens')}</dt>
        <dd data-testid="usage.tokens">
          {t('model.usage.tokens.value', {
            input: number(total.inputTokens),
            output: number(total.outputTokens),
            cache: number(total.cacheTokens),
          })}
        </dd>
      </div>
      <div className="flex gap-1">
        <dt>{t('model.usage.cost')}</dt>
        <dd data-testid="usage.cost" data-basis={total.valueBases.join(' ')}>
          {t('model.usage.cost.value', {
            cost: formatMoney(total.valueMicroUsd / 1_000_000, locale),
            basis: total.valueBases.map((basis) => t(`model.usage.basis.${basis}`)).join(', '),
          })}
        </dd>
      </div>
      <div className="flex gap-1">
        <dt>{t('model.usage.context')}</dt>
        <dd data-testid="usage.context">
          {total.contextShare === null ? t('model.usage.context.unknown') : formatPercent(total.contextShare, locale)}
        </dd>
      </div>
    </dl>
  );
}
