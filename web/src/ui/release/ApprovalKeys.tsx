// The first use of a production approval: the person's approval keys, set up in simple steps where they approve
// (ADR-849 section 5). `needed` is how many the page asks for: one on the release (ADR-1821 section 2), two on a deploy
// request of ADR-849. It is no key administration: no removal, no renaming, no list to manage.
//
// - One key needed: one step, "Create approval key". Two needed: step 1 and step 2 with one button each, "Create first
//   approval key" and "Create second approval key". Each asks first
//   for a confirmation with one of the person's sign-in passkeys (a session alone adds no key), then for the new key's
//   own gesture with personal user verification. A smaller second button offers a security key or another device for
//   people who want that; nothing requires it. The same person and the same device may hold both keys, as long as they
//   are two distinct keys.
// - Once the needed keys are registered, a quiet button offers a further key (up to `MAX_KEYS`): the replacement of a
//   lost one. It is one more key for an operator to allowlist and changes nothing about the others.
// - The hub excludes the person's existing approval keys from every new one. Only when an authenticator refuses the
//   second key for that reason does the page say to choose another passkey provider or security key.
// - The public fingerprints and allowed-signers lines are for an operator, under "Details for an operator", closed by
//   default. Creating a key does not allowlist it: an operator adds each line to the target's own allowlist by hand.
//
// Nothing here signs or approves anything.
import { useCallback, useEffect, useState } from 'react';
import { CeremonyCancelled } from '../../core/account/ceremony';
import { passkeysOf } from '../../core/account/passkeys';
import {
  type ApprovalKey,
  enrollApprovalKey,
  type KeyPlace,
  loadApprovalKeys,
  releaseKeyCount,
  MAX_KEYS,
} from '../../core/release/approvalKeys';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoRow } from '../calm/Info';
import { OverviewList } from '../calm/Overview';
import type { RowProps } from '../lists/WindowedList';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { errorCode } from '../shell/errors';
import { BUTTON, PRIMARY } from '../screens/members/ActionDialog';
import '../../core/i18n/lazy/release';

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'ready'; readonly keys: readonly ApprovalKey[] };

export const QUIET =
  'inline-flex min-h-11 items-center self-start text-sm font-medium text-blue-800 underline disabled:opacity-60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** One key of the operator details with its number in the person's list. */
interface NumberedKey {
  readonly key: ApprovalKey;
  readonly n: number;
}

/** One row of the operator details: the key's number, its fingerprint and its allowed-signers line. */
function KeyRow({ item }: RowProps<NumberedKey>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="font-semibold">{t('release.keys.item', { n: item.n })}</span>
      <code className="font-mono text-xs [overflow-wrap:anywhere]" data-testid="release.keys.fingerprint">
        {item.key.fingerprint}
      </code>
      <code
        className="select-all font-mono text-xs text-gray-600 [overflow-wrap:anywhere]"
        data-testid="release.keys.line"
      >
        {item.key.line}
      </code>
    </div>
  );
}

const numberedKey = (item: NumberedKey): string => item.key.credentialId;
const keyAttributes = (item: NumberedKey) => ({
  'data-credential': item.key.credentialId,
  'data-fingerprint': item.key.fingerprint,
});

/** The technical data of the keys, for an operator; closed by default. Every active approval key of the person (at
 *  most `MAX_KEYS`, the hub's `PER_USER`) is one row of the shared list. */
function OperatorDetails({ keys }: { readonly keys: readonly ApprovalKey[] }) {
  const { t } = useI18n();
  const items = keys.map((key, index): NumberedKey => ({ key, n: index + 1 }));
  return (
    <Disclosure summary={t('release.keys.details')} testId="release.keys.details">
      <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-700">
        <p>{t('release.keys.allowlist')}</p>
        <OverviewList
          items={items}
          getKey={numberedKey}
          Row={KeyRow}
          label={t('release.keys.details')}
          limit={MAX_KEYS}
          rowAttributes={keyAttributes}
          testId="release.keys.list"
        />
      </div>
    </Disclosure>
  );
}

/** `needed`: the distinct keys the page asks for. `onCount` gets the count of distinct keys after every read (for the
 *  action that waits for them), `onAdded` is called after a further key was registered. */
export function ApprovalKeys({
  needed,
  onCount,
  onAdded,
}: {
  readonly needed: 1 | 2;
  readonly onCount?: (count: number) => void;
  readonly onAdded?: () => void;
}) {
  const { app, credentials, origin } = useAppEnv();
  const { t, error } = useI18n();
  const profile = useStore((state) => state.me.profile, app.store);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  // the person asked for a further key although the needed ones are registered
  const [further, setFurther] = useState(false);
  const request = useCallback(
    (method: string, target: string, options?: { body: unknown }) => app.client.request(method, target, options),
    [app],
  );
  // every read of the keys is one attempt; an answer of an attempt left already is dropped
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    loadApprovalKeys(request).then(
      (found) => {
        if (!live) return;
        setLoad({ kind: 'ready', keys: found.keys });
        onCount?.(releaseKeyCount(found.keys, needed));
      },
      (caught: unknown) => live && setLoad({ kind: 'failed', code: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [request, attempt, needed, onCount]);
  const read = () => {
    setLoad({ kind: 'loading' });
    setAttempt((value) => value + 1);
  };

  const create = async (place: KeyPlace, count: number) => {
    setBusy(true);
    setNotice(null);
    try {
      const signIn = passkeysOf(profile).map((row) => row.credentialId);
      await enrollApprovalKey(request, credentials, new URL(origin).hostname, place, signIn);
      // after the last key the page's own line says that it is registered: no notice says it twice
      setNotice(further ? t('release.keys.further.done') : count + 1 < needed ? t('release.keys.first.done') : null);
      setFurther(false);
      if (further) onAdded?.();
    } catch (caught) {
      if (caught instanceof CeremonyCancelled) setNotice(t('release.keys.cancelled'));
      // only here: the authenticator refused because it already holds the person's other approval key
      else if (caught instanceof Error && caught.name === 'InvalidStateError') setNotice(t('release.keys.exists'));
      else setNotice(error(errorCode(caught)).title);
    }
    read();
    setBusy(false);
  };

  const count = load.kind === 'ready' ? releaseKeyCount(load.keys, needed) : null;
  const done = count !== null && count >= needed;
  const step =
    count === null || (done && !further)
      ? null
      : done
        ? 'further'
        : needed === 1
          ? 'only'
          : count === 0
            ? 'first'
            : 'second';
  return (
    <div
      className="flex min-w-0 flex-col gap-3"
      data-testid="release.keys"
      data-status={load.kind}
      data-count={count ?? ''}
      data-step={load.kind !== 'ready' ? '' : (step ?? 'done')}
    >
      {load.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-700" data-testid="release.keys.loading">
          {t('release.keys.loading')}
        </p>
      )}
      {load.kind === 'failed' && (
        <div role="alert" className="flex flex-col gap-2" data-testid="release.keys.failed" data-code={load.code}>
          <p className="text-sm text-red-800">{error(load.code).title}</p>
          <button type="button" className={`${BUTTON} self-start`} onClick={read}>
            {t('release.keys.retry')}
          </button>
        </div>
      )}
      {load.kind === 'ready' && step !== null && (
        <>
          {(step === 'first' || step === 'second') && (
            <p className="text-sm text-gray-700" data-testid="release.keys.step">
              {t(`release.keys.${step}.step`)}
            </p>
          )}
          <InfoRow
            info={
              <Info topic={t(`release.keys.${step}.create`)} testId="release.keys.info">
                {t(`release.keys.${step}.explain`)}
              </Info>
            }
          >
            <button
              type="button"
              className={PRIMARY}
              onClick={() => void create('this-device', count!)}
              disabled={busy}
              data-testid="release.keys.create"
            >
              {t(`release.keys.${step}.create`)}
            </button>
          </InfoRow>
          <button
            type="button"
            className={QUIET}
            onClick={() => void create('other-device', count!)}
            disabled={busy}
            data-testid="release.keys.create.other"
          >
            {t('release.keys.other')}
          </button>
        </>
      )}
      {load.kind === 'ready' && step === null && (
        <p className="text-sm text-gray-700" data-testid="release.keys.ready">
          {t(needed === 1 ? 'release.keys.ready.one' : 'release.keys.ready')}
        </p>
      )}
      {load.kind === 'ready' && step === null && load.keys.length < MAX_KEYS && (
        <button
          type="button"
          className={QUIET}
          onClick={() => {
            setNotice(null);
            setFurther(true);
          }}
          disabled={busy}
          data-testid="release.keys.further"
        >
          {t('release.keys.further.open')}
        </button>
      )}
      {notice !== null && (
        <p role="status" className="text-sm text-gray-700" data-testid="release.keys.notice">
          {notice}
        </p>
      )}
      {load.kind === 'ready' && load.keys.length > 0 && <OperatorDetails keys={load.keys} />}
    </div>
  );
}
