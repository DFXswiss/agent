// The login of an organization's subscription of the second agent program by an active admin (ADR-1882 as amended on
// 2026-12-25), the twin of `SubscriptionLogin` with `org`: the device is chosen by itself among those that hold the
// organization's key (`orgLoginDevices`), the `program.login` request names the organization and, for every record but
// its plain primary one, the record's ID; then the flow of every login (`LoginRequest`), automatic for a subscription
// with its own mailbox, else the address and the code to confirm. The device
// stores the record itself, the token never reaches this page. Once the login ended, `refuseSameAccount` compares its
// account with the organization's others: a second login of one account is taken back and refused with the title of the
// one that stays (ADR-1882, "One account, one record"), and the ones that do not open here are named
// (`NotComparedNote`).
import { useCallback, useEffect, useRef, useState } from 'react';
import { startProgramLogin } from '../../core/credentials/login';
import { orgLoginDevices, startSubscriptionLogin } from '../../core/credentials/subscriptions';
import { type PreparedRequest, requestErrorCode } from '../../core/requests/client';
import { type NotCompared, PROGRAM_REVOKE_URL, refuseSameAccount } from '../../core/subscriptions/orgmanage';
import { programLoginRefusal } from '../../core/subscriptions/refusals';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useAppEnv } from '../shell/context';
import { NotComparedNote } from './NotComparedNote';
import { useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

type Phase =
  | { readonly kind: 'starting' }
  | { readonly kind: 'none'; readonly outdated: boolean }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest }
  | { readonly kind: 'error'; readonly code: string }
  /** The login is stored and its account is compared; `unchecked` when that failed, which is tried again alone. */
  | { readonly kind: 'checking' }
  | { readonly kind: 'unchecked'; readonly code: string }
  /** The login stays; some of the organization's records do not open here and were not compared. */
  | { readonly kind: 'partly'; readonly items: readonly NotCompared[] }
  | { readonly kind: 'refused'; readonly title: string };

/** The organization's subscription the login fills: without an ID its plain primary record. */
export interface OrgProgramTarget {
  readonly org: string;
  readonly subscriptionId?: string;
  readonly name?: string;
  readonly note?: string;
  /** The subscription holds its own mailbox: the login runs by itself. */
  readonly ownMailbox?: boolean;
}

export function OrgProgramLogin({
  target,
  onDone,
  onClose,
}: {
  readonly target: OrgProgramTarget;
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
      const { org, subscriptionId, ...input } = first.current;
      const found = await orgLoginDevices(app.tasks, org, input.ownMailbox === true, 'openai');
      if (closed) return;
      if (found.preselected === null) return setPhase({ kind: 'none', outdated: found.cause === 'device_outdated' });
      const prepared =
        subscriptionId === undefined
          ? await startProgramLogin(app.tasks, found.preselected, { org })
          : await startSubscriptionLogin(
              app.tasks,
              found.preselected,
              { program: 'openai', subscriptionId, mode: 'manual', ...input },
              found.parallel,
              org,
            );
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
  const finished = useRef(onDone);
  useEffect(() => {
    finished.current = onDone;
  }, [onDone]);
  useEffect(() => {
    if (phase.kind !== 'checking') return;
    let closed = false;
    refuseSameAccount(app.tasks, first.current.org, first.current.subscriptionId ?? null).then(
      ({ refused, notCompared }) => {
        if (closed) return;
        if (refused !== null) setPhase({ kind: 'refused', title: refused });
        else if (notCompared.length > 0) setPhase({ kind: 'partly', items: notCompared });
        else finished.current();
      },
      (error: unknown) => {
        if (!closed) setPhase({ kind: 'unchecked', code: requestErrorCode(error) });
      },
    );
    return () => {
      closed = true;
    };
  }, [app, phase]);
  const check = useCallback(() => setPhase({ kind: 'checking' }), []);
  const retry = () => setPhase({ kind: 'starting' });
  // a login that ended changed the list, whatever became of it: the caller reads it again
  const ended = ['checking', 'unchecked', 'partly', 'refused'].includes(phase.kind);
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
      {phase.kind === 'request' && <LoginRequest prepared={phase.prepared} onDone={check} onRetry={retry} />}
      {phase.kind === 'checking' && (
        <p aria-live="polite" data-testid="orgprogram.checking">
          {t('subscription-login.org.checking')}
        </p>
      )}
      {phase.kind === 'unchecked' && (
        <>
          <p role="alert" data-testid="orgprogram.unchecked" data-code={phase.code}>
            {t('subscription-login.org.unchecked', { reason: refusal(phase.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={check} data-testid="orgprogram.check">
            {t('subscription-login.retry')}
          </button>
        </>
      )}
      {phase.kind === 'partly' && (
        <NotComparedNote
          text={t('subscription-login.org.not-compared.login')}
          items={phase.items}
          testId="orgprogram.not-compared"
        />
      )}
      {phase.kind === 'refused' && (
        <p role="alert" data-testid="orgprogram.refused">
          {t('subscription-login.org.same-account', { title: phase.title, url: PROGRAM_REVOKE_URL })}
        </p>
      )}
      <button type="button" className={BUTTON} onClick={ended ? onDone : onClose} data-testid="orgprogram.close">
        {t('subscription-login.close')}
      </button>
    </section>
  );
}
