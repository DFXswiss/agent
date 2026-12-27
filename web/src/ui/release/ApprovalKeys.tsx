// The keys the person can approve production with, shown where they approve (ADR-849 section 5): the passkeys they sign
// in with, and the dedicated keys they created in addition. It is no key administration: no removal, no renaming, no
// list to manage.
//
// - With a usable key there is nothing to set up: one line says which key approves, and a quiet button offers a
//   dedicated key, which no page asks for; the hub refuses one beyond `MAX_KEYS`, and the page then says so. It is one
//   more key for an operator to allowlist and changes nothing about the others. What such a key is stands behind the
//   (i) beside the button that creates it (C15).
// - Without a usable key one sentence says why, and creating a dedicated key is offered as a possibility.
// - Creating one asks first for a confirmation with one of the person's sign-in passkeys (a session alone adds no key),
//   then for the new key's own gesture with personal user verification. A smaller second button offers a security key
//   or another device for people who want that; nothing requires it.
// - The hub excludes the person's existing dedicated keys from every new one. Only when an authenticator refuses the
//   new key for that reason does the page say to choose another passkey provider or security key.
// - The kind, the public fingerprint and the allowed-signers line of every key are for an operator, under "Details for
//   an operator", closed by default. What the operator does with a line - adds it to the target's own allowlist by
//   hand, and removes that of a removed passkey by hand as well - stands behind the (i) beside it (C15). The page reads
//   and shows the first ten keys (06-web.md section 12.3c, C3), the sign-in passkeys first and before them the key the
//   person chose in the full list; with more, "Show all" leads to the full list page the caller names (`allTo`, C4).
//   A page that lists the keys itself (`listed`) gets a link to that page instead, so no key stands there twice.
// - A key is named by its fingerprint, the same on every page; a number would change with the order, which follows the
//   last use of a passkey.
//
// Nothing here signs or approves anything.
import { useCallback, useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { CeremonyCancelled } from '../../core/account/ceremony';
import { passkeysOf } from '../../core/account/passkeys';
import type { I18n } from '../../core/i18n';
import {
  type ApprovalKey,
  type ApprovalKeys as Keys,
  enrollApprovalKey,
  type KeyPlace,
  loadApprovalKeys,
  MAX_KEYS,
} from '../../core/release/approvalKeys';
import { Disclosure } from '../calm/Disclosure';
import type { SortDef } from '../calm/FullListPage';
import { Info } from '../calm/Info';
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

/** The catalog key of the one sentence why a person without a usable key cannot approve, on every page that says it. */
export const noKeyReason = (signInUnusable: number): string =>
  signInUnusable > 0 ? 'release.keys.none.unusable' : 'release.keys.none';

/** One row of the operator details and of the full list: the key's kind, its fingerprint and its allowed-signers line.
 *  `fingerprintId` is the element ID of the fingerprint, for a button that is described by it. */
export function KeyRow({ item, fingerprintId }: RowProps<ApprovalKey> & { readonly fingerprintId?: string }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="font-semibold">{t(`release.keys.item.${item.kind}`)}</span>
      <code
        id={fingerprintId}
        className="font-mono text-xs [overflow-wrap:anywhere]"
        data-testid="release.keys.fingerprint"
      >
        {item.fingerprint}
      </code>
      <code
        className="select-all font-mono text-xs text-gray-600 [overflow-wrap:anywhere]"
        data-testid="release.keys.line"
      >
        {item.line}
      </code>
    </div>
  );
}

export const keyId = (key: ApprovalKey): string => key.credentialId;
export const keyAttributes = (key: ApprovalKey) => ({
  'data-credential': key.credentialId,
  'data-fingerprint': key.fingerprint,
  'data-kind': key.kind,
});

/** The orders of a page of every key (C4): the hub's own, the default, and by the fingerprint, which names a key. */
export const keySorts = <T,>(
  t: I18n['t'],
  locale: string,
  fingerprintOf: (item: T) => string,
): readonly SortDef<T>[] => [
  { id: 'hub', label: t('release.keys.all.sort.hub'), compare: () => 0 },
  {
    id: 'fingerprint',
    label: t('release.keys.all.sort.fingerprint'),
    compare: (a, b) => fingerprintOf(a).localeCompare(fingerprintOf(b), locale),
  },
];

/** What an operator does with the lines, behind the (i) (C15). */
function LinesInfo() {
  const { t } = useI18n();
  return (
    <Info topic={t('release.keys.details')} testId="release.keys.details.info">
      {t('release.keys.allowlist')}
    </Info>
  );
}

/** The technical data of the keys, for an operator; closed by default: the first ten keys stand here, every one on the
 *  page `allTo`, which learns from the link where the person came from. */
function OperatorDetails({ found, allTo }: { readonly found: Keys; readonly allTo: string }) {
  const { t } = useI18n();
  const { pathname, search } = useLocation();
  return (
    <Disclosure summary={t('release.keys.details')} testId="release.keys.details" aside={<LinesInfo />}>
      <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-700">
        <Overview
          more={found.more}
          allTo={allTo}
          allState={{ from: `${pathname}${search}` }}
          testId="release.keys.overview"
        >
          <OverviewList
            items={found.keys}
            getKey={keyId}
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

/** `allTo` is the page of every key ("Show all"), `onKeys` gets the keys after every read (for the action that signs
 *  with them; a stable callback, since a new one reads again), `onAdded` is called after a key was registered in
 *  addition to a usable one. `listed`: the page lists the keys itself, so only the way to their lines stands here. */
export function ApprovalKeys({
  allTo,
  listed = false,
  onKeys,
  onAdded,
}: {
  readonly allTo: string;
  readonly listed?: boolean;
  readonly onKeys?: (found: Keys) => void;
  readonly onAdded?: () => void;
}) {
  const { app, credentials, origin } = useAppEnv();
  const { t, error } = useI18n();
  const profile = useStore((state) => state.me.profile, app.store);
  const chosen = useStore((state) => state.approvalKey.chosen, app.store);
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
    loadApprovalKeys(request, chosen).then(
      (found) => {
        if (!live) return;
        setLoad({ kind: 'ready', found });
        onKeys?.(found);
      },
      (caught: unknown) => live && setLoad({ kind: 'failed', code: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [request, attempt, onKeys, chosen]);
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
      else if (errorCode(caught) === 'quota_exceeded') setNotice(t('release.keys.full', { n: MAX_KEYS }));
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
      data-count={found?.keys.length ?? ''}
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
          {step === 'only' && (
            <p className="text-sm text-gray-700" data-testid="release.keys.step">
              {t(noKeyReason(found.signInUnusable))}
            </p>
          )}
          {/* one line that never wraps, as in `PageHead`: wrapped below it, the touch area of the (i) covers the button */}
          <div className="flex min-w-0 items-center gap-x-1">
            <button
              type="button"
              className={PRIMARY}
              onClick={() => void create('this-device')}
              disabled={busy}
              data-testid="release.keys.create"
            >
              {t('release.keys.create')}
            </button>
            <Info topic={t('release.keys.create')} testId="release.keys.create.info">
              {t('release.keys.further.explain')}
            </Info>
          </div>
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
          {t(`release.keys.ready.${keys.length === 1 ? keys[0]!.kind : 'several'}`)}
        </p>
      )}
      {step === 'done' && (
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
      {found !== null && keys.length > 0 && !listed && <OperatorDetails found={found} allTo={allTo} />}
      {keys.length > 0 && listed && (
        <div className="flex min-w-0 items-center gap-x-1">
          <Link className={QUIET} to={allTo} data-testid="release.keys.lines">
            {t('release.keys.lines')}
          </Link>
          <LinesInfo />
        </div>
      )}
    </div>
  );
}
