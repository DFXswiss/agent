// When the task's main session compacts its conversation, on the tab "Details" (ADR-5798, 06-web.md section 8.6): the
// hub's answer on the row (`task_row.compaction`) in words - earlier, at the tokens the hub names, or only when its
// agent program does it by itself, with the reason -, and where the stored choice does not show in it, the choice as well:
// for an orchestrator as what its subagents follow, for an agent program without a setting as what was chosen. Nothing
// for a row of an older hub. The choice is made when the task is opened; the (i) says that and when a later change of the
// task's handling or working modes takes effect.
import { type Compaction, orchestratorReason, taskCompaction } from '../../../core/tasks/compaction';
import { formatNumber } from '../../../core/i18n';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { Info, InfoField } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { FACT_LABEL, FACT_VALUE, PART } from '../../screens/task/look';
import '../../../core/i18n/lazy/handling';

/** The text of what applies to the main session. */
function effect({ tokens, reason }: Compaction) {
  if (tokens !== null) return 'handling.compaction.task.early' as const;
  if (orchestratorReason(reason)) return 'handling.compaction.task.orchestrator' as const;
  if (reason === 'choice') return 'handling.compaction.task.choice' as const;
  if (reason === 'program') return 'handling.compaction.task.program' as const;
  if (reason === 'window') return 'handling.compaction.task.window' as const;
  return 'handling.compaction.task.full' as const;
}

export function TaskCompaction({ row }: { readonly row: TaskRow }) {
  const { t, locale } = useI18n();
  const found = taskCompaction(row);
  if (found === null) return null;
  const tokens = found.tokens === null ? '' : formatNumber(found.tokens, locale);
  return (
    <section className={PART} aria-label={t('handling.compaction.task.heading')} data-testid="task.compaction">
      <InfoField
        info={
          <Info topic={t('handling.compaction.task.heading')} testId="task.compaction.info">
            {t('handling.compaction.task.next')}
          </Info>
        }
      >
        <dl className="grid min-w-0 grid-cols-1">
          <div className="flex min-w-0 flex-col gap-2">
            <dt className={FACT_LABEL}>{t('handling.compaction.task.heading')}</dt>
            <dd
              className={FACT_VALUE}
              data-testid="task.compaction.effect"
              data-chosen={found.chosen}
              data-reason={found.reason ?? ''}
            >
              {t(effect(found), { tokens })}
            </dd>
            {found.reason === 'program' && (
              <dd className={FACT_VALUE} data-testid="task.compaction.chosen">
                {t(found.chosen ? 'handling.compaction.task.chosen.on' : 'handling.compaction.task.chosen.off')}
              </dd>
            )}
            {orchestratorReason(found.reason) && (
              <dd className={FACT_VALUE} data-testid="task.compaction.subagents">
                {t(
                  found.chosen ? 'handling.compaction.task.subagents.early' : 'handling.compaction.task.subagents.full',
                )}
              </dd>
            )}
          </div>
        </dl>
      </InfoField>
    </section>
  );
}
