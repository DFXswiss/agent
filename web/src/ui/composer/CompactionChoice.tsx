// The choice "Compact the conversation earlier" of a new task (ADR-5798, 06-web.md section 8.6), in the composer and in
// the capture form: on, unless the person switches it off; it stays with the task. For a task that opens with an
// orchestrator the form says that its main session never compacts earlier; the choice then holds for its subagents.
// With an agent whose program has no setting for it the form says that the choice has no effect.
import '../../core/i18n/lazy/handling';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';

export function CompactionChoice({
  value,
  onChange,
  disabled,
  orchestrator,
  ineffective = false,
  testId,
}: {
  readonly value: boolean;
  readonly onChange: (value: boolean) => void;
  readonly disabled: boolean;
  /** The task opens with an orchestrator (its handling, or the working mode `coordinator`). */
  readonly orchestrator: boolean;
  /** The chosen agent's program has no setting for it, as the hub's row of that agent says. */
  readonly ineffective?: boolean;
  readonly testId: string;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col" data-testid={testId} data-orchestrator={orchestrator}>
      <InfoRow
        info={
          <Info topic={t('handling.compaction.label')} testId={`${testId}.info`}>
            {t('handling.compaction.hint')}
          </Info>
        }
      >
        <label className="flex min-h-11 items-center gap-2">
          <input
            type="checkbox"
            className="h-5 w-5"
            checked={value}
            disabled={disabled}
            onChange={(event) => onChange(event.target.checked)}
            data-testid={`${testId}.check`}
          />
          <span className="text-sm">
            {t(orchestrator ? 'handling.compaction.label.subagents' : 'handling.compaction.label')}
          </span>
        </label>
      </InfoRow>
      {orchestrator && (
        <p className="pl-8 text-xs text-gray-600" data-testid={`${testId}.orchestrator`}>
          {t('handling.compaction.orchestrator')}
        </p>
      )}
      {ineffective && (
        <p className="pl-8 text-xs text-gray-600" data-testid={`${testId}.program`}>
          {t('handling.compaction.program')}
        </p>
      )}
    </div>
  );
}
