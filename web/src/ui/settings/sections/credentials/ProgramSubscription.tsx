// The subscription login of the second agent program (`openai_subscription`, 06-web.md section 8.2): handled exactly
// like the first program's credentials (the owner decision of 2026-12-14, ADR-1027) - a record under the user's `CK`
// in the same list (`CredentialList.tsx`), sealed and stored by the browser (`PUT /v1/me/credentials/openai_subscription`
// with `expected_version`), opened by the devices that hold the user's `CK`. Two ways in: the login on a device
// (`ProgramLogin.tsx`, the request `program.login`, like the first program's login: the device stores the record
// itself), or a password field for a login's token with an optional expiry; the field is cleared after saving and the
// token is never shown again. Nothing is saved without the account's own address (ADR-1892 section 6e): only a token
// that names it is taken, never an entered address, and the field says so. Its name, its note and a move to an
// organization are on "Manage subscriptions", as for every subscription (PR-3381).
import { type FormEvent, useState } from 'react';
import { tokenAddress } from '../../../../core/credentials/address';
import { programSubscriptionBody, putCredential } from '../../../../core/credentials/records';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { failureCode, useRefusal } from '../../../subscriptions/refusal';
import { PRIMARY } from './DevicePicker';
import { ProgramLogin } from './ProgramLogin';

type Status = 'idle' | 'saving' | 'saved' | { readonly code: string };
const TEST_ID = 'openai-subscription';
const NOTHING = () => undefined;

export function ProgramSubscription({
  stored,
  automatic,
  ended = false,
  onSaved,
  asked = false,
  onAsked = NOTHING,
}: {
  readonly stored: boolean;
  /** A mailbox is stored: the login may run by itself. */
  readonly automatic: boolean;
  /** Whether the stored login has ended (`LoginState`). */
  readonly ended?: boolean;
  readonly onSaved: () => void;
  /** Whether a link asks for the login, and what clears that request once it is answered (`ProgramLogin`). */
  readonly asked?: boolean;
  readonly onAsked?: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [token, setToken] = useState('');
  const [expiresAt, setExpiresAt] = useState('');
  const [status, setStatus] = useState<Status>('idle');
  const body = programSubscriptionBody(token, expiresAt);
  const unnamed = token.trim() !== '' && tokenAddress(token.trim()) === null;
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (body === null) return;
    setStatus('saving');
    try {
      await putCredential(app.tasks, 'openai_subscription', body);
      setToken('');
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
      <ProgramLogin login={{ stored, ended }} automatic={automatic} onDone={onSaved} asked={asked} onAsked={onAsked} />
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
          {...(unnamed && { 'aria-describedby': `${TEST_ID}.unnamed` })}
          data-testid={`${TEST_ID}.input`}
        />
        {unnamed && (
          <p id={`${TEST_ID}.unnamed`} className="text-sm text-gray-700" data-testid={`${TEST_ID}.unnamed`}>
            {t('credentials.program-subscription.unnamed')}
          </p>
        )}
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
