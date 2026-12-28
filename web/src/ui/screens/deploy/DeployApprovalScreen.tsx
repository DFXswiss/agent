// The approval page of one production deploy request, `/deploy/:target/:request` (ADR-849 section 7,
// `core/deploy/approval.ts`), laid out for a phone first: one column from 360 px, every value wraps.
//
// - A malformed address is said in the frame of the error pages; a person who does not read the target's workgroup
//   gets `forbidden` (the hub answers `not_found`), and every failed read is the calm read state with its reason in
//   words and "Reload".
// - The production warning; the request as the target's device signed it, every line unabridged: repository,
//   environment, branch, target, the full commit and base with the GitHub compare `base...commit`, rollback, the
//   artifact (an image with its digest and the warning that the signature confirms it and the commit it was built
//   from; no signed text the page reads names a revision label, so none is shown); then issue time, expiry and nonce.
// - The device's newest signed status: its time, the deployed commit and what its last run said about this request
//   (the keys it counted against its own list, or its reason).
// - "Signatures on the platform": the distinct keys whose signatures verify over exactly this text, of the two the
//   device needs.
// - Signing is offered only when nothing refuses it; otherwise each reason is named. Each key of the person that can
//   approve (their sign-in passkeys first, then their dedicated keys) and has not signed gets its own button; one that
//   signed is shown as such and never offered again. The page reads the first ten keys, before them the one the person
//   chose in a full list; the sub-page `.../keys` reads every key and signs with any of them, which chooses it once the
//   mailbox holds the signature, and says how many keys it has read so far while further pages follow. A key is named by
//   its fingerprint. It stands on the page once: "Approval keys" leads to the sub-page for the operator's lines instead
//   of listing the keys again. One key is enough to sign here: the second signature comes from another person or from
//   another key, and the page asks nobody to create one. A person without a usable key reads why, on the sub-page as
//   well; a dedicated key can be created right here. A signature whose send did not finish is kept and sent again with
//   the same bytes, never signed anew.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { CeremonyCancelled } from '../../../core/account/ceremony';
import {
  type ApprovalView,
  assemble,
  type Kept,
  loadApproval,
  offered,
  type Place,
  readOn,
  REQUIRED,
  type Refusal,
  sign,
  store,
  unsignedKeys,
  validAddress,
} from '../../../core/deploy/approval';
import type { Mailbox } from '../../../core/deploy/mailbox';
import { commitUrl, compareUrl, imageOf } from '../../../core/deploy/request';
import { formatNumber } from '../../../core/i18n';
import { HubError } from '../../../core/net/signedFetch';
import {
  type ApprovalKey,
  type ApprovalKeys as Keys,
  loadApprovalKeys,
  loadEveryKey,
} from '../../../core/release/approvalKeys';
import { requestErrorCode } from '../../../core/requests/client';
import { chooseApprovalKey } from '../../../core/store/slices/approvalKey';
import { CARD_SECTION, CARD_TITLE } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage } from '../../calm/FullListPage';
import { Info, InfoRow } from '../../calm/Info';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState } from '../../calm/ReadState';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { ApprovalKeys, keySorts, noKeyReason } from '../../release/ApprovalKeys';
import { useAppEnv } from '../../shell/context';
import { ERROR_LINK, ErrorLayout } from '../errors/ErrorLayout';
import { APP_START } from '../login/StartRedirect';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../members/ActionDialog';
import '../../../core/i18n/lazy/deploy';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const PRIMARY = `${KIT_PRIMARY} self-start disabled:opacity-50`;
const LINK =
  'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline [overflow-wrap:anywhere] focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const VALUE = 'min-w-0 font-mono text-xs [overflow-wrap:anywhere]';
/** The lines of the request text shown after the compare link (time and nonce, ADR-849 section 7). */
const LATER = ['issued', 'not-after', 'nonce'];

type Load =
  /** `count`: how many keys the sub-page has read so far, once a further page follows. */
  | { readonly kind: 'loading'; readonly count?: number }
  | { readonly kind: 'failed'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly place: Place;
      readonly view: ApprovalView;
      /** The entries `view` was made of; a recount reads only what came after them. */
      readonly mailbox: Mailbox;
      /** The first ten keys, or every key on the sub-page. */
      readonly keys: readonly ApprovalKey[];
      /** Whether the hub has further keys behind these. */
      readonly more: boolean;
      /** How many of the person's sign-in passkeys the read left out because they cannot approve. */
      readonly signInUnusable: number;
      readonly rpId: string;
    };

type Notice = { readonly kind: 'signed' | 'cancelled' | 'unclear' } | { readonly kind: 'error'; readonly code: string };

/** Whether a failed send may have reached the hub (a lost or malformed answer, an outage): the entry is kept. */
const unclear = (cause: unknown): boolean =>
  !(cause instanceof HubError) || cause.status >= 500 || cause.code === 'unavailable';

/** The page of `/deploy/:target/:request` or, `full`, its sub-page of every approval key `.../keys`. */
function Screen({ full }: { readonly full: boolean }) {
  const { target, request } = useParams();
  if (!validAddress(target, request)) return <Invalid />;
  return <Approval key={`${target} ${request}`} targetId={target!} requestId={request!} full={full} />;
}

/** The page of the route (module comment). */
export function DeployApprovalScreen() {
  return <Screen full={false} />;
}

/** The sub-page of every approval key of the person (C3, C4): the same reads and checks, and every key signs. */
export function DeployKeysScreen() {
  return <Screen full />;
}

function Invalid() {
  const { t } = useI18n();
  return (
    <ErrorLayout
      testId="deploy.invalid"
      prefix="deploy.invalid"
      title={t('deploy.invalid.title')}
      body={t('deploy.invalid.text')}
    >
      <Link className={ERROR_LINK} to={APP_START} data-testid="deploy.home">
        {t('error-pages.home')}
      </Link>
    </ErrorLayout>
  );
}

function Approval({
  targetId,
  requestId,
  full,
}: {
  readonly targetId: string;
  readonly requestId: string;
  readonly full: boolean;
}) {
  const { app, credentials, origin } = useAppEnv();
  const { t } = useI18n();
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  // the signature of the person's gesture not yet taken by the mailbox: sent again unchanged
  const [kept, setKept] = useState<Kept | null>(null);
  const reread = useCallback(() => {
    setLoad({ kind: 'loading' });
    setAttempt((value) => value + 1);
  }, []);
  // the key block reports the keys after every read of its own: they are offered without reading the page again
  const takeKeys = useCallback(
    ({ keys, more, signInUnusable }: Keys) => setLoad((now) => ({ ...(now as ReadyLoad), keys, more, signInUnusable })),
    [],
  );
  /** The keys the page shows: every key on the sub-page (`onRead`: how many are read so far), else the first ten with
   *  the chosen one in front. The choice is taken at the read: a key chosen by signing on this page reads nothing
   *  again. */
  const loadKeys = useCallback(
    (onRead?: (read: number) => void): Promise<Keys> => {
      const request = (method: string, path: string, options?: { body: unknown }) =>
        app.tasks.client.request(method, path, options);
      if (full) return loadEveryKey(request, onRead);
      return loadApprovalKeys(request, app.store.getState().approvalKey.chosen);
    },
    [app, full],
  );
  useEffect(() => {
    let live = true;
    // only while the page still loads: the request read beside it may have failed already
    const progress = (count: number) =>
      live && setLoad((now) => (now.kind === 'loading' ? { kind: 'loading', count } : now));
    const read = async (): Promise<Load> => {
      // side by side: the key read needs nothing of the request's (06-web.md section 12.2a)
      const [found, { rpId, keys, more, signInUnusable }] = await Promise.all([
        loadApproval(app.tasks, targetId, requestId, origin),
        loadKeys(progress),
      ]);
      return { kind: 'ready', ...found, keys, more, signInUnusable, rpId };
    };
    read().then(
      (next) => live && setLoad(next),
      (caught: unknown) => live && setLoad({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, targetId, requestId, origin, attempt, loadKeys]);

  /** Reads what the mailbox took since and recounts, keeping the page (after a signature); answers the page as it is
   *  then, from which the next step reads on. */
  const recount = async (ready: ReadyLoad): Promise<ReadyLoad> => {
    const mailbox = await readOn(app.tasks, ready.view.target.id, ready.mailbox);
    const { entries, cut } = mailbox;
    const view = await assemble(ready.view.target, entries, requestId, app.tasks.now(), origin, cut);
    const next = { ...ready, view, mailbox };
    setLoad(next);
    return next;
  };

  /** Asks the hub for exactly `key` again (`first`, one key): while it is active the page keeps its list, and a key
   *  removed or retired meanwhile is offered no more, wherever in the list it stood (ADR-849 section 5). */
  const rekey = async (ready: Extract<Load, { kind: 'ready' }>, key: ApprovalKey) => {
    const request = (method: string, path: string, options?: { body: unknown }) =>
      app.tasks.client.request(method, path, options);
    const held = await loadApprovalKeys(request, key.credentialId, 1);
    if (held.keys[0]?.credentialId === key.credentialId) return ready;
    const { keys, more, signInUnusable } = await loadKeys();
    const next = { ...ready, keys, more, signInUnusable };
    setLoad(next);
    return next;
  };
  const listed = (ready: Extract<Load, { kind: 'ready' }>, key: ApprovalKey) =>
    ready.keys.some((item) => item.credentialId === key.credentialId);
  /** Whether `key` may sign on the page as it is: still listed, signing still offered, and not signed yet. */
  const open = (ready: ReadyLoad, key: ApprovalKey) =>
    listed(ready, key) && offered(ready.view) && !ready.view.fingerprints.includes(key.fingerprint);

  /** The mailbox holds the signature. A key that signed on the sub-page is the chosen one from now on, so the landing
   *  page, which reads ten keys, has it among them; a step that ended before this leaves the person's choice as it is. */
  const taken = ({ key }: Kept) => {
    setKept(null);
    setNotice({ kind: 'signed' });
    if (full) chooseApprovalKey(app.store, key.credentialId);
  };

  const deliver = async (ready: Extract<Load, { kind: 'ready' }>, signature: Kept) => {
    try {
      await store(app.tasks, signature);
      taken(signature);
      await recount(ready);
    } catch (caught) {
      if (!unclear(caught)) {
        setKept(null);
        setNotice({ kind: 'error', code: requestErrorCode(caught) });
        return;
      }
      setKept(signature);
      setNotice({ kind: 'unclear' });
      try {
        // the mailbox may hold it already: then nothing is sent again
        const { view } = await recount(ready);
        if (view.fingerprints.includes(signature.key.fingerprint)) taken(signature);
      } catch {
        // the mailbox is unreadable as well: the kept signature waits for "Send again"
      }
    }
  };

  const give = async (ready: Extract<Load, { kind: 'ready' }>, key: ApprovalKey) => {
    setBusy(true);
    setNotice(null);
    try {
      // the page may be old: the keys and the mailbox are read again and signing goes on only while it is still offered
      const fresh = await recount(await rekey(ready, key));
      if (!open(fresh, key)) return;
      const signature = await sign(app.tasks, credentials, fresh.view, key, ready.rpId, origin);
      // the ceremony may take minutes: read again and store only while signing is still offered and the key unsigned
      const later = await recount(await rekey(fresh, key));
      if (!open(later, key)) return;
      await deliver(later, signature);
    } catch (caught) {
      const cancelled = caught instanceof CeremonyCancelled;
      setNotice(cancelled ? { kind: 'cancelled' } : { kind: 'error', code: requestErrorCode(caught) });
    } finally {
      setBusy(false);
    }
  };

  const resend = async (ready: Extract<Load, { kind: 'ready' }>, signature: Kept) => {
    setBusy(true);
    setNotice(null);
    try {
      // sent again only on the condition of `give`; a request no longer offered drops the kept signature
      const fresh = await recount(await rekey(ready, signature.key));
      if (fresh.view.fingerprints.includes(signature.key.fingerprint)) {
        taken(signature);
      } else if (!open(fresh, signature.key)) {
        setKept(null);
      } else {
        await deliver(fresh, signature);
      }
    } catch {
      // nothing could be read: the kept signature waits for the next "Send again"
      setNotice({ kind: 'unclear' });
    } finally {
      setBusy(false);
    }
  };

  const landing = `/deploy/${targetId}/${requestId}`;
  if (full) {
    return (
      <AllKeys
        load={load}
        busy={busy}
        kept={kept}
        notice={notice}
        back={landing}
        onSign={(ready, key) => void give(ready, key)}
        onResend={(ready, signature) => void resend(ready, signature)}
        onRetry={reread}
      />
    );
  }
  return (
    <Page
      head={<PageHead title={t('deploy.title')} testId="deploy.head" />}
      testId="deploy.screen"
      data={{ 'data-status': load.kind }}
    >
      <div className="flex w-full min-w-0 flex-col gap-4">
        <Warning />
        {load.kind !== 'ready' ? (
          <Reading load={load} onRetry={reread} />
        ) : (
          <Ready
            load={load}
            busy={busy}
            kept={kept}
            allTo={`${landing}/keys`}
            onSign={(key) => void give(load, key)}
            onResend={(signature) => void resend(load, signature)}
            onKeys={takeKeys}
          />
        )}
        {notice !== null && <NoticeLine notice={notice} />}
        {load.kind === 'ready' && (
          <button type="button" className={BUTTON} onClick={reread} disabled={busy} data-testid="deploy.reload">
            {t('deploy.reload')}
          </button>
        )}
      </div>
    </Page>
  );
}

type ReadyLoad = Extract<Load, { kind: 'ready' }>;

/** The read while it is not ready: "Loading", on the sub-page with the number of keys read so far, or the failure with
 *  its reason and "Reload" (the calm `ReadState`). */
function Reading({ load, onRetry }: { readonly load: Exclude<Load, ReadyLoad>; readonly onRetry: () => void }) {
  const { locale } = useI18n();
  const read = { answer: null, error: load.kind === 'failed' ? load.code : null, reload: onRetry };
  const count = load.kind === 'loading' ? (load.count ?? 0) : 0;
  return (
    <ReadState
      read={read}
      failed="deploy.load-failed"
      loading={count > 0 ? 'release.keys.loading.read' : 'deploy.loading'}
      loadingParams={{ count: formatNumber(count, locale) }}
      testId="deploy.read"
    />
  );
}

/** "Send again" for the kept signature (module comment). */
function ResendButton({
  kept,
  busy,
  onResend,
}: {
  readonly kept: Kept;
  readonly busy: boolean;
  readonly onResend: (signature: Kept) => void;
}) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      className={PRIMARY}
      onClick={() => onResend(kept)}
      disabled={busy}
      data-testid="deploy.resend"
      data-credential={kept.key.credentialId}
    >
      {t('deploy.resend')}
    </button>
  );
}

/** The signatures on the platform and every reason signing is refused. */
function SigningHead({ view }: { readonly view: ApprovalView }) {
  const { t } = useI18n();
  return (
    <>
      <InfoRow
        info={
          <Info topic={t('deploy.sign')} testId="deploy.count.info">
            {t('deploy.count.note')}
            {t('deploy.count.both')}
          </Info>
        }
      >
        <p
          className="m-0 text-sm font-medium text-gray-900"
          data-testid="deploy.count"
          data-count={view.fingerprints.length}
        >
          {t('deploy.count', { count: view.fingerprints.length, required: REQUIRED })}
        </p>
      </InfoRow>
      {view.refusals.length > 0 && (
        <div role="alert" className="flex flex-col gap-1 text-sm text-red-800" data-testid="deploy.refused">
          <p className="m-0">{t('deploy.refused')}</p>
          <ul className="m-0 flex list-disc flex-col gap-1 pl-5">
            {view.refusals.map((refusal) => (
              <RefusalLine key={refusal.kind} refusal={refusal} />
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

/** The person's approval keys in their loaded order, each with what the page offers for it. */
function keyItems(load: ReadyLoad, busy: boolean, kept: Kept | null, onSign: (key: ApprovalKey) => void): KeyItem[] {
  const { view, keys } = load;
  const open = offered(view);
  const unsigned = unsignedKeys(keys, view);
  return keys.map((key) => {
    const signed = view.fingerprints.includes(key.fingerprint);
    const usable = open && !signed && kept === null && unsigned.includes(key);
    return { key, only: keys.length === 1, signed, usable, busy, onSign };
  });
}

/** The sub-page of every approval key (C4): the shared shell with a search and the orders of the keys, the count of
 *  signatures and the refusals above the keys; a key that has not signed signs this request from here as well. */
function AllKeys({
  load,
  busy,
  kept,
  notice,
  back,
  onSign,
  onResend,
  onRetry,
}: {
  readonly load: Load;
  readonly busy: boolean;
  readonly kept: Kept | null;
  readonly notice: Notice | null;
  readonly back: string;
  readonly onSign: (ready: ReadyLoad, key: ApprovalKey) => void;
  readonly onResend: (ready: ReadyLoad, signature: Kept) => void;
  readonly onRetry: () => void;
}) {
  const { t, locale } = useI18n();
  const sorts = useMemo(() => keySorts(t, locale, keyText), [t, locale]);
  const ready = load.kind === 'ready' ? load : null;
  const items = ready === null ? NO_KEYS : keyItems(ready, busy, kept, (key) => onSign(ready, key));
  return (
    <FullListPage<KeyItem>
      title={t('deploy.keys.all.title')}
      back={{ to: back, label: t('deploy.keys.all.back') }}
      listId="deploy.keys"
      items={items}
      getKey={keyOf}
      Row={AllKeysRow}
      text={keyText}
      sorts={sorts}
      searchLabel={t('deploy.keys.all.search')}
      searchPlaceholder={t('deploy.keys.all.search')}
      ready={ready !== null}
      testId="deploy.all"
      intro={
        ready !== null && (
          <>
            {/* every line of the request above the keys that sign it (ADR-849 section 2, "Blind signing") */}
            <Warning />
            <RequestCard view={ready.view} />
            <StatusCard view={ready.view} />
            <SigningHead view={ready.view} />
            {notice !== null && <NoticeLine notice={notice} />}
            {kept !== null && offered(ready.view) && (
              <ResendButton kept={kept} busy={busy} onResend={(signature) => onResend(ready, signature)} />
            )}
          </>
        )
      }
      empty={
        load.kind !== 'ready' ? (
          <Reading load={load} onRetry={onRetry} />
        ) : (
          <p className="m-0 text-sm text-gray-700" data-testid="deploy.all.empty">
            {t(noKeyReason(load.signInUnusable))}
          </p>
        )
      }
    />
  );
}

const NO_KEYS: readonly KeyItem[] = [];

/** What the search of the sub-page matches and its second order sorts by: the key's fingerprint. */
const keyText = (item: KeyItem): string => item.key.fingerprint;

function NoticeLine({ notice }: { readonly notice: Notice }) {
  const { t, error } = useI18n();
  if (notice.kind === 'error') {
    return (
      <p
        role="alert"
        className="m-0 text-sm text-red-800"
        data-testid="deploy.notice"
        data-kind="error"
        data-code={notice.code}
      >
        {error(notice.code).title}
      </p>
    );
  }
  return (
    <p role="status" className="m-0 text-sm text-gray-800" data-testid="deploy.notice" data-kind={notice.kind}>
      {t(`deploy.notice.${notice.kind}`)}
    </p>
  );
}

function Line({ name, value }: { readonly name: string; readonly value: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5 md:flex-row md:gap-3" data-testid="deploy.line" data-field={name}>
      <span className="text-xs font-medium text-gray-600 md:w-32 md:shrink-0">{name}</span>
      <span className={VALUE}>{value}</span>
    </div>
  );
}

function RefusalLine({ refusal }: { readonly refusal: Refusal }) {
  const { t } = useI18n();
  const reason = refusal.kind === 'text' ? refusal.reason : '';
  return (
    <li className="m-0" data-testid="deploy.refusal" data-kind={refusal.kind} data-reason={reason}>
      {refusal.kind === 'text'
        ? t('deploy.refusal.text', { reason: t(`deploy.reason.${refusal.reason}`) })
        : t(`deploy.refusal.${refusal.kind}`)}
    </li>
  );
}

/** One approval key of the person in the list of the signing card, with what the page offers for it. */
interface KeyItem {
  readonly key: ApprovalKey;
  /** Whether it is the person's one key: its button then names no key. */
  readonly only: boolean;
  readonly signed: boolean;
  readonly usable: boolean;
  readonly busy: boolean;
  readonly onSign: (key: ApprovalKey) => void;
}

/** One row of the key list: the key, "signed" or its own sign button. */
function KeyRow({ item }: RowProps<KeyItem>) {
  const { t } = useI18n();
  const { key, only, signed, usable, busy, onSign } = item;
  const nameId = useId();
  return (
    <div
      className="flex min-w-0 flex-col gap-1 md:flex-row md:items-center md:gap-3"
      data-testid="deploy.key"
      data-credential={key.credentialId}
      data-state={signed ? 'signed' : 'unsigned'}
    >
      <span id={nameId} className={`${VALUE} md:flex-1`}>
        {t(`deploy.key.${key.kind}`, { fingerprint: key.fingerprint })}
      </span>
      {signed && (
        <StateLabel label={t('deploy.key.signed')} tone="good" code="signed" testId="deploy.key.signed" wrap />
      )}
      {usable && (
        <button
          type="button"
          className={PRIMARY}
          onClick={() => onSign(key)}
          disabled={busy}
          aria-describedby={nameId}
          data-testid="deploy.sign.key"
          data-credential={key.credentialId}
        >
          {t(only ? 'deploy.sign.only' : 'deploy.sign.key')}
        </button>
      )}
    </div>
  );
}

/** One row of the sub-page of every key: the row of the key list with the key's allowed-signers line, for an operator. */
function AllKeysRow({ item }: RowProps<KeyItem>) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <KeyRow item={item} />
      <code
        className="select-all font-mono text-xs text-gray-600 [overflow-wrap:anywhere]"
        data-testid="deploy.all.line"
      >
        {item.key.line}
      </code>
    </div>
  );
}

const keyOf = (item: KeyItem): string => item.key.credentialId;

/** The keys shown at rest: a deploy takes two signatures, so two keys cover it while the page stays within the height
 *  of a landing page also for an image request (06-web.md section 12.3c, C2; C3 allows up to ten). */
const KEYS_SHOWN = 2;

/** The person's first ten keys in their loaded order, as many as a list of a landing page may hold (06-web.md section
 *  12.3c, C3): `KEYS_SHOWN` at rest in the shared list, the rest of the ten in place behind "{n} more approval keys –
 *  show", and while the hub has more than these (`more`) the link "Show all" to the sub-page of every key. */
function KeyList({
  items,
  more,
  allTo,
}: {
  readonly items: readonly KeyItem[];
  readonly more: boolean;
  readonly allTo: string;
}) {
  const { t } = useI18n();
  const rest = items.slice(KEYS_SHOWN, OVERVIEW_LIMIT);
  return (
    <>
      <OverviewList
        items={items}
        getKey={keyOf}
        Row={KeyRow}
        label={t('deploy.keys')}
        limit={KEYS_SHOWN}
        testId="deploy.keys"
      />
      {rest.length > 0 && (
        <Disclosure
          summary={t('deploy.keys.rest', { n: rest.length })}
          testId="deploy.keys.rest"
          // "Show all" beside the toggle: visible at rest, whether the rest is open or closed (C3)
          {...(more && {
            aside: (
              <Link className={LINK} to={allTo} data-testid="deploy.keys.all">
                {t('calm.overview.show-all.more')}
              </Link>
            ),
          })}
        >
          <OverviewList
            items={rest}
            getKey={keyOf}
            Row={KeyRow}
            label={t('deploy.keys.more.label')}
            testId="deploy.keys.rest.list"
          />
        </Disclosure>
      )}
    </>
  );
}

/** The request as the target's device signed it, every line unabridged, with the compare link and an image's digest
 *  and warning (ADR-849 section 2, "Blind signing"): on the page and above the keys of its sub-page, so no key signs
 *  a text that is not shown above it. */
function RequestCard({ view }: { readonly view: ApprovalView }) {
  const { t } = useI18n();
  const request = view.proposal?.request ?? null;
  const secret = view.target.secret!;
  const compare = request === null ? null : compareUrl(request);
  const images = request === null ? [] : request.artifacts.flatMap((item) => imageOf(item) ?? []);
  return (
    <section className={CARD_SECTION} aria-label={t('deploy.request')} data-testid="deploy.request">
      <h2 className={CARD_TITLE}>{t('deploy.request')}</h2>
      <p className="m-0 text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="deploy.label">
        {t('deploy.target', { label: secret.label })}
      </p>
      {request === null && view.proposal?.text != null && (
        <pre className={`${VALUE} m-0 whitespace-pre-wrap`} data-testid="deploy.raw">
          {view.proposal.text}
        </pre>
      )}
      {request !== null && (
        <div className="flex min-w-0 flex-col gap-2">
          <div className="flex min-w-0 flex-col gap-2" data-testid="deploy.lines.what">
            {request.lines
              .filter(([name]) => !LATER.includes(name))
              .map(([name, value], index) => (
                <Line key={`${name} ${index}`} name={name} value={value} />
              ))}
          </div>
          {compare !== null ? (
            <a className={LINK} href={compare} target="_blank" rel="noreferrer" data-testid="deploy.compare">
              {t('deploy.compare')}
            </a>
          ) : (
            <a className={LINK} href={commitUrl(request)} target="_blank" rel="noreferrer" data-testid="deploy.commit">
              {t('deploy.commit')}
            </a>
          )}
          {images.map((image) => (
            <div key={image.digest} className="flex min-w-0 flex-col gap-1" data-testid="deploy.image">
              <Line name={t('deploy.image.digest')} value={image.digest} />
              <p className="m-0 text-xs text-amber-900">{t('deploy.image.warning')}</p>
            </div>
          ))}
          <div className="flex min-w-0 flex-col gap-2" data-testid="deploy.lines.when">
            {request.lines
              .filter(([name]) => LATER.includes(name))
              .map(([name, value]) => (
                <Line key={name} name={name} value={value} />
              ))}
          </div>
        </div>
      )}
    </section>
  );
}

/** The device's newest signed status: its time, the deployed commit and what its last run said about this request. */
function StatusCard({ view }: { readonly view: ApprovalView }) {
  const { t } = useI18n();
  return (
    <section className={CARD_SECTION} aria-label={t('deploy.status')} data-testid="deploy.status">
      <h2 className={CARD_TITLE}>{t('deploy.status')}</h2>
      {view.status === null ? (
        <p className="m-0 text-sm text-gray-700" data-testid="deploy.status.none">
          {t('deploy.status.none')}
        </p>
      ) : (
        <div className="flex min-w-0 flex-col gap-2">
          <TimeLabel at={view.status.status.time} testId="deploy.status.time" />
          <Line name={t('deploy.status.deployed')} value={view.status.status.deployed ?? t('deploy.status.nothing')} />
          {view.status.results.length === 0 ? (
            <p className="m-0 text-sm text-gray-700" data-testid="deploy.status.silent">
              {t('deploy.status.silent')}
            </p>
          ) : (
            view.status.results.map((line, index) => (
              <div key={index} data-testid="deploy.status.result" data-kind={line.kind}>
                <Line name={t(`deploy.status.${line.kind}`)} value={line.detail} />
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}

/** The production warning above the request (ADR-849 section 7). */
function Warning() {
  const { t } = useI18n();
  return (
    <p className="m-0 text-sm font-medium text-amber-900" role="note" data-testid="deploy.warning">
      {t('deploy.warning')}
    </p>
  );
}

function Ready({
  load,
  busy,
  kept,
  allTo,
  onSign,
  onResend,
  onKeys,
}: {
  readonly load: ReadyLoad;
  readonly busy: boolean;
  readonly kept: Kept | null;
  readonly allTo: string;
  readonly onSign: (key: ApprovalKey) => void;
  readonly onResend: (signature: Kept) => void;
  readonly onKeys: (found: Keys) => void;
}) {
  const { t } = useI18n();
  const { view, keys } = load;
  const open = offered(view);
  // one of the person's keys signed already: the page says where the second signature may come from
  const mine = keys.some((key) => view.fingerprints.includes(key.fingerprint));
  return (
    <>
      <RequestCard view={view} />
      <StatusCard view={view} />

      <section className={CARD_SECTION} aria-label={t('deploy.sign')} data-testid="deploy.signing">
        <h2 className={CARD_TITLE}>{t('deploy.sign')}</h2>
        <SigningHead view={view} />
        {keys.length === 0 && open && kept === null && (
          <div className="flex min-w-0 flex-col gap-2" data-testid="deploy.keys.setup">
            <ApprovalKeys allTo={allTo} onKeys={onKeys} />
          </div>
        )}
        {keys.length > 0 && <KeyList items={keyItems(load, busy, kept, onSign)} more={load.more} allTo={allTo} />}
        {open && mine && view.fingerprints.length < REQUIRED && (
          <p className="m-0 text-sm text-gray-800" data-testid="deploy.sign.second">
            {t('deploy.sign.second')}
          </p>
        )}
        {kept !== null && open && <ResendButton kept={kept} busy={busy} onResend={onResend} />}
        {keys.length > 0 && open && kept === null && (
          <Disclosure summary={t('release.keys.title')} testId="deploy.keys.details">
            <ApprovalKeys allTo={allTo} listed onKeys={onKeys} />
          </Disclosure>
        )}
      </section>
    </>
  );
}
