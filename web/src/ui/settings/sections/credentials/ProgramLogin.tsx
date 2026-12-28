// The device login of the second agent program's subscription (`program.login`, 06-web.md section 8.2; the owner
// decision of 2026-12-14): like the first program's login (`LoginFlow.tsx`) the owner picks a device that can run it
// (`plainProgramLoginDevices`: its runner announced `login.program`, and it drops nothing the stored record holds), the
// device runs the program's device-code login and answers `authorize` with the address (opened in a new tab) and, where the program shows one, the code to confirm
// there; it stores the owner's
// `openai_subscription` record under `CK` itself and answers `done` - the token never reaches this page. No code goes
// back from here: the person confirms at the provider. Shown only while the hub has `multi_agent` on (its caller,
// `ProgramSubscription.tsx`, is).
import { useEffect, useState } from 'react';
import { programLoginProgress, startProgramLogin } from '../../../../core/credentials/login';
import { plainProgramLoginDevices } from '../../../../core/credentials/subscriptions';
import type { PreparedRequest } from '../../../../core/requests/client';
import { Info, InfoRow } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { failureCode, useRefusal } from '../../../subscriptions/refusal';
import { BUTTON, DevicePicker, PRIMARY } from './DevicePicker';
import { loginLabel, type LoginState } from './loginState';
import { useRequestView } from './useRequestView';
import '../../../../core/i18n/lazy/credentials';

const TEST_ID = 'openai-login';

type Phase =
  | { readonly kind: 'pick' }
  | { readonly kind: 'starting' }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest }
  | { readonly kind: 'error'; readonly code: string };

/** One `program.login` request: waiting, the address and the code, the outcome (also of an organization's login,
 *  `ui/subscriptions/OrgProgramLogin.tsx`). */
export function ProgramLoginRequest({
  prepared,
  onDone,
  onRetry,
}: {
  readonly prepared: PreparedRequest;
  readonly onDone: () => void;
  readonly onRetry: () => void;
}) {
  const { t } = useI18n();
  const reason = useRefusal();
  const watched = useRequestView(prepared);
  const progress = watched.view === null ? { step: 'waiting' as const } : programLoginProgress(watched.view);
  const done = progress.step === 'done';
  useEffect(() => {
    if (done) onDone();
  }, [done, onDone]);
  return (
    <div className="flex flex-col gap-4">
      {progress.step === 'waiting' && (
        <p aria-live="polite" data-testid={`${TEST_ID}.waiting`}>
          {t('credentials.waiting')}
        </p>
      )}
      {progress.step === 'authorize' && (
        <div className="flex flex-col gap-2" data-testid={`${TEST_ID}.authorize`}>
          <InfoRow
            info={
              <Info topic={t('credentials.program-login.title')} testId="openai-login.info">
                {t('credentials.program-login.stored')}
              </Info>
            }
          >
            <p>{t('credentials.program-login.authorize')}</p>
          </InfoRow>
          <a
            className={`${PRIMARY} flex items-center`}
            href={progress.url}
            target="_blank"
            rel="noopener noreferrer"
            data-testid={`${TEST_ID}.open`}
          >
            {t('credentials.program-login.open')}
          </a>
          {progress.userCode !== null && (
            <p>
              {t('credentials.program-login.code')}{' '}
              <code className="font-mono text-lg" data-testid={`${TEST_ID}.code`}>
                {progress.userCode}
              </code>
            </p>
          )}
        </div>
      )}
      {done && (
        <p role="status" data-testid={`${TEST_ID}.done`}>
          {t('credentials.program-login.done')}
        </p>
      )}
      {progress.step === 'failed' && (
        <>
          <p role="alert" data-testid={`${TEST_ID}.failed`} data-code={progress.code}>
            {t('credentials.claude.failed', { reason: reason(progress.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={onRetry} data-testid={`${TEST_ID}.retry`}>
            {t('credentials.retry')}
          </button>
        </>
      )}
      {watched.readError !== null && (
        <p className="text-sm text-red-800" data-testid={`${TEST_ID}.read-failed`} data-code={watched.readError}>
          {t('credentials.read-failed', { reason: reason(watched.readError) })}
        </p>
      )}
    </div>
  );
}

/** The login of the ChatGPT subscription, its control named as the other provider's (`loginLabel`): the device picker,
 *  then the request. `asked` (a link that asks for the login, `RENEW_OPENAI`) opens the picker at once; a login that is
 *  running stays. Either way the request is answered (`onAsked`: its holder clears it), so it opens nothing a second
 *  time, also after this control was away. */
export function ProgramLogin({
  login,
  onDone,
  asked,
  onAsked,
}: {
  readonly login: LoginState;
  readonly onDone: () => void;
  readonly asked: boolean;
  /** A stable function. */
  readonly onAsked: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [phase, setPhase] = useState<Phase | null>(null);
  if (asked && phase === null) setPhase({ kind: 'pick' });
  useEffect(() => {
    if (asked) onAsked();
  }, [asked, onAsked]);
  const start = async (device: string) => {
    setPhase({ kind: 'starting' });
    try {
      setPhase({ kind: 'request', prepared: await startProgramLogin(app.tasks, device) });
    } catch (error) {
      setPhase({ kind: 'error', code: failureCode(error) });
    }
  };
  const retry = () => setPhase({ kind: 'pick' });
  if (phase === null)
    return (
      <button
        type="button"
        className={PRIMARY}
        onClick={retry}
        data-testid={`${TEST_ID}.connect`}
        data-renew={login.ended}
      >
        {t(loginLabel(login))}
      </button>
    );
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid={TEST_ID}>
      <h4 className="font-semibold">{t('credentials.program-login.title')}</h4>
      {phase.kind === 'pick' && (
        <DevicePicker
          testId={TEST_ID}
          startLabel={t('credentials.program-login.start')}
          onPick={(device) => void start(device)}
          load={plainProgramLoginDevices}
        />
      )}
      {phase.kind === 'starting' && <p data-testid={`${TEST_ID}.starting`}>{t('credentials.starting')}</p>}
      {phase.kind === 'error' && (
        <>
          <p role="alert" data-testid={`${TEST_ID}.failed`} data-code={phase.code}>
            {t('credentials.claude.failed', { reason: reason(phase.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={retry} data-testid={`${TEST_ID}.retry`}>
            {t('credentials.retry')}
          </button>
        </>
      )}
      {phase.kind === 'request' && <ProgramLoginRequest prepared={phase.prepared} onDone={onDone} onRetry={retry} />}
      <button type="button" className={BUTTON} onClick={() => setPhase(null)} data-testid={`${TEST_ID}.close`}>
        {t('credentials.close')}
      </button>
    </section>
  );
}
