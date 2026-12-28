// The login of a further Claude subscription on a platform device (KOR-69, ADR-090 section 2): the device is chosen by
// itself (an online one that announced `subscriptions`, `subscriptionDevices`), the `claude.login` request names the
// subscription (and, for a new one, its label and note); then the relay of the credentials section runs
// (`LoginRequest`: open the link, paste the code, done). The token is created on the device and never reaches this page.
// KOR-73 (ADR-100): with a device that runs logins side by side the login carries the subscription as its slot, runs
// with the stored record's own mailbox, may register a new account and brings a new subscription's own mailbox; a login
// that needs this is refused for an older device (`no_device_available`). Nothing is stored until the login is complete,
// and a new attempt names the same subscription. Without a device that can run the login the flow says so and names a
// missing login program (`loginDevices`, `login_cli_missing`; 2026-12-07). ADR-1892: with `org` the login of that
// organization's subscription by an active admin, on a device that holds the organization's key (`orgLoginDevices`).
// ADR-106: a finished login whose screen was taken over stays shown until the person closes it (`loginTakenOver`).
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  type LoginInput,
  loginDevices,
  type NoDeviceCause,
  orgLoginDevices,
  startSubscriptionLogin,
} from '../../core/credentials/subscriptions';
import type { PreparedRequest } from '../../core/requests/client';
import { loginTakenOver } from '../browser/TakeOver';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useAppEnv } from '../shell/context';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

type Phase =
  | { readonly kind: 'starting' }
  | { readonly kind: 'none'; readonly cause: NoDeviceCause }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest }
  | { readonly kind: 'error'; readonly code: string };

export function SubscriptionLogin({
  input,
  org,
  onDone,
  onClose,
  onLeft,
}: {
  readonly input: LoginInput;
  /** The organization that owns the subscription (ADR-1892): the login of an active admin goes to a device of the
   *  organization's key and names the organization; its check for humans is answered here like an own one. */
  readonly org?: string;
  readonly onDone: () => void;
  readonly onClose: () => void;
  /** Reads the caller's list again and nothing more: for a caller whose page offers other actions beside a finished
   *  login that stays shown. It is called once when that login goes away, by "Close" or by another action, in place of
   *  `onDone`, which would also close what the other action opened. */
  readonly onLeft?: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const refusal = useRefusal();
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
        : orgLoginDevices(app.tasks, target, first.current.ownMailbox === true || first.current.mailbox !== undefined);
    devices
      .then(async (found) => {
        if (closed) return;
        if (found.preselected === null) return setPhase({ kind: 'none', cause: found.cause });
        const prepared = await startSubscriptionLogin(
          app.tasks,
          found.preselected,
          { ...first.current, screen: found.screen },
          found.parallel,
          target,
        );
        if (!closed) setPhase({ kind: 'request', prepared });
      })
      .catch((error: unknown) => {
        if (!closed) setPhase({ kind: 'error', code: failureCode(error) });
      });
    // "Close" or a new attempt: a late answer changes nothing that is shown and starts nothing more
    return () => {
      closed = true;
    };
  }, [app, phase]);
  // whoever took the screen over still has to read why the connection ended: "Close" then reports the login as done
  const [kept, setKept] = useState(false);
  const prepared = phase.kind === 'request' ? phase.prepared : null;
  const done = useCallback(() => {
    if (prepared !== null && loginTakenOver(app.store, prepared)) setKept(true);
    else onDone();
  }, [app, prepared, onDone]);
  const left = useRef(onLeft);
  useEffect(() => {
    left.current = onLeft;
  }, [onLeft]);
  useEffect(() => {
    if (!kept) return;
    return () => left.current?.();
  }, [kept]);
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
            {t('subscription-login.failed', { reason: refusal(phase.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={retry} data-testid="sublogin.retry">
            {t('subscription-login.retry')}
          </button>
        </>
      )}
      {phase.kind === 'request' && <LoginRequest prepared={phase.prepared} onDone={done} onRetry={retry} />}
      <button
        type="button"
        className={BUTTON}
        onClick={kept && onLeft === undefined ? onDone : onClose}
        data-testid="sublogin.close"
      >
        {t('subscription-login.close')}
      </button>
    </section>
  );
}
