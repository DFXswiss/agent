// The choice "Compact the conversation earlier" of a new task (ADR-5798, 06-web.md section 8.6), in the composer and in
// the capture form: on, unless the person switches it off; it stays with the task. For a task that opens with an
// orchestrator the form says that its main session never compacts earlier; the choice then holds for its subagents.
// One fixed sentence, the same for every agent, says that an agent program without a setting for it ignores the choice
// and that the page of the task says what applies: the form knows neither which program that is nor what will apply.
import '../../core/i18n/lazy/handling';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';

export function CompactionChoice({
  value,
  onChange,
  disabled,
  orchestrator,
  testId,
}: {
  readonly value: boolean;
  readonly onChange: (value: boolean) => void;
  readonly disabled: boolean;
  /** The task opens with an orchestrator (its handling, or the working mode `coordinator`). */
  readonly orchestrator: boolean;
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
      <p className="pl-8 text-xs text-gray-600" data-testid={`${testId}.program`}>
        {t('handling.compaction.program')}
      </p>
    </div>
  );
}
