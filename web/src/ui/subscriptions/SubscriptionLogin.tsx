// The login of a subscription of either provider on a platform device (KOR-69, ADR-090 section 2; the owner's order of
// 2026-12-27: both log in alike): the device is chosen by itself (`loginDevices`), the login request names the
// subscription (and, for a new one, its label and note); then the flow of the credentials section runs
// (`LoginRequest`: the link and the code, done). The token is created on the device and never reaches this page. KOR-73
// (ADR-100): with a device that runs logins side by side the subscription may hold its own mailbox, the login carries
// it as its slot and may register a new account; a login that needs this is refused for an older device
// (`no_device_available`), and a new one of the second provider gets its use once its login is done (`finishLogin`);
// closing before that says that the use is not saved (`CloseLogin`).
// Without a device that can run the login the flow says so and names a missing login program (`login_cli_missing`;
// 2026-12-07). ADR-1892: with `org` the login of that organization's subscription by an active admin, on a device that
// holds the organization's key (`orgLoginDevices`). Once such a login ended, `refuseSameAccount` compares its account
// with the organization's others of its provider: a second login of one account is taken back and refused with the
// title of the one that stays (ADR-1882, "One account, one record"), and the ones it was not compared with are named
// (`NotComparedNote`). A person's duplicate is the hub's to name (`account_ref`). ADR-106: a finished login whose
// screen was taken over stays shown until the person closes it (`loginTakenOver`).
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  finishLogin,
  type LoginInput,
  loginDevices,
  type NoDeviceCause,
  orgLoginDevices,
  orgsAfterLogin,
  type Program,
  startSubscriptionLogin,
} from '../../core/credentials/subscriptions';
import { type PreparedRequest, requestErrorCode } from '../../core/requests/client';
import { type NotCompared, refuseSameAccount, revokeUrl } from '../../core/subscriptions/orgmanage';
import { programLoginRefusal } from '../../core/subscriptions/refusals';
import { loginTakenOver } from '../browser/TakeOver';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useAppEnv } from '../shell/context';
import { CloseLogin } from './CloseLogin';
import { NotComparedNote } from './NotComparedNote';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

type Phase =
  | { readonly kind: 'starting' }
  | { readonly kind: 'none'; readonly cause: NoDeviceCause }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest }
  | { readonly kind: 'error'; readonly code: string }
  /** The login is stored, what is left failed (`finishLogin`): it is tried again alone. */
  | { readonly kind: 'unfinished'; readonly code: string };

/** The comparison of an organization's login that is stored, with the organization's others of its provider. */
type Check =
  | { readonly kind: 'checking' }
  /** The comparison failed: it is tried again alone. */
  | { readonly kind: 'unchecked'; readonly code: string }
  /** The login stays; it was not compared with some of the organization's records. */
  | { readonly kind: 'partly'; readonly items: readonly NotCompared[] }
  | { readonly kind: 'refused'; readonly title: string };

/** Why no device takes the login: of the organization's devices, or of the user's own. */
function noDevice(org: boolean, cause: NoDeviceCause): string {
  if (cause === 'login_cli_missing') return 'subscription-login.login-cli-missing';
  if (!org) return 'subscription-login.no-device';
  return cause === null ? 'subscription-login.org.no-device' : 'subscription-login.refusal.program_device_outdated';
}

function AccountCheck({
  check,
  program,
  onCheck,
}: {
  readonly check: Check;
  readonly program: Program;
  readonly onCheck: () => void;
}) {
  const { t } = useI18n();
  const refusal = useRefusal();
  if (check.kind === 'checking')
    return (
      <p aria-live="polite" data-testid="sublogin.checking">
        {t('subscription-login.org.checking')}
      </p>
    );
  if (check.kind === 'unchecked')
    return (
      <>
        <p role="alert" data-testid="sublogin.unchecked" data-code={check.code}>
          {t('subscription-login.org.unchecked', { reason: refusal(check.code) })}
        </p>
        <button type="button" className={BUTTON} onClick={onCheck} data-testid="sublogin.check">
          {t('subscription-login.retry')}
        </button>
      </>
    );
  if (check.kind === 'partly')
    return (
      <NotComparedNote
        text={t('subscription-login.org.not-compared.login')}
        items={check.items}
        testId="sublogin.not-compared"
      />
    );
  return (
    <p role="alert" data-testid="sublogin.refused">
      {t('subscription-login.org.same-account', { title: check.title, url: revokeUrl(program) })}
    </p>
  );
}

/** A refused start as the page words it: the second provider's names its record as the request's slot. */
const REFUSAL: Readonly<Record<Program, (error: unknown) => unknown>> = {
  claude: (error) => error,
  openai: programLoginRefusal,
};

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
        ? loginDevices(app.tasks, first.current.program)
        : orgLoginDevices(app.tasks, target, first.current.ownMailbox === true, first.current.program);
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
        if (!closed) setPhase({ kind: 'error', code: failureCode(REFUSAL[first.current.program](error)) });
      });
    // "Close" or a new attempt: a late answer changes nothing that is shown and starts nothing more
    return () => {
      closed = true;
    };
  }, [app, phase]);
  const finished = useRef(onDone);
  const left = useRef(onLeft);
  useEffect(() => {
    finished.current = onDone;
    left.current = onLeft;
  }, [onDone, onLeft]);
  // whoever took the screen over still has to read why the connection ended: "Close" then reports the login as done
  const [kept, setKept] = useState(false);
  const [check, setCheck] = useState<Check | null>(null);
  const prepared = phase.kind === 'request' ? phase.prepared : null;
  const done = useCallback(() => {
    const taken = prepared !== null && loginTakenOver(app.store, prepared);
    if (taken) setKept(true);
    if (owner.current !== undefined) return setCheck({ kind: 'checking' });
    finishLogin(app.tasks, first.current).then(
      () => {
        if (!taken) finished.current();
      },
      (error: unknown) => setPhase({ kind: 'unfinished', code: failureCode(error) }),
    );
  }, [app, prepared]);
  useEffect(() => {
    const target = owner.current;
    if (check?.kind !== 'checking' || target === undefined) return;
    let closed = false;
    const { plain, program, subscriptionId } = first.current;
    refuseSameAccount(app.tasks, target, plain === true ? null : subscriptionId, program).then(
      ({ refused, notCompared }) => {
        if (closed) return;
        if (refused !== null) setCheck({ kind: 'refused', title: refused });
        else if (notCompared.length > 0) setCheck({ kind: 'partly', items: notCompared });
        else if (kept) setCheck(null);
        else finished.current();
      },
      (error: unknown) => {
        if (!closed) setCheck({ kind: 'unchecked', code: requestErrorCode(error) });
      },
    );
    return () => {
      closed = true;
    };
  }, [app, check, kept]);
  useEffect(() => {
    if (!kept) return;
    return () => left.current?.();
  }, [kept]);
  const retry = () => setPhase({ kind: 'starting' });
  // a login that ended changed the list, whatever became of its use or its check: the caller reads it again, by
  // `onLeft` where it has one for a login that stays shown
  const ended = kept ? onLeft === undefined : check !== null || phase.kind === 'unfinished';
  const running = phase.kind === 'starting' || phase.kind === 'request';
  const pending = running && !kept && check === null && orgsAfterLogin(input).length > 0;
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid="sublogin.flow">
      {phase.kind === 'starting' && (
        <p aria-live="polite" data-testid="sublogin.starting">
          {t('subscription-login.starting')}
        </p>
      )}
      {phase.kind === 'none' && (
        <p role="alert" data-testid="sublogin.no-device" data-code={phase.cause ?? ''}>
          {t(noDevice(org !== undefined, phase.cause))}
        </p>
      )}
      {phase.kind === 'error' && (
        <p role="alert" data-testid="sublogin.failed" data-code={phase.code}>
          {t('subscription-login.failed', { reason: refusal(phase.code) })}
        </p>
      )}
      {(phase.kind === 'none' || phase.kind === 'error') && (
        <button type="button" className={BUTTON} onClick={retry} data-testid="sublogin.retry">
          {t('subscription-login.retry')}
        </button>
      )}
      {phase.kind === 'request' && (check === null || kept) && (
        <LoginRequest program={input.program} prepared={phase.prepared} onDone={done} onRetry={retry} />
      )}
      {check !== null && (
        <AccountCheck check={check} program={input.program} onCheck={() => setCheck({ kind: 'checking' })} />
      )}
      {phase.kind === 'unfinished' && (
        <>
          <p role="alert" data-testid="sublogin.unfinished" data-code={phase.code}>
            {t('subscription-login.use.unfinished', { reason: refusal(phase.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={done} data-testid="sublogin.finish">
            {t('subscription-login.retry')}
          </button>
        </>
      )}
      <CloseLogin pending={pending} onClose={ended ? onDone : onClose} testId="sublogin.close" />
    </section>
  );
}
