// The keys the person can approve production with, shown where they approve (ADR-849 section 5): the passkeys they sign
// in with, and the dedicated keys they created in addition. It is no key administration: no removal, no renaming, no
// list to manage.
//
// - With a usable key there is nothing to set up: one line says which key approves, and a quiet button offers a
//   dedicated key (up to `MAX_KEYS`), which no page asks for. It is one more key for an operator to allowlist and
//   changes nothing about the others.
// - Without a usable key one sentence says why, and creating a dedicated key is offered as a possibility.
// - Creating one asks first for a confirmation with one of the person's sign-in passkeys (a session alone adds no key),
//   then for the new key's own gesture with personal user verification. A smaller second button offers a security key
//   or another device for people who want that; nothing requires it.
// - The hub excludes the person's existing dedicated keys from every new one. Only when an authenticator refuses the
//   new key for that reason does the page say to choose another passkey provider or security key.
// - The kind, the public fingerprint and the allowed-signers line of every key are for an operator, under "Details for
//   an operator", closed by default. An operator adds each line to the target's own allowlist by hand, and removes the
//   line of a removed passkey by hand as well. The list shows the first ten keys (06-web.md section 12.3c, C3), the
//   sign-in passkeys first; with more, "Show all {n}" leads to the full list page the caller names (`allTo`, C4).
//
// Nothing here signs or approves anything.
import { useCallback, useEffect, useState } from 'react';
import { CeremonyCancelled } from '../../core/account/ceremony';
import { passkeysOf } from '../../core/account/passkeys';
import {
  type ApprovalKey,
  type ApprovalKeys as Keys,
  enrollApprovalKey,
  type KeyPlace,
  loadApprovalKeys,
  MAX_KEYS,
} from '../../core/release/approvalKeys';
import { Disclosure } from '../calm/Disclosure';
import { Overview, OverviewList } from '../calm/Overview';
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
  | { readonly kind: 'ready'; readonly found: Keys };

export const QUIET =
  'inline-flex min-h-11 items-center self-start text-sm font-medium text-blue-800 underline disabled:opacity-60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** One key of the operator details and of the full list with its number in the person's list. */
export interface NumberedKey {
  readonly key: ApprovalKey;
  readonly n: number;
}

export const numberedKeys = (keys: readonly ApprovalKey[]): readonly NumberedKey[] =>
  keys.map((key, index) => ({ key, n: index + 1 }));

/** One row of the operator details and of the full list: the key's number and kind, its fingerprint and its
 *  allowed-signers line. */
export function KeyRow({ item }: RowProps<NumberedKey>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="font-semibold">{t(`release.keys.item.${item.key.kind}`, { n: item.n })}</span>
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

export const numberedKey = (item: NumberedKey): string => item.key.credentialId;
export const keyAttributes = (item: NumberedKey) => ({
  'data-credential': item.key.credentialId,
  'data-fingerprint': item.key.fingerprint,
  'data-kind': item.key.kind,
});

/** The technical data of the keys, for an operator; closed by default. The hub names at most `MAX_KEYS` keys of each
 *  kind: the first ten stand here, every one on the page `allTo`. */
function OperatorDetails({ keys, allTo }: { readonly keys: readonly ApprovalKey[]; readonly allTo: string }) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('release.keys.details')} testId="release.keys.details">
      <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-700">
        <p>{t('release.keys.allowlist')}</p>
        <Overview total={keys.length} allTo={allTo} testId="release.keys.overview">
          <OverviewList
            items={numberedKeys(keys)}
            getKey={numberedKey}
            Row={KeyRow}
            label={t('release.keys.details')}
            rowAttributes={keyAttributes}
            testId="release.keys.list"
          />
        </Overview>
      </div>
    </Disclosure>
  );
}

/** `allTo` is the page of every key ("Show all {n}"), `onKeys` gets the keys after every read (for the action that signs with them; a stable callback, since a new one
 *  reads again), `onAdded` is called after a key was registered in addition to a usable one. */
export function ApprovalKeys({
  allTo,
  onKeys,
  onAdded,
}: {
  readonly allTo: string;
  readonly onKeys?: (keys: readonly ApprovalKey[]) => void;
  readonly onAdded?: () => void;
}) {
  const { app, credentials, origin } = useAppEnv();
  const { t, error } = useI18n();
  const profile = useStore((state) => state.me.profile, app.store);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  // the person asked for a dedicated key although a key of theirs can approve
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
        setLoad({ kind: 'ready', found });
        onKeys?.(found.keys);
      },
      (caught: unknown) => live && setLoad({ kind: 'failed', code: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [request, attempt, onKeys]);
  const read = () => {
    setLoad({ kind: 'loading' });
    setAttempt((value) => value + 1);
  };

  const create = async (place: KeyPlace) => {
    setBusy(true);
    setNotice(null);
    try {
      const signIn = passkeysOf(profile).map((row) => row.credentialId);
      await enrollApprovalKey(request, credentials, new URL(origin).hostname, place, signIn);
      // after the first key the page's own line says that it approves: no notice says it twice
      if (further) {
        setNotice(t('release.keys.further.done'));
        onAdded?.();
      }
      setFurther(false);
    } catch (caught) {
      if (caught instanceof CeremonyCancelled) setNotice(t('release.keys.cancelled'));
      // only here: the authenticator refused because it already holds a dedicated key of the person
      else if (caught instanceof Error && caught.name === 'InvalidStateError') setNotice(t('release.keys.exists'));
      else setNotice(error(errorCode(caught)).title);
    }
    read();
    setBusy(false);
  };

  const found = load.kind === 'ready' ? load.found : null;
  const keys = found?.keys ?? [];
  const step = found === null ? null : keys.length === 0 ? 'only' : further ? 'further' : 'done';
  return (
    <div
      className="flex min-w-0 flex-col gap-3"
      data-testid="release.keys"
      data-status={load.kind}
      data-count={found === null ? '' : keys.length}
      data-step={step ?? ''}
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
      {found !== null && step !== 'done' && (
        <>
          <p className="text-sm text-gray-700" data-testid="release.keys.step">
            {t(
              step === 'further'
                ? 'release.keys.further.explain'
                : found.signInUnusable > 0
                  ? 'release.keys.none.unusable'
                  : 'release.keys.none',
            )}
          </p>
          <button
            type="button"
            className={`${PRIMARY} self-start`}
            onClick={() => void create('this-device')}
            disabled={busy}
            data-testid="release.keys.create"
          >
            {t('release.keys.create')}
          </button>
          <button
            type="button"
            className={QUIET}
            onClick={() => void create('other-device')}
            disabled={busy}
            data-testid="release.keys.create.other"
          >
            {t('release.keys.other')}
          </button>
        </>
      )}
      {step === 'done' && (
        <p className="text-sm text-gray-700" data-testid="release.keys.ready">
          {t(`release.keys.ready.${keys.length === 1 ? keys[0]!.kind : 'several'}`, { n: keys.length })}
        </p>
      )}
      {step === 'done' && keys.filter((key) => key.kind === 'dedicated').length < MAX_KEYS && (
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
          {t('release.keys.create')}
        </button>
      )}
      {notice !== null && (
        <p role="status" className="text-sm text-gray-700" data-testid="release.keys.notice">
          {notice}
        </p>
      )}
      {keys.length > 0 && <OperatorDetails keys={keys} allTo={allTo} />}
    </div>
  );
}
