// A provider API key (06-web.md section 8.2): a password field; "Save" encrypts the key under the current `CK` and
// stores it with `expected_version`. The field is cleared after saving; the stored key is never shown again. "Check
// key" asks an execution device whether it works. Anthropic keeps the original DOM and test IDs.
import { type FormEvent, useState } from 'react';
import { putCredential } from '../../../../core/credentials/records';
import { requestErrorCode } from '../../../../core/requests/client';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { CheckFlow } from './CheckFlow';
import { BUTTON, PRIMARY } from './DevicePicker';

const KEY_RE = /^[!-~]{1,4096}$/;

type Status = 'idle' | 'saving' | 'saved' | { readonly code: string };
type Provider = 'anthropic' | 'openai';

export function ApiKey({
  provider,
  stored,
  onSaved,
}: {
  readonly provider: Provider;
  readonly stored: boolean;
  readonly onSaved: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [key, setKey] = useState('');
  const [status, setStatus] = useState<Status>('idle');
  const [checking, setChecking] = useState(false);
  const kind = provider === 'anthropic' ? 'anthropic_api_key' : 'openai_api_key';
  const testId = provider === 'anthropic' ? 'api-key' : 'openai-api-key';
  const inputId = `${testId}-input`;
  const valid = KEY_RE.test(key.trim());
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setStatus('saving');
    try {
      await putCredential(app.tasks, kind, { key: key.trim() });
      setKey('');
      setStatus('saved');
      onSaved();
    } catch (error) {
      setStatus({ code: requestErrorCode(error) });
    }
  };
  return (
    <div className="flex flex-col gap-2" data-testid={testId}>
      <h3 className="font-semibold">{t(`credentials.kind.${kind}`)}</h3>
      <form className="flex flex-col gap-2" onSubmit={(event) => void save(event)}>
        <label htmlFor={inputId}>
          {stored ? t('credentials.api-key.replace') : t('credentials.api-key.label')}
        </label>
        <input
          id={inputId}
          type="password"
          className="min-h-11 rounded border border-gray-400 px-3 font-mono"
          autoComplete="off"
          spellCheck={false}
          value={key}
          onChange={(event) => setKey(event.target.value)}
          data-testid={`${testId}.input`}
        />
        <button
          type="submit"
          className={PRIMARY}
          disabled={!valid || status === 'saving'}
          data-testid={`${testId}.save`}
        >
          {t('credentials.api-key.save')}
        </button>
      </form>
      {status === 'saved' && (
        <p role="status" data-testid={`${testId}.saved`}>
          {t('credentials.api-key.saved')}
        </p>
      )}
      {typeof status === 'object' && (
        <p role="alert" data-testid={`${testId}.failed`} data-code={status.code}>
          {t('credentials.save-failed', { reason: reason(status.code) })}
        </p>
      )}
      {stored && !checking && (
        <button
          type="button"
          className={BUTTON}
          onClick={() => setChecking(true)}
          data-testid={`${testId}.check`}
        >
          {t('credentials.api-key.check')}
        </button>
      )}
      {checking && (
        <CheckFlow kind={kind} testId={`${testId}.check-flow`} onClose={() => setChecking(false)} />
      )}
    </div>
  );
}
