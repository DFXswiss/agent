// A write that follows an action and failed (ADR-4749): what stands and what is missing, the reason, and "Try again". The
// shell shows the steps of the slice `followups` with it (`shell/FollowUps.tsx`); a dialog or a page that shows the
// result of its own action keeps the state of the step itself (`useFailedStep`), so the line stands beside that result.
import { useState } from 'react';
import { actionErrorCode } from '../../core/org/batch';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/followups';

const LINK = 'min-h-11 min-w-11 text-left text-sm text-blue-800 underline disabled:opacity-50';

/** The state of one step: the code of its failure (null: written) and the next attempt. */
export function useFailedStep(first: string | null, write: () => Promise<unknown>) {
  const [code, setCode] = useState(first);
  const again = () =>
    write().then(
      () => setCode(null),
      (caught: unknown) => setCode(actionErrorCode(caught)),
    );
  return { code, again };
}

export function FailedStep({
  kind,
  about = '',
  code,
  again,
  onClose,
  testId,
}: {
  /** The words of the step (`followups.<kind>`). */
  readonly kind: string;
  readonly about?: string;
  readonly code: string;
  readonly again: () => Promise<void>;
  /** Closes the line without another attempt; absent: the line goes with its place. */
  readonly onClose?: () => void;
  readonly testId: string;
}) {
  const { t, error } = useI18n();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    await again();
    setBusy(false);
  };
  return (
    <div role="alert" className="flex min-w-0 flex-col text-sm" data-testid={testId} data-kind={kind} data-code={code}>
      <span className="text-red-800 [overflow-wrap:anywhere]">
        {t(`followups.${kind}`, { about, reason: error(code).title })}
      </span>
      <span className="flex flex-wrap gap-x-4">
        <button
          type="button"
          className={LINK}
          disabled={busy}
          onClick={() => void run()}
          data-testid={`${testId}.again`}
        >
          {t('followups.again')}
        </button>
        {onClose !== undefined && (
          <button type="button" className={LINK} disabled={busy} onClick={onClose} data-testid={`${testId}.close`}>
            {t('followups.close')}
          </button>
        )}
      </span>
    </div>
  );
}
