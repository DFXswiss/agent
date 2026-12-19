// The usage strip of a task (06-web.md section 5.2, ADR-010): tokens (input, output, cache) and cost over all sessions
// of the task (main session and subagents), the cost with its basis ("provider" for the cost OpenRouter reports, "list
// price" for API keys, "subscription equivalent" for subscriptions), and the main session's context-window share. Every
// figure is the hub's, computed once per change (`agent_hub.consumption.totals.usage_totals`): `usage` of the task answer
// the chat reads (`loadChat`) and `task_usage` of each live `session` frame after a usage item, both kept in the slice
// `usage` (`byTask`). The strip itself reads nothing. Numbers and money through Intl with the active locale. Before the
// figures are known it says that they are being read, or that they could not be read when the chat's read failed or
// did not bring them; figures once shown stay after a failed re-read. With figures but no counter yet (no basis) it
// says there is no usage yet. Rendered by the chat's usage slot (`UsageSlot.tsx`).
import { formatMoney, formatNumber } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import type { UsageStripProps } from './UsageSlot';
import '../../../core/i18n/lazy/model';

function Note({ testId, children }: { readonly testId: string; readonly children: string }) {
  return (
    // a quiet line of the conversation (the prototype's `tp-quiet`), no box
    <p className="pl-8 text-xs text-gray-500" data-testid={testId}>
      {children}
    </p>
  );
}

export function UsageStrip({ taskId }: UsageStripProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const total = useStore((state) => state.usage.byTask[taskId], app.store);
  const load = useStore((state) => state.chat.loads[taskId]?.status, app.store);
  if (total === undefined)
    return load === undefined || load === 'loading' ? (
      <Note testId="usage.loading">{t('model.usage.loading')}</Note>
    ) : (
      <Note testId="usage.unreadable">{t('model.usage.unreadable')}</Note>
    );
  if (total.valueBases.length === 0) return <Note testId="usage.none">{t('model.usage.none')}</Note>;
  const number = (value: number) => formatNumber(value, locale);
  return (
    <dl
      className="flex flex-wrap gap-x-4 gap-y-1 pl-8 text-xs text-gray-500"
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
