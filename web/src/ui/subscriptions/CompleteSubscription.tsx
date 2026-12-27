// What only the browser adds to a new subscription after its login (`completeSubscription`): its own mailbox and the
// organizations that may use it. The device stored the record with the account's own address, so nothing is written
// before the login is complete (ADR-1892 section 6e). It runs by itself; a failure says why and offers to try again -
// the subscription exists meanwhile, and both can also be set on its row.
import { useEffect, useRef, useState } from 'react';
import { type Completion, completeSubscription } from '../../core/credentials/subscriptions';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

export function CompleteSubscription({
  id,
  completion,
  onDone,
}: {
  readonly id: string;
  readonly completion: Completion;
  readonly onDone: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [failed, setFailed] = useState<string | null>(null);
  // what the form held when the login ended: a re-render of the caller never writes twice
  const first = useRef(completion);
  const finished = useRef(onDone);
  useEffect(() => {
    finished.current = onDone;
  }, [onDone]);
  useEffect(() => {
    if (failed !== null) return;
    let live = true;
    completeSubscription(app.tasks, id, first.current).then(
      () => live && finished.current(),
      (error: unknown) => live && setFailed(failureCode(error)),
    );
    return () => {
      live = false;
    };
  }, [app, id, failed]);
  if (failed === null)
    return (
      <p aria-live="polite" data-testid="subcomplete.saving">
        {t('subscription-login.complete.saving')}
      </p>
    );
  return (
    <>
      <p role="alert" data-testid="subcomplete.failed" data-code={failed}>
        {t('subscription-login.complete.failed', { reason: reason(failed) })}
      </p>
      <button type="button" className={BUTTON} onClick={() => setFailed(null)} data-testid="subcomplete.retry">
        {t('subscription-login.retry')}
      </button>
    </>
  );
}
