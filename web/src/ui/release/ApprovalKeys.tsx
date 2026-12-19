// The inline enrollment of the release approval keys (ADR-849 section 5, the one-step production release): what the
// person needs before they can approve a production release, reachable from the release flow whether or not a release
// pull request is open.
//
// - The progress towards the two keys a release needs (0/2, 1/2, 2/2: distinct keys, `releaseKeyCount`).
// - Every active key with its public SHA-256 fingerprint and its allowed-signers line, for the operators who allowlist it
//   by hand on the target after comparing the fingerprint with the person outside the platform; the platform never
//   writes an allowlist.
// - While fewer than two keys exist: "Add approval key on this device" and "Add approval key on a security key or
//   another device". Each first asks for a confirmation with one of the person's sign-in passkeys, then the new key's
//   own gesture with user verification. The same person may hold both keys; each must be a key of its own.
//
// No key management: no removal and no renaming here. Nothing on this page signs or approves anything.
import { useCallback, useEffect, useState } from 'react';
import { CeremonyCancelled } from '../../core/account/ceremony';
import { passkeysOf } from '../../core/account/passkeys';
import {
  type ApprovalKey,
  enrollApprovalKey,
  type KeyPlace,
  loadApprovalKeys,
  releaseKeyCount,
  REQUIRED_KEYS,
} from '../../core/release/approvalKeys';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { errorCode } from '../shell/errors';
import { BUTTON } from '../screens/members/ActionDialog';
import '../../core/i18n/lazy/release';

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'ready'; readonly keys: readonly ApprovalKey[] };

/** One key: its fingerprint first (what the person compares), then the line the operators install. */
function KeyItem({ item, index }: { readonly item: ApprovalKey; readonly index: number }) {
  const { t } = useI18n();
  return (
    <li
      className="flex min-w-0 flex-col gap-1 rounded-lg border border-gray-200 p-3"
      data-testid="release.keys.item"
      data-credential={item.credentialId}
      data-fingerprint={item.fingerprint}
    >
      <span className="text-sm font-semibold text-gray-900">{t('release.keys.item', { n: index + 1 })}</span>
      <span className="text-xs text-gray-600">{t('release.keys.fingerprint')}</span>
      <code className="font-mono text-sm [overflow-wrap:anywhere]" data-testid="release.keys.fingerprint">
        {item.fingerprint}
      </code>
      <span className="text-xs text-gray-600">{t('release.keys.line')}</span>
      <code className="select-all font-mono text-xs text-gray-800 [overflow-wrap:anywhere]" data-testid="release.keys.line">
        {item.line}
      </code>
    </li>
  );
}

export function ApprovalKeys() {
  const { app, credentials, origin } = useAppEnv();
  const { t, error } = useI18n();
  const profile = useStore((state) => state.me.profile, app.store);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const request = useCallback(
    (method: string, target: string, options?: { body: unknown }) => app.client.request(method, target, options),
    [app],
  );
  // every read of the list is one attempt; an answer of an attempt left already is dropped
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    loadApprovalKeys(request).then(
      (found) => live && setLoad({ kind: 'ready', keys: found.keys }),
      (caught: unknown) => live && setLoad({ kind: 'failed', code: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [request, attempt]);
  const read = () => {
    setLoad({ kind: 'loading' });
    setAttempt((value) => value + 1);
  };

  const add = async (place: KeyPlace) => {
    setBusy(true);
    setNotice(null);
    try {
      const signIn = passkeysOf(profile).map((row) => row.credentialId);
      await enrollApprovalKey(request, credentials, new URL(origin).hostname, place, signIn);
      setNotice(t('release.keys.added'));
    } catch (caught) {
      if (caught instanceof CeremonyCancelled) setNotice(t('release.keys.cancelled'));
      // the authenticator already holds an approval key of this person (`excludeCredentials`)
      else if (caught instanceof Error && caught.name === 'InvalidStateError') setNotice(t('release.keys.exists'));
      else setNotice(error(errorCode(caught)).title);
    }
    read();
    setBusy(false);
  };

  const count = load.kind === 'ready' ? releaseKeyCount(load.keys) : null;
  return (
    <div
      className="flex min-w-0 flex-col gap-4"
      data-testid="release.keys"
      data-status={load.kind}
      data-count={count ?? ''}
    >
      <p className="text-sm text-gray-700">{t('release.keys.explain')}</p>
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
      {load.kind === 'ready' && (
        <>
          <p className="text-sm font-semibold text-gray-900" data-testid="release.keys.progress">
            {t('release.keys.progress', { count: count!, required: REQUIRED_KEYS })}
          </p>
          {load.keys.length > 0 && (
            <ol className="flex min-w-0 flex-col gap-2" aria-label={t('release.keys.list')}>
              {load.keys.map((item, index) => (
                <KeyItem key={item.credentialId} item={item} index={index} />
              ))}
            </ol>
          )}
          {load.keys.length > 0 && <p className="text-sm text-gray-700">{t('release.keys.allowlist')}</p>}
          {count! < REQUIRED_KEYS && (
            <div className="flex flex-wrap gap-4">
              <button
                type="button"
                className={BUTTON}
                onClick={() => void add('this-device')}
                disabled={busy}
                data-testid="release.keys.add.this-device"
              >
                {t('release.keys.add.this-device')}
              </button>
              <button
                type="button"
                className={BUTTON}
                onClick={() => void add('other-device')}
                disabled={busy}
                data-testid="release.keys.add.other-device"
              >
                {t('release.keys.add.other-device')}
              </button>
            </div>
          )}
        </>
      )}
      {notice !== null && (
        <p role="status" className="text-sm text-gray-700" data-testid="release.keys.notice">
          {notice}
        </p>
      )}
    </div>
  );
}
