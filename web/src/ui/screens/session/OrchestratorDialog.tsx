// The dialog "Make this session an orchestrator" (11-agent-access.md section 11, ADR-082 sections 6.3 and 9.8,
// ADR-432). On opening it asks the session's runner for keys (`requestOrchestrator`) and waits for the
// pairing (`waitForPairing`), then checks in the verified log that the organization is the user's private one and the
// device's signature over the keys' fingerprint under the device key of
// the verified platform log (`checkSessionPairing`; else `pairing_mismatch`). It names the session and its device and
// says that the session gets full access next to the user's other orchestrators and that its key stays inside the
// session on DFX hardware and ends with it. "Confirm with passkey" runs the
// login ceremony tagged with the pairing, unlocks the identity (without PRF: `prf_missing`), confirms exactly like a
// connected agent (`preparePairing`, `confirmPairing`: certificate, one batch per organization `alongside`,
// credential-key wraps) and then sends the signed handover (`handOver`). It waits for the session's claim by reading
// the agent list every `CLAIM_POLL_MS` (connected / failed). `pairing_gesture_required` and a cancelled ceremony offer
// the gesture again with the same confirmation values. A wait that ended without what it waited for (`stopOf`, e.g.
// `keys`: the session's VM registered no keys within `WAIT_MS`) says exactly that with the words of the page
// "Orchestrator" (`hosted.stop.*`) and offers "Try again", which asks the runner for keys again; never "the platform is
// not reachable", which stays for requests without an answer.
import { useEffect, useRef, useState } from 'react';
import { CeremonyCancelled } from '../../../core/account/ceremony';
import { signIn } from '../../../core/account/login';
import { type Stop, stopOf } from '../../../core/agents/hosted';
import { loadAgents } from '../../../core/agents/list';
import {
  checkSessionPairing,
  handOver,
  requestOrchestrator,
  sessionLabel,
  waitForPairing,
} from '../../../core/agents/orchestrator';
import type { Pairing } from '../../../core/agents/lookup';
import {
  confirmPairing,
  pairingGen,
  pairingOutcome,
  type PreparedPairing,
  preparePairing,
} from '../../../core/agents/pairing';
import type { Identity } from '../../../core/crypto/keys';
import { HubError } from '../../../core/net/signedFetch';
import { verifiedPlatform } from '../../../core/org/batch';
import { orgEntry } from '../../../core/store/slices/orgs';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { unlockSignIn } from '../../prf-missing/device';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { Dialog } from '../members/Dialog';
import { useDeviceNames } from '../devices/labels';
import '../../../core/i18n/lazy/hosted';

/** How often the dialog reads the agent list while the session claims. */
export const CLAIM_POLL_MS = 3_000;
const BUTTON = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-60';
const SECONDARY = 'min-h-11 rounded border border-gray-400 px-4';

type Status =
  | { readonly step: 'preparing' }
  | { readonly step: 'ready'; readonly notice: string | null }
  | { readonly step: 'working' }
  | { readonly step: 'error'; readonly code: string; readonly stop: Stop | null }
  | { readonly step: 'handover'; readonly outcome: 'waiting' | 'connected' | 'failed' };

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
/** The error step of a refusal, with the `Stop` of a wait that ended without what it waited for. */
const failed = (caught: unknown): Status => ({ step: 'error', code: errorCode(caught), stop: stopOf(caught) });

export default function OrchestratorDialog({
  entry,
  onClose,
}: {
  readonly entry: SessionEntry;
  readonly onClose: () => void;
}) {
  const { app, credentials, origin } = useAppEnv();
  const { t, error } = useI18n();
  const { session_id: session, org_id: org, device_id: device } = entry.row;
  const name = useDeviceNames([org]);
  const deviceName = device === null ? null : name(device);
  const [status, setStatus] = useState<Status>({ step: 'preparing' });
  const pairing = useRef<Pairing | null>(null);
  const prepared = useRef<PreparedPairing | null>(null);
  const live = useRef(true);
  // counts the requests for keys: "Try again" after a stop asks again
  const [attempt, setAttempt] = useState(0);
  const waiting = status.step === 'handover' && status.outcome === 'waiting';

  // ask the runner for keys and check them (module comment)
  useEffect(() => {
    live.current = true;
    const prepare = async () => {
      const asked = await requestOrchestrator(app.client, session);
      const view = await waitForPairing(app.client, asked, { now: Date.now, sleep, live: () => live.current });
      const state = orgEntry(app.store.getState().orgs, org).log?.state ?? null;
      pairing.current = await checkSessionPairing(view, verifiedPlatform(app.store), view.pairing!, state, app.userId!);
    };
    prepare().then(
      () => live.current && setStatus({ step: 'ready', notice: null }),
      (caught: unknown) => live.current && setStatus(failed(caught)),
    );
    return () => {
      live.current = false;
    };
  }, [app, session, org, attempt]);

  // a new request for keys (a stop comes only from it, before any confirmation was prepared)
  const retry = () => {
    setStatus({ step: 'preparing' });
    setAttempt((count) => count + 1);
  };

  // the session claims with the handover; the agent list says when it did
  useEffect(() => {
    if (!waiting) return;
    const poll = async () => {
      await loadAgents(app.tasks);
      const outcome = pairingOutcome(app.store.getState().agents.entries, pairing.current!.pairingId);
      if (outcome !== 'waiting') setStatus({ step: 'handover', outcome });
    };
    void poll();
    const timer = setInterval(() => void poll(), CLAIM_POLL_MS);
    return () => clearInterval(timer);
  }, [app, waiting]);

  const fail = (caught: unknown) => {
    const code = errorCode(caught);
    if (code === 'pairing_gesture_required') setStatus({ step: 'ready', notice: t('session.orchestrator.again') });
    else if (caught instanceof CeremonyCancelled)
      setStatus({ step: 'ready', notice: t('session.orchestrator.cancelled') });
    else setStatus(failed(caught));
  };

  const unlocked = async (): Promise<Identity> => {
    const result = await signIn({ anon: app.anon, credentials, origin, pairingId: pairing.current!.pairingId });
    await app.begin(result);
    const held = app.store.getState().me.identity;
    if (held !== null) return held;
    const identity = await unlockSignIn(app, result);
    if (identity === null) throw new HubError('prf_missing', 0);
    await app.unlock(identity);
    return identity;
  };

  const confirm = async () => {
    setStatus({ step: 'working' });
    const found = pairing.current!;
    try {
      const identity = await unlocked();
      if (prepared.current === null) {
        const gen = await pairingGen(app.client, found.pairingId);
        const label = sessionLabel(deviceName, t('session.orchestrator.label'));
        prepared.current = await preparePairing(found, label, app.userId!, identity, app.rootKey, gen, 'session');
      }
      prepared.current = await confirmPairing({ ...app.tasks, prefs: app.prefs }, prepared.current);
      await handOver(app.client, prepared.current, found, session, identity, app.rootKey);
    } catch (caught) {
      fail(caught);
      return;
    }
    setStatus({ step: 'handover', outcome: 'waiting' });
  };

  const busy = status.step === 'working';
  return (
    <Dialog title={t('session.orchestrator.title')} testId="orchestrator.dialog" busy={busy} onClose={onClose}>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        <dt className="text-gray-700">{t('session.orchestrator.session')}</dt>
        <dd className="break-words font-medium" data-testid="orchestrator.session">
          {t('session.orchestrator.this')}
        </dd>
        <dt className="text-gray-700">{t('session.orchestrator.device')}</dt>
        <dd className="break-words font-medium" data-testid="orchestrator.device">
          {deviceName ?? t('task.sessions.device.none')}
        </dd>
      </dl>
      <p className="font-semibold" data-testid="orchestrator.access">
        {t('session.orchestrator.access')}
      </p>
      <p data-testid="orchestrator.main">{t('session.orchestrator.main')}</p>
      <p className="text-sm text-gray-700" data-testid="orchestrator.key">
        {t('session.orchestrator.key')}
      </p>
      {status.step === 'preparing' && (
        <p role="status" data-testid="orchestrator.preparing">
          {t('session.orchestrator.preparing')}
        </p>
      )}
      {status.step === 'error' && status.stop === null && (
        <div role="alert" className="flex flex-col gap-1" data-testid="orchestrator.error" data-code={status.code}>
          <p className="font-semibold">{error(status.code).title}</p>
          <p>{error(status.code).body}</p>
          <p>{error(status.code).action}</p>
        </div>
      )}
      {status.step === 'error' && status.stop !== null && (
        <div
          role="status"
          className="flex flex-col gap-1"
          data-testid="orchestrator.error"
          data-code={status.code}
          data-stop={status.stop}
        >
          <p className="font-semibold">{t(`hosted.stop.${status.stop}.title`)}</p>
          <p>{t(`hosted.stop.${status.stop}.body`)}</p>
        </div>
      )}
      {status.step === 'ready' && status.notice !== null && (
        <p role="alert" data-testid="orchestrator.notice">
          {status.notice}
        </p>
      )}
      {status.step === 'handover' && (
        <p role="status" data-testid={`orchestrator.outcome.${status.outcome}`}>
          {t(`session.orchestrator.outcome.${status.outcome}`)}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="button" className={SECONDARY} onClick={onClose} disabled={busy} data-testid="orchestrator.close">
          {status.step === 'handover' ? t('session.orchestrator.done') : t('session.orchestrator.cancel')}
        </button>
        {(status.step === 'ready' || status.step === 'working' || status.step === 'preparing') && (
          <button
            type="button"
            className={BUTTON}
            onClick={() => void confirm()}
            disabled={status.step !== 'ready'}
            data-testid="orchestrator.confirm"
          >
            {busy ? t('session.orchestrator.working') : t('session.orchestrator.confirm')}
          </button>
        )}
        {status.step === 'error' && status.stop !== null && (
          <button type="button" className={BUTTON} onClick={retry} data-testid="orchestrator.retry">
            {t('hosted.retry')}
          </button>
        )}
      </div>
    </Dialog>
  );
}
