// The model access of the family `google` on the page "Model access" (ADR-1027; ADR-538 sections 1 to 4, rule E-62),
// shown only while the hub has the feature `multi_agent` on. Two separate parts: the API key and the subscription login
// of the family. Such a record is sealed only to the central executors (`core/credentials/central.ts`): the browser
// cannot read it back, so each part shows what the hub holds - stored or not, its version, whether a central executor
// can use it now - and offers save or replace, remove and a check. The check runs on the central executor the hub
// names, never on a runner device: no device picker. No subscription login is offered here: while the hub holds the
// subscription combination back (`held` of its rows in `GET /v1/workgroups/{wg}` of the active organization's default
// workgroup, `owner_decision_open`: the login token would reach the VM, ADR-1027), its part says why; a record stored
// before can still be removed.
//
// The family `openai` is no part of this page any more: the owner decision of 2026-12-14 handles the second agent
// program's credentials exactly like the first program's, so its API key and subscription login are records under the
// user's `CK` in the list and flow of the credentials section (`ApiKey.tsx`, `ProgramSubscription.tsx`). A record of
// that family the hub still holds for the central executor from before (`LegacyPart`) is only shown and removable.
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import {
  type ModelCredential,
  type ModelKind,
  listModelCredentials,
  putModelCredential,
  removeModelCredential,
  startModelCheck,
} from '../../../../core/credentials/central';
import { checkProgress } from '../../../../core/credentials/login';
import { type PreparedRequest, requestErrorCode } from '../../../../core/requests/client';
import { orgEntry } from '../../../../core/store/slices/orgs';
import { heldFor } from '../../../../core/tasks/combination';
import { Info, InfoRow } from '../../../calm/Info';
import { useAgentSetup } from '../../../composer/AgentChoice';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { BUTTON, PRIMARY } from './DevicePicker';
import { useRequestView } from './useRequestView';
import '../../../../core/i18n/lazy/credentials';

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
          className="min-h-11 rounded border border-gray-400 px-4 font-mono"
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

/** A subscription login of `openai` or `google`: no login is offered here; while the hub holds the combination back
 *  (`held`, e.g. `owner_decision_open`: the login token would reach the VM) a note says why. A record stored before can
 *  still be removed. */
function SubscriptionPart({
  family,
  kind,
  stored,
  held,
  onChanged,
}: {
  readonly family: Family;
  readonly kind: 'openai_subscription' | 'google_subscription';
  readonly stored: ModelCredential | undefined;
  /** Why the hub holds the subscription combination of the family back, null when it does not (or is not known). */
  readonly held: string | null;
  readonly onChanged: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const testId = `model.${kind}`;
  const { status, run } = useRun(onChanged);
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <h4 className="font-semibold">{t(`credentials.model.${family}.subscription`)}</h4>
      {held !== null && (
        <p className="text-sm" data-testid={`${testId}.held`} data-held={held}>
          {t(
            held === 'owner_decision_open'
              ? 'credentials.model.subscription-awaiting'
              : 'credentials.model.subscription-held',
          )}
        </p>
      )}
      <Stored stored={stored} testId={testId} />
      {stored !== undefined && (
        <button
          type="button"
          className={`${BUTTON} self-start`}
          disabled={status === 'busy'}
          onClick={() => void run(() => removeModelCredential(app.tasks, kind), 'removed')}
          data-testid={`${testId}.remove`}
        >
          {t('credentials.model.remove')}
        </button>
      )}
      <Outcome status={status} testId={testId} />
    </section>
  );
}

/** A record of the family `openai` the hub holds for the central executor from before the owner decision of
 *  2026-12-14 (module comment): shown with its version and removable, nothing else. */
function LegacyPart({
  kind,
  stored,
  onChanged,
}: {
  readonly kind: 'openai_api_key' | 'openai_subscription';
  readonly stored: ModelCredential;
  readonly onChanged: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const testId = `model.${kind}`;
  const { status, run } = useRun(onChanged);
  const title =
    kind === 'openai_api_key' ? 'credentials.model.openai.api-key' : 'credentials.model.openai.subscription';
  return (
    <section className="flex flex-col gap-2" data-testid={testId}>
      <h4 className="font-semibold">{t(title)}</h4>
      <p className="text-sm" data-testid={`${testId}.legacy`}>
        {t('credentials.model.legacy', { version: String(stored.version) })}
      </p>
      <button
        type="button"
        className={`${BUTTON} self-start`}
        disabled={status === 'busy'}
        onClick={() => void run(() => removeModelCredential(app.tasks, kind), 'removed')}
        data-testid={`${testId}.remove`}
      >
        {t('credentials.model.remove')}
      </button>
      <Outcome status={status} testId={testId} />
    </section>
  );
}

/** The two parts of the family `google` and the records of `openai` from before (module comment). */
export function ModelAccess() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [stored, setStored] = useState<readonly ModelCredential[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // why the hub holds back the subscription combinations: `held` of the rows of `GET /v1/workgroups/{wg}` for the
  // active organization's default workgroup (the client keeps no list of its own)
  const wg = useStore((state) => {
    const org = state.session.activeOrg;
    return org === null ? null : (orgEntry(state.orgs, org).log?.state.defaultWg ?? null);
  }, app.store);
  const agents = useAgentSetup(wg ?? '', wg !== null);
  const held = (family: Family) => (agents.status === 'ready' ? heldFor(agents.setup, family, 'subscription') : null);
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
  const legacyKey = find('openai_api_key');
  const legacySubscription = find('openai_subscription');
  return (
    <div className="flex flex-col gap-6" data-testid="model">
      <InfoRow
        info={
          <Info topic={t('credentials.model.title')} testId="model.info">
            {t('credentials.model.intro')}
          </Info>
        }
      >
        <h3 className="font-semibold">{t('credentials.model.title')}</h3>
      </InfoRow>
      <KeyPart family="google" kind="google_api_key" stored={find('google_api_key')} onChanged={load} />
      <SubscriptionPart
        family="google"
        kind="google_subscription"
        stored={find('google_subscription')}
        held={held('google')}
        onChanged={load}
      />
      {legacyKey !== undefined && <LegacyPart kind="openai_api_key" stored={legacyKey} onChanged={load} />}
      {legacySubscription !== undefined && (
        <LegacyPart kind="openai_subscription" stored={legacySubscription} onChanged={load} />
      )}
    </div>
  );
}
