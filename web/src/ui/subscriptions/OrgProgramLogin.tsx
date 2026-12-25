// The login of an organization's subscription of the second agent program by an active admin (ADR-1882 as amended on
// 2026-12-25), the twin of `SubscriptionLogin` with `org`: the device is chosen by itself among those that hold the
// organization's key (`orgLoginDevices`), the `program.login` request names the organization and, for every record but
// its plain primary one, the record's ID; then the address and the code to confirm (`ProgramLoginRequest`). The device
// stores the record itself, the token never reaches this page.
import { useEffect, useRef, useState } from 'react';
import { type ProgramLoginTarget, startProgramLogin } from '../../core/credentials/login';
import { orgLoginDevices, PROGRAM_LOGIN } from '../../core/credentials/subscriptions';
import { type PreparedRequest, requestErrorCode } from '../../core/requests/client';
import { programLoginRefusal } from '../../core/subscriptions/refusals';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { ProgramLoginRequest } from '../settings/sections/credentials/ProgramLogin';
import { useAppEnv } from '../shell/context';
import { useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

type Phase =
  | { readonly kind: 'starting' }
  | { readonly kind: 'none'; readonly outdated: boolean }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest }
  | { readonly kind: 'error'; readonly code: string };

export function OrgProgramLogin({
  target,
  onDone,
  onClose,
}: {
  readonly target: ProgramLoginTarget;
  readonly onDone: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const refusal = useRefusal();
  const [phase, setPhase] = useState<Phase>({ kind: 'starting' });
  // the target of the first render: a re-render of the caller (a new object) never starts a second login
  const first = useRef(target);
  useEffect(() => {
    if (phase.kind !== 'starting') return;
    let closed = false;
    const start = async () => {
      const found = await orgLoginDevices(app.tasks, first.current.org, false, PROGRAM_LOGIN);
      if (closed) return;
      if (found.preselected === null) return setPhase({ kind: 'none', outdated: found.cause === 'device_outdated' });
      const prepared = await startProgramLogin(app.tasks, found.preselected, first.current);
      if (!closed) setPhase({ kind: 'request', prepared });
    };
    start().catch((error: unknown) => {
      if (!closed) setPhase({ kind: 'error', code: requestErrorCode(programLoginRefusal(error)) });
    });
    // "Close" or a new attempt: a late answer changes nothing that is shown and starts nothing more
    return () => {
      closed = true;
    };
  }, [app, phase]);
  const retry = () => setPhase({ kind: 'starting' });
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid="orgprogram">
      {phase.kind === 'starting' && (
        <p aria-live="polite" data-testid="orgprogram.starting">
          {t('subscription-login.starting')}
        </p>
      )}
      {phase.kind === 'none' && (
        <p role="alert" data-testid="orgprogram.no-device" data-outdated={phase.outdated}>
          {t(
            phase.outdated ? 'subscription-login.refusal.program_device_outdated' : 'subscription-login.org.no-device',
          )}
        </p>
      )}
      {phase.kind === 'error' && (
        <p role="alert" data-testid="orgprogram.failed" data-code={phase.code}>
          {t('subscription-login.failed', { reason: refusal(phase.code) })}
        </p>
      )}
      {(phase.kind === 'error' || phase.kind === 'none') && (
        <button type="button" className={BUTTON} onClick={retry} data-testid="orgprogram.retry">
          {t('subscription-login.retry')}
        </button>
      )}
      {phase.kind === 'request' && <ProgramLoginRequest prepared={phase.prepared} onDone={onDone} onRetry={retry} />}
      <button type="button" className={BUTTON} onClick={onClose} data-testid="orgprogram.close">
        {t('subscription-login.close')}
      </button>
    </section>
  );
}
