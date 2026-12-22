// The login of a further Claude subscription on a platform device (KOR-69, ADR-090 section 2): the device is chosen by
// itself (an online one that announced `subscriptions`, `subscriptionDevices`), the `claude.login` request names the
// subscription (and, for a new one, its label and note); then the relay of the credentials section runs
// (`LoginRequest`: open the link, paste the code, done). The token is created on the device and never reaches this page.
// KOR-73 (ADR-100): with a device that runs logins side by side the record may be written first (own mailbox, use), the
// login carries the subscription as its slot and may register a new account; a login that needs this is refused for
// an older device (`no_device_available`). Without a device that can run the login the flow says so and names a
// missing login program (`loginDevices`, `login_cli_missing`; 2026-12-07). ADR-1892: with `org` the login of that
// organization's subscription by an active admin, on a device that holds the organization's key (`orgLoginDevices`).
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  type LoginInput,
  loginDevices,
  type NoDeviceCause,
  orgLoginDevices,
  startSubscriptionLogin,
} from '../../core/credentials/subscriptions';
import { type PreparedRequest, requestErrorCode } from '../../core/requests/client';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/subscription-login';

type Phase =
  | { readonly kind: 'starting' }
  | { readonly kind: 'none'; readonly cause: NoDeviceCause }
  /** `ownMailbox`: the subscription has its own mailbox, the device reads the relay's sign-in mail from it. */
  | { readonly kind: 'request'; readonly prepared: PreparedRequest; readonly ownMailbox: boolean }
  | { readonly kind: 'error'; readonly code: string };

export function SubscriptionLogin({
  input,
  org,
  onDone,
  onClose,
}: {
  readonly input: LoginInput;
  /** The organization that owns the subscription (ADR-1892): the login of an active admin goes to a device of the
   *  organization's key and names the organization; its check for humans is answered here like an own one. */
  readonly org?: string;
  readonly onDone: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [phase, setPhase] = useState<Phase>({ kind: 'starting' });
  // the input of the first render: a re-render of the caller (a new object) never starts a second login
  const first = useRef(input);
  const owner = useRef(org);
  useEffect(() => {
    if (phase.kind !== 'starting') return;
    let closed = false;
    const target = owner.current;
    const devices =
      target === undefined
        ? loginDevices(app.tasks)
        : orgLoginDevices(app.tasks, target, first.current.ownMailbox === true);
    devices
      .then(async (found) => {
        if (closed) return;
        if (found.preselected === null) return setPhase({ kind: 'none', cause: found.cause });
        const prepared = await startSubscriptionLogin(
          app.tasks,
          found.preselected,
          first.current,
          found.parallel,
          target,
        );
        if (!closed) setPhase({ kind: 'request', prepared, ownMailbox: first.current.ownMailbox === true });
      })
      .catch((error: unknown) => {
        if (!closed) setPhase({ kind: 'error', code: requestErrorCode(error) });
      });
    // "Close" or a new attempt: a late answer changes nothing that is shown and starts nothing more
    return () => {
      closed = true;
    };
  }, [app, phase]);
  const done = useCallback(() => onDone(), [onDone]);
  const retry = () => setPhase({ kind: 'starting' });
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid="sublogin.flow">
      {phase.kind === 'starting' && (
        <p aria-live="polite" data-testid="sublogin.starting">
          {t('subscription-login.starting')}
        </p>
      )}
      {phase.kind === 'none' && (
        <p role="alert" data-testid="sublogin.no-device" data-code={phase.cause ?? ''}>
          {phase.cause === 'login_cli_missing'
            ? t('subscription-login.login-cli-missing')
            : t('subscription-login.no-device')}
        </p>
      )}
      {phase.kind === 'error' && (
        <>
          <p role="alert" data-testid="sublogin.failed" data-code={phase.code}>
            {t('subscription-login.failed', { reason: reason(phase.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={retry} data-testid="sublogin.retry">
            {t('subscription-login.retry')}
          </button>
        </>
      )}
      {phase.kind === 'request' && (
        <LoginRequest prepared={phase.prepared} ownMailbox={phase.ownMailbox} onDone={done} onRetry={retry} />
      )}
      <button type="button" className={BUTTON} onClick={onClose} data-testid="sublogin.close">
        {t('subscription-login.close')}
      </button>
    </section>
  );
}
