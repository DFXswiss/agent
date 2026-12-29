// The user's own subscription login of one provider (06-web.md section 8.2), the same for both: a record under the user's
// `CK` in the list of the credentials (`CredentialList.tsx`), sealed and stored by the browser
// (`PUT /v1/me/credentials/{kind}` with `expected_version`), opened by the devices that hold the user's `CK`. Two ways
// in: the login on a device (`ProgramLogin.tsx`, given as `children`: the device stores the record itself), or a password
// field for a login's token; the fields are cleared after saving and the token is never shown again. Nothing is saved
// without the account's own address (ADR-1892 section 6e): a token of the second provider names it, with an optional
// expiry beside it, and one that does not is not taken; a long-lived token of the first one names none, so its address is
// a required field. A saved token keeps the use of the login it replaces, so the page says when that one leaves the own
// sessions out, as after a login on a device: by the body the save sealed (`storeCredential`), whatever a later read of
// the records brings. In the same way it says when the token took the place of a login that renewed itself. Its name, its
// note and a move to an organization are on "Manage subscriptions", as for every subscription (PR-3381).
import { type FormEvent, type ReactNode, useState } from 'react';
import { tokenAddress } from '../../../../core/credentials/address';
import {
  longTokenBody,
  programSubscriptionBody,
  storeCredential,
  type StoredCredential,
} from '../../../../core/credentials/records';
import { kindOfProvider, type Program } from '../../../../core/credentials/subscriptions';
import { Info, InfoRow } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { failureCode, useRefusal } from '../../../subscriptions/refusal';
import { PRIMARY } from './DevicePicker';

type Status = 'idle' | 'saving' | { readonly saved: StoredCredential } | { readonly code: string };

/** What a login entered by hand is made of beside its token (module comment). */
interface Form {
  readonly title: string;
  /** The field beside the token: its name and its label. The address has an explanation behind its (i). */
  readonly field: 'email' | 'expires';
  readonly label: string;
  /** The body of the token and that field, null when nothing can be saved yet. */
  readonly body: (token: string, value: string) => unknown;
  /** Whether the token itself has to name the account's address. */
  readonly named: boolean;
}

const FORMS: Readonly<Record<Program, Form>> = {
  claude: {
    title: 'credentials.claude.title',
    field: 'email',
    label: 'credentials.claude.email',
    body: longTokenBody,
    named: false,
  },
  openai: {
    title: 'credentials.program-subscription.title',
    field: 'expires',
    label: 'credentials.program-subscription.expires-label',
    body: programSubscriptionBody,
    named: true,
  },
};

export function ProgramSubscription({
  provider,
  stored,
  said,
  onSaved,
  children,
}: {
  readonly provider: Program;
  readonly stored: boolean;
  /** The login on a device above says already that the own sessions are left out. */
  readonly said: boolean;
  readonly onSaved: () => void;
  /** The control of the login on a device. */
  readonly children: ReactNode;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [token, setToken] = useState('');
  const [value, setValue] = useState('');
  const [status, setStatus] = useState<Status>('idle');
  const form = FORMS[provider];
  const testId = `${provider}-subscription`;
  const fieldId = `${testId}-${form.field}`;
  const body = form.body(token, value);
  const unnamed = form.named && token.trim() !== '' && tokenAddress(token.trim()) === null;
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (body === null) return;
    setStatus('saving');
    try {
      const saved = await storeCredential(app.tasks, kindOfProvider(provider), body);
      setToken('');
      setValue('');
      setStatus({ saved });
      onSaved();
    } catch (error) {
      setStatus({ code: failureCode(error) });
    }
  };
  const saved = typeof status === 'object' && 'saved' in status ? status.saved : null;
  return (
    <div className="flex flex-col gap-2" data-testid={testId}>
      <h3 className="font-semibold">{t(form.title)}</h3>
      {children}
      <form className="flex flex-col gap-2" onSubmit={(event) => void save(event)}>
        <label htmlFor={`${testId}-input`}>
          {stored ? t('credentials.program-subscription.replace') : t('credentials.program-subscription.label')}
        </label>
        <input
          id={`${testId}-input`}
          type="password"
          className="min-h-11 rounded border border-gray-400 px-4 font-mono"
          autoComplete="off"
          spellCheck={false}
          value={token}
          onChange={(event) => setToken(event.target.value)}
          {...(unnamed && { 'aria-describedby': `${testId}.unnamed` })}
          data-testid={`${testId}.input`}
        />
        {unnamed && (
          <p id={`${testId}.unnamed`} className="text-sm text-gray-700" data-testid={`${testId}.unnamed`}>
            {t('credentials.program-subscription.unnamed')}
          </p>
        )}
        <InfoRow
          info={
            form.field === 'email' && (
              <Info topic={t(form.label)} testId={`${testId}.email.info`}>
                {t('credentials.program-subscription.email.info')}
              </Info>
            )
          }
        >
          <label htmlFor={fieldId}>{t(form.label)}</label>
        </InfoRow>
        <input
          id={fieldId}
          type={form.field === 'email' ? 'email' : 'text'}
          required={form.field === 'email'}
          className="min-h-11 rounded border border-gray-400 px-4 font-mono"
          autoComplete="off"
          spellCheck={false}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          data-testid={`${testId}.${form.field}`}
        />
        <button
          type="submit"
          className={PRIMARY}
          disabled={body === null || status === 'saving'}
          data-testid={`${testId}.save`}
        >
          {t('credentials.program-subscription.save')}
        </button>
      </form>
      {saved !== null && (
        <p role="status" data-testid={`${testId}.saved`}>
          {t('credentials.program-subscription.saved')}
        </p>
      )}
      {saved?.replacedLogin === true && (
        <p role="status" data-testid={`${testId}.replaced`}>
          {t('credentials.program-subscription.replaced')}
        </p>
      )}
      {saved !== null && !saved.ownSessions && !said && (
        <p role="status" data-testid={`${testId}.choose-use`}>
          {t('credentials.login.choose-use')}
        </p>
      )}
      {typeof status === 'object' && 'code' in status && (
        <p role="alert" data-testid={`${testId}.failed`} data-code={status.code}>
          {t('credentials.save-failed', { reason: reason(status.code) })}
        </p>
      )}
    </div>
  );
}
