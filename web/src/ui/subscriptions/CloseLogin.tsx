// "Close" of a page that logs subscriptions in. While a login still has to give its subscription the use the person
// chose (`orgsAfterLogin`: the second provider's record exists only once its login is done), closing would lose that use
// without a word: the first press says so and where to set it, as the agent tool does with `then`; the second one
// closes. Everything else closes at once.
import { useState } from 'react';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import '../../core/i18n/lazy/subscription-login';

export function CloseLogin({
  pending,
  onClose,
  testId,
}: {
  /** A chosen use is still to be saved after a login. */
  readonly pending: boolean;
  readonly onClose: () => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const [asked, setAsked] = useState(false);
  if (!pending || !asked)
    return (
      <button type="button" className={BUTTON} onClick={pending ? () => setAsked(true) : onClose} data-testid={testId}>
        {t('subscription-login.close')}
      </button>
    );
  return (
    <>
      <p role="alert" data-testid={`${testId}.use`}>
        {t('subscription-login.close.use')}
      </p>
      <button type="button" className={BUTTON} onClick={onClose} data-testid={`${testId}.anyway`}>
        {t('subscription-login.close.anyway')}
      </button>
      <button type="button" className={BUTTON} onClick={() => setAsked(false)} data-testid={`${testId}.keep`}>
        {t('subscription-login.close.keep')}
      </button>
    </>
  );
}
