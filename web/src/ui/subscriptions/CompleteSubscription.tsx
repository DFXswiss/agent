// The use of a new subscription, set once its login is done (`setSubscriptionUse`): the organizations that may use it,
// with the account's address sealed for each. The device stored the record with the login, the account's own address and
// the subscription's own mailbox, so nothing is written before the login is complete (ADR-1892 section 6e). It runs by
// itself; a failure says why and offers to try again - the login stays, and the use can also be set on its row.
import { useEffect, useRef, useState } from 'react';
import { setSubscriptionUse } from '../../core/credentials/subscriptions';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

/** What a new subscription serves before its use is set. */
const NOBODY = { pool: false, orgs: [] };

export function CompleteSubscription({
  id,
  orgs,
  onDone,
}: {
  readonly id: string;
  readonly orgs: readonly string[];
  readonly onDone: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [failed, setFailed] = useState<string | null>(null);
  // what the form held when the login ended: a re-render of the caller never writes twice
  const first = useRef(orgs);
  const finished = useRef(onDone);
  useEffect(() => {
    finished.current = onDone;
  }, [onDone]);
  useEffect(() => {
    if (failed !== null) return;
    let live = true;
    setSubscriptionUse(app.tasks, id, NOBODY, { pool: false, orgs: first.current }).then(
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
