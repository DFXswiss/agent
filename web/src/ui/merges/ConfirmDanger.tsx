// A destructive action of the merge views (revoke a grant, cancel a request) with its confirmation (calm pages C13,
// 06-web.md section 12.3c): the action stands in the destructive group of the shared `ActionGroup`, never beside a
// harmless one, and selecting it opens a confirmation in place that names exactly what is revoked or cancelled; only
// "Confirm" acts, "Keep" closes it again. The focus moves into the confirmation when it opens.
import { useEffect, useId, useRef, useState } from 'react';
import { ActionGroup } from '../calm/ActionGroup';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/merge';

const KEEP =
  'min-h-11 rounded border border-gray-400 px-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const CONFIRM =
  'min-h-11 rounded bg-red-700 px-4 text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 disabled:opacity-60';

export function ConfirmDanger({
  label,
  question,
  busy,
  onConfirm,
  testId,
}: {
  /** The action's words, also the accessible name of its menu. */
  readonly label: string;
  /** What exactly happens, in words: the person, repository and base, or the pull request. */
  readonly question: string;
  readonly busy: boolean;
  readonly onConfirm: () => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const [asking, setAsking] = useState(false);
  const titleId = useId();
  const confirm = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (asking) confirm.current?.focus();
  }, [asking]);
  if (!asking)
    return (
      <ActionGroup
        label={label}
        destructive={[{ id: testId, label, onSelect: () => setAsking(true), disabled: busy, testId }]}
        testId={`${testId}.actions`}
      />
    );
  return (
    <div
      role="group"
      aria-labelledby={titleId}
      className="flex flex-col gap-2 rounded border border-red-300 p-3"
      data-testid={`${testId}.confirm`}
    >
      <p id={titleId} className="text-sm text-red-800">
        {question}
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          ref={confirm}
          type="button"
          className={CONFIRM}
          disabled={busy}
          onClick={() => {
            setAsking(false);
            onConfirm();
          }}
          data-testid={`${testId}.yes`}
        >
          {t('merge.confirm.yes')}
        </button>
        <button type="button" className={KEEP} onClick={() => setAsking(false)} data-testid={`${testId}.no`}>
          {t('merge.confirm.no')}
        </button>
      </div>
    </div>
  );
}
