// What is missing when a task's agent combination cannot run (ADR-1027 section 6, failure `combination_unavailable`):
// one sentence per `detail` the hub names - no device runtime for the program, no credential of the pinned kind, no
// central relay, the feature switched off - and a generic sentence for a refusal without a known detail. Shown below
// the composer's error, on the line of a failed start in the chat and on the task page (`CombinationCard`).
import type { FailureDetail } from '../../core/tasks/combination';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/combination';

/** The sentence of a detail (null: the generic one). */
export function useUnavailableText(): (detail: FailureDetail | null) => string {
  const { t } = useI18n();
  return (detail) => t(`combination.unavailable.${detail ?? 'generic'}`);
}

export function CombinationUnavailable({
  detail,
  testId,
}: {
  readonly detail: FailureDetail | null;
  readonly testId: string;
}) {
  const text = useUnavailableText();
  return (
    <span className="block" data-testid={testId} data-detail={detail ?? 'none'}>
      {text(detail)}
    </span>
  );
}
