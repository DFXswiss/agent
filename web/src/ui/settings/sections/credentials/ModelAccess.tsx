// The model access of the families `openai` and `google` on the page "Model access" (ADR-1027; ADR-538 sections 1 to
// 4, rule E-62), shown only while the hub has the feature `multi_agent` on. Four separate parts: the API key and the
// subscription login of each family. Such a record is sealed only to the central executors (`core/credentials/
// central.ts`): the browser cannot read it back, so each part shows what the hub holds - stored or not, its version,
// whether a central executor can use it now - and offers save or replace, remove, a check and the login. The check
// and the login run on the central executor the hub names, never on a runner device: no device picker.
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import {
  type ModelCredential,
  type ModelKind,
  listModelCredentials,
  putModelCredential,
  removeModelCredential,
  startModelCheck,
  startModelLogin,
} from '../../../../core/credentials/central';
import { checkProgress } from '../../../../core/credentials/login';
import { type PreparedRequest, latestResponse, requestErrorCode } from '../../../../core/requests/client';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { BUTTON, PRIMARY } from './DevicePicker';
import { useRequestView } from './useRequestView';

const KEY_RE = /^[!-~]{1,4096}$/;

type Family = 'openai' | 'google';
type Status = 'idle' | 'busy' | 'saved' | 'removed' | { readonly code: string };

function Outcome({ status, testId }: { readonly status: Status; readonly testId: string }) {
  const { t } = useI18n();
  const reason = useReason();
  if (status === 'saved' || status === 'removed')
    return (
      <p role="status" data-testid={`${testId}.${status}`}>
        {t(`credentials.model.${status}`)}
      </p>
    );
  if (typeof status !== 'object') return null;
  return (
    <p role="alert" data-testid={`${testId}.failed`} data-code={status.code}>
      {t('credentials.save-failed', { reason: reason(status.code) })}
    </p>
  );
}

function Stored({ stored, testId }: { readonly stored: ModelCredential | undefined; readonly testId: string }) {
  const { t } = useI18n();
  if (stored === undefined)
    return (
      <p className="text-sm" data-testid={`${testId}.none`}>
        {t('credentials.model.none')}
      </p>
    );
  return (
    <p className="text-sm" data-testid={`${testId}.stored`} data-usable={stored.usable}>
      {t(stored.usable ? 'credentials.model.stored' : 'credentials.model.stored-unusable', {
        version: String(stored.version),
      })}
    </p>
  );
}

function CheckResult({ prepared, testId }: { readonly prepared: PreparedRequest; readonly testId: string }) {
  const { t } = useI18n();
  const reason = useReason();
  const { view } = useRequestView(prepared);
  const progress = view === null ? { step: 'waiting' as const } : checkProgress(view);
  if (progress.step === 'waiting') return <p data-testid={`${testId}.waiting`}>{t('credentials.waiting')}</p>;
  if (progress.step === 'failed')
    return (
      <p role="alert" data-testid={`${testId}.check-failed`} data-code={progress.code}>
        {t('credentials.check.failed', { reason: reason(progress.code) })}
      </p>
    );
  return (
    <p role="status" data-testid={`${testId}.result`} data-valid={progress.valid}>
      {progress.valid ? t('credentials.check.valid') : t('credentials.check.invalid')}
    </p>
  );
}

function LoginResult({ prepared, testId }: { readonly prepared: PreparedRequest; readonly testId: string }) {
  const { t } = useI18n();
  const reason = useReason();
  const { view } = useRequestView(prepared);
  const last = view === null ? null : latestResponse(view);
  const body = last?.body as { step?: string; url?: string; user_code?: string; code?: string } | undefined;
  if (body?.step === 'authorize')
    return (
      <div className="flex flex-col gap-1" data-testid={`${testId}.authorize`}>
        <a href={body.url} target="_blank" rel="noreferrer noopener" className="underline">
          {t('credentials.model.login-open')}
        </a>
        {body.user_code !== undefined && (
          <p>
            {t('credentials.model.login-code')} <code data-testid={`${testId}.user-code`}>{body.user_code}</code>
          </p>
        )}
      </div>
    );
  if (body?.step === 'done')
    return (
      <p role="status" data-testid={`${testId}.logged-in`}>
        {t('credentials.model.logged-in')}
      </p>
    );
  if (body?.step === 'failed')
    return (
      <p role="alert" data-testid={`${testId}.login-failed`} data-code={body.code}>
        {t('credentials.check.failed', { reason: reason(body.code ?? 'unavailable') })}
      </p>
    );
  return <p data-testid={`${testId}.waiting`}>{t('credentials.waiting')}</p>;
}

function useRun(onChanged: () => void) {
  const [status, setStatus] = useState<Status>('idle');
  const run = async (work: () => Promise<unknown>, done: Status) => {
    setStatus('busy');
    try {
      await work();
      setStatus(done);
      onChanged();
    } catch (error) {
      setStatus({ code: requestErrorCode(error) });
    }
  };
  return { status, run };
}

function KeyPart({
  family,
  kind,
  stored,
  onChanged,
}: {
  readonly family: Family;
  readonly kind: ModelKind;
  readonly stored: ModelCredential | undefined;
  readonly onChanged: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const testId = `model.${kind}`;
  const [key, setKey] = useState('');
  const [check, setCheck] = useState<PreparedRequest | { readonly code: string } | null>(null);
  const { status, run } = useRun(onChanged);
  const save = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      await putModelCredential(app.tasks, kind, key.trim());
      setKey('');
    }, 'saved');
  };
  const startCheck = async () => {
    try {
      setCheck(await startModelCheck(app.tasks, kind));
    } catch (error) {
      setCheck({ code: requestErrorCode(error) });
    }
  };
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <h4 className="font-semibold">{t(`credentials.model.${family}.api-key`)}</h4>
      <Stored stored={stored} testId={testId} />
      <form className="flex flex-col gap-2" onSubmit={save}>
        <label htmlFor={`${testId}.input`}>
          {stored === undefined ? t('credentials.api-key.label') : t('credentials.api-key.replace')}
        </label>
        <input
          id={`${testId}.input`}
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
          disabled={!KEY_RE.test(key.trim()) || status === 'busy'}
          data-testid={`${testId}.save`}
        >
          {t('credentials.api-key.save')}
        </button>
      </form>
      {stored !== undefined && (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={BUTTON} onClick={() => void startCheck()} data-testid={`${testId}.check`}>
            {t('credentials.api-key.check')}
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={status === 'busy'}
            onClick={() => void run(() => removeModelCredential(app.tasks, kind), 'removed')}
            data-testid={`${testId}.remove`}
          >
            {t('credentials.model.remove')}
          </button>
        </div>
      )}
      {check !== null && 'code' in check && <CheckFailed code={check.code} testId={testId} />}
      {check !== null && 'envelope' in check && <CheckResult prepared={check} testId={testId} />}
      <Outcome status={status} testId={testId} />
    </section>
  );
}

function CheckFailed({ code, testId }: { readonly code: string; readonly testId: string }) {
  const { t } = useI18n();
  const reason = useReason();
  return (
    <p role="alert" data-testid={`${testId}.check-failed`} data-code={code}>
      {t('credentials.check.failed', { reason: reason(code) })}
    </p>
  );
}

function LoginPart({
  family,
  kind,
  stored,
  onChanged,
}: {
  readonly family: Family;
  readonly kind: 'openai_subscription' | 'google_subscription';
  readonly stored: ModelCredential | undefined;
  readonly onChanged: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const testId = `model.${kind}`;
  const [login, setLogin] = useState<PreparedRequest | { readonly code: string } | null>(null);
  const { status, run } = useRun(onChanged);
  const start = async () => {
    try {
      setLogin(await startModelLogin(app.tasks, kind));
    } catch (error) {
      setLogin({ code: requestErrorCode(error) });
    }
  };
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <h4 className="font-semibold">{t(`credentials.model.${family}.subscription`)}</h4>
      <p className="text-sm">{t(`credentials.model.${family}.subscription-intro`)}</p>
      <Stored stored={stored} testId={testId} />
      <div className="flex flex-wrap gap-2">
        <button type="button" className={PRIMARY} onClick={() => void start()} data-testid={`${testId}.login`}>
          {stored === undefined ? t('credentials.model.login') : t('credentials.model.relogin')}
        </button>
        {stored !== undefined && (
          <button
            type="button"
            className={BUTTON}
            disabled={status === 'busy'}
            onClick={() => void run(() => removeModelCredential(app.tasks, kind), 'removed')}
            data-testid={`${testId}.remove`}
          >
            {t('credentials.model.remove')}
          </button>
        )}
      </div>
      {login !== null && 'code' in login && <CheckFailed code={login.code} testId={testId} />}
      {login !== null && 'envelope' in login && <LoginResult prepared={login} testId={testId} />}
      <Outcome status={status} testId={testId} />
    </section>
  );
}

/** The four parts of the families `openai` and `google` (module comment). */
export function ModelAccess() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [stored, setStored] = useState<readonly ModelCredential[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    listModelCredentials(app.tasks).then(
      (listed) => {
        setStored(listed.credentials);
        setError(null);
      },
      (failure: unknown) => setError(requestErrorCode(failure)),
    );
  }, [app]);
  useEffect(load, [load]);
  if (error !== null && stored === null)
    return (
      <p role="alert" data-testid="model.load-failed" data-code={error}>
        {t('credentials.load-failed', { reason: reason(error) })}
      </p>
    );
  if (stored === null) return <p data-testid="model.loading">{t('credentials.loading')}</p>;
  const find = (kind: ModelKind) => stored.find((item) => item.kind === kind);
  return (
    <div className="flex flex-col gap-6" data-testid="model">
      <h3 className="font-semibold">{t('credentials.model.title')}</h3>
      <p className="text-sm">{t('credentials.model.intro')}</p>
      <KeyPart family="openai" kind="openai_api_key" stored={find('openai_api_key')} onChanged={load} />
      <LoginPart family="openai" kind="openai_subscription" stored={find('openai_subscription')} onChanged={load} />
      <KeyPart family="google" kind="google_api_key" stored={find('google_api_key')} onChanged={load} />
      <LoginPart family="google" kind="google_subscription" stored={find('google_subscription')} onChanged={load} />
    </div>
  );
}
