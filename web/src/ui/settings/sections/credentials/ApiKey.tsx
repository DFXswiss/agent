// An own API key (06-web.md section 8.2): the Anthropic API key of the first agent program, or - with `kind`
// `openai_api_key` - the API key of the second agent program, which is handled exactly like the first program's (the
// owner decision of 2026-12-14, ADR-1027). A password field; "Save" encrypts the key under the current `CK` and stores
// it (`PUT /v1/me/credentials/{kind}` with `expected_version`). The field is cleared after saving; the stored key is
// never shown again. "Check key" asks an execution device whether the Anthropic key works (the check of the second
// program's key comes with its provisioning on the devices).
import { type FormEvent, useState } from 'react';
import { putCredential } from '../../../../core/credentials/records';
import { requestErrorCode } from '../../../../core/requests/client';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { CheckFlow } from './CheckFlow';
import { BUTTON, PRIMARY } from './DevicePicker';
import '../../../../core/i18n/lazy/credentials';

const KEY_RE = /^[!-~]{1,4096}$/;

type Status = 'idle' | 'saving' | 'saved' | { readonly code: string };
export type ApiKeyKind = 'anthropic_api_key' | 'openai_api_key';

/** The title and the test ID of each kind's part (the first program's keeps its IDs). */
const PART: Readonly<Record<ApiKeyKind, { readonly title: string; readonly testId: string }>> = {
  anthropic_api_key: { title: 'credentials.api-key.title', testId: 'api-key' },
  openai_api_key: { title: 'credentials.api-key.openai.title', testId: 'openai-api-key' },
};

export function ApiKey({
  stored,
  onSaved,
  kind = 'anthropic_api_key',
}: {
  readonly stored: boolean;
  readonly onSaved: () => void;
  readonly kind?: ApiKeyKind;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [key, setKey] = useState('');
  const [status, setStatus] = useState<Status>('idle');
  const [checking, setChecking] = useState(false);
  const { title, testId } = PART[kind];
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
      <h3 className="font-semibold">{t(title)}</h3>
      <form className="flex flex-col gap-2" onSubmit={(event) => void save(event)}>
        <label htmlFor={`${testId}-input`}>
          {stored ? t('credentials.api-key.replace') : t('credentials.api-key.label')}
        </label>
        <input
          id={`${testId}-input`}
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
      {kind === 'anthropic_api_key' && stored && !checking && (
        <button type="button" className={BUTTON} onClick={() => setChecking(true)} data-testid={`${testId}.check`}>
          {t('credentials.api-key.check')}
        </button>
      )}
      {kind === 'anthropic_api_key' && checking && (
        <CheckFlow kind="anthropic_api_key" testId={`${testId}.check-flow`} onClose={() => setChecking(false)} />
      )}
    </div>
  );
}
