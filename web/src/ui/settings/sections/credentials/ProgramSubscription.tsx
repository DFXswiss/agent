// The subscription login of the second agent program (`openai_subscription`, 06-web.md section 8.2): handled exactly
// like the first program's credentials (the owner decision of 2026-12-14, ADR-1027) - a record under the user's `CK`
// in the same list (`CredentialList.tsx`), sealed and stored by the browser (`PUT /v1/me/credentials/openai_subscription`
// with `expected_version`), opened by the devices that hold the user's `CK`. Two ways in: the login on a device
// (`ProgramLogin.tsx`, the request `program.login`, like the first program's login: the device stores the record
// itself), or a password field for a login's token with the account's address and an optional expiry; the field is
// cleared after saving and the token is never shown again. Nothing is saved without the address (ADR-1892 section 6e):
// the one the token names counts, else the entered one, and the field says so. An active admin of an organization moves the stored login there (`MoveToOrg`, ADR-1882 as
// amended on 2026-12-25).
import { type FormEvent, useState } from 'react';
import { tokenAddress } from '../../../../core/credentials/address';
import { programSubscriptionBody, putCredential } from '../../../../core/credentials/records';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { AddressRequired } from '../../../subscriptions/fields';
import { MoveToOrg } from '../../../subscriptions/MoveSubscription';
import { useAdminOrgs } from '../../../subscriptions/orgNames';
import { failureCode, useRefusal } from '../../../subscriptions/refusal';
import { BUTTON, PRIMARY } from './DevicePicker';
import { ProgramLogin } from './ProgramLogin';
import '../../../../core/i18n/lazy/subscription-login';

type Status = 'idle' | 'saving' | 'saved' | { readonly code: string };
const TEST_ID = 'openai-subscription';

export function ProgramSubscription({ stored, onSaved }: { readonly stored: boolean; readonly onSaved: () => void }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [token, setToken] = useState('');
  const [email, setEmail] = useState('');
  const [expiresAt, setExpiresAt] = useState('');
  const [moving, setMoving] = useState(false);
  const adminOf = useAdminOrgs();
  const [status, setStatus] = useState<Status>('idle');
  const named = tokenAddress(token.trim());
  const body = programSubscriptionBody(token, expiresAt, email);
  const addressless = token.trim() !== '' && named === null && email.trim() === '';
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (body === null) return;
    setStatus('saving');
    try {
      await putCredential(app.tasks, 'openai_subscription', body);
      setToken('');
      setEmail('');
      setExpiresAt('');
      setStatus('saved');
      onSaved();
    } catch (error) {
      setStatus({ code: failureCode(error) });
    }
  };
  return (
    <div className="flex flex-col gap-2" data-testid={TEST_ID}>
      <h3 className="font-semibold">{t('credentials.program-subscription.title')}</h3>
      <ProgramLogin stored={stored} onDone={onSaved} />
      <form className="flex flex-col gap-2" onSubmit={(event) => void save(event)}>
        <label htmlFor={`${TEST_ID}-input`}>
          {stored ? t('credentials.program-subscription.replace') : t('credentials.program-subscription.label')}
        </label>
        <input
          id={`${TEST_ID}-input`}
          type="password"
          className="min-h-11 rounded border border-gray-400 px-4 font-mono"
          autoComplete="off"
          spellCheck={false}
          value={token}
          onChange={(event) => setToken(event.target.value)}
          data-testid={`${TEST_ID}.input`}
        />
        <label htmlFor={`${TEST_ID}-email`}>{t('credentials.program-subscription.email-label')}</label>
        <input
          id={`${TEST_ID}-email`}
          type="email"
          className="min-h-11 rounded border border-gray-400 px-4"
          autoComplete="off"
          maxLength={254}
          // the address the token names is the account's: nothing else can be entered for it
          disabled={named !== null}
          value={named ?? email}
          onChange={(event) => setEmail(event.target.value)}
          {...(addressless && { 'aria-describedby': `${TEST_ID}.email.required` })}
          data-testid={`${TEST_ID}.email`}
        />
        <AddressRequired id={`${TEST_ID}.email.required`} show={addressless} />
        <label htmlFor={`${TEST_ID}-expires`}>{t('credentials.program-subscription.expires-label')}</label>
        <input
          id={`${TEST_ID}-expires`}
          type="text"
          className="min-h-11 rounded border border-gray-400 px-4 font-mono"
          autoComplete="off"
          spellCheck={false}
          value={expiresAt}
          onChange={(event) => setExpiresAt(event.target.value)}
          data-testid={`${TEST_ID}.expires`}
        />
        <button
          type="submit"
          className={PRIMARY}
          disabled={body === null || status === 'saving'}
          data-testid={`${TEST_ID}.save`}
        >
          {t('credentials.program-subscription.save')}
        </button>
      </form>
      {stored && adminOf.length > 0 && !moving && (
        <button
          type="button"
          className={`${BUTTON} self-start`}
          onClick={() => setMoving(true)}
          data-testid={`${TEST_ID}.move`}
        >
          {t('subscription-login.move.to-org')}
        </button>
      )}
      {/* also once the login is gone from the own ones: the form still says what the move could not compare */}
      {moving && (
        <MoveToOrg
          target={{ program: 'openai' }}
          onMoved={() => {
            setMoving(false);
            onSaved();
          }}
          onClose={() => setMoving(false)}
        />
      )}
      {status === 'saved' && (
        <p role="status" data-testid={`${TEST_ID}.saved`}>
          {t('credentials.program-subscription.saved')}
        </p>
      )}
      {typeof status === 'object' && (
        <p role="alert" data-testid={`${TEST_ID}.failed`} data-code={status.code}>
          {t('credentials.save-failed', { reason: reason(status.code) })}
        </p>
      )}
    </div>
  );
}
