// The organization's KAS login of the mail provider in the section "Credentials" (ADR-418 and ADR-1892 as amended on
// 2026-12-23, on while the hub has both `org_kas` and `org_subscriptions` on, `orgKasOn`;
// `core/credentials/orgkas.ts`). For every organization the user is an
// active admin of (`kasAdminOrgs`) one card: whether a login is stored (its login name and the time of its last change,
// never the password), "Store" or "Replace" (a form of login and password), "Show password" and "Delete" with a
// confirmation. Nobody but an active admin sees anything of it, and with the switch off nothing is shown. A key this
// admin does not hold (`ORG_KEY_MISSING`) is said in words; the command that rotates the key is offered only behind its
// copy control (`RotateCommand`, calm rules C9 and C11), as "My subscriptions" offers it.
//
// The password is shown only after the hub recorded its reveal (`revealOrgKas`), only on this page: it lives in this
// component's state alone (never a store, the URL, a log or an error), is hidden again after `REVEAL_MS`, when the page
// is hidden or left, and before every change; "Copy" puts it on the clipboard.
//
// `KasMove` is the user's side: a `kas` record of the user from before is shown in the list with the notice that it
// belongs to the organization now and one click that moves it there (`moveKasToOrg`, no password typed again).
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  deleteOrgKas,
  KAS_EXISTS,
  KAS_TAKEOVER_RUNNING,
  KasTakeoverRunning,
  kasAdminOrgs,
  kasMoveTargets,
  type KasMoveTargets,
  loadOrgKas,
  privateOrgIds,
  moveKasToOrg,
  ORG_KEY_MISSING,
  ORG_READERS_UNKNOWN,
  type OrgKas,
  revealOrgKas,
  type ShownKas,
  storeOrgKas,
} from '../../../../core/credentials/orgkas';
import { isKasBody, KAS_LOGIN_MAX, KAS_PASSWORD_MAX } from '../../../../core/credentials/records';
import { formatNumber } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import { type Action, ActionGroup } from '../../../calm/ActionGroup';
import { CopyButton } from '../../../calm/CopyButton';
import { Disclosure } from '../../../calm/Disclosure';
import { FullListPage } from '../../../calm/FullListPage';
import { COPIED_MS } from '../../../calm/NameWithId';
import { Overview, OverviewList } from '../../../calm/Overview';
import { TimeSentence } from '../../../calm/TimeSentence';
import { orgEntry } from '../../../../core/store/slices/orgs';
import { PROFILE_KINDS, selectDirectory } from '../../../../core/tasks/directory';
import { pullOnce } from '../../../../core/tasks/pull';
import { CLOCK_MS } from '../../../calm/TimeLabel';
import { useNow } from '../../../countdown/useNow';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../../subscriptions/useSubscriptions';
import { Picker } from '../../../lists/Picker';
import { useReveal } from '../../../hooks/useReveal';
import { useStore } from '../../../hooks/useStore';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useI18n } from '../../../i18n';
import { Dialog } from '../../../screens/members/Dialog';
import { DialogActions } from '../../../responsive/Sheet';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { BUTTON, PRIMARY } from './DevicePicker';
import '../../../../core/i18n/lazy/credentials';
import '../../../../core/i18n/lazy/subscription-login';

/** How long a revealed password stays on the page (ms). */
export const REVEAL_MS = 30_000;
const INPUT = 'min-h-11 rounded border border-gray-400 px-4 font-mono text-sm';

/** The organizations whose KAS login the user manages, as a stable list (a new list of the same IDs is no new value). */
function useKasOrgs(): readonly string[] {
  const { app } = useAppEnv();
  const joined = useStore((state) => kasAdminOrgs(state).join(','), app.store);
  return useMemo(() => (joined === '' ? [] : joined.split(',')), [joined]);
}

/** The text of a failure of the organization's KAS login: its own words for a concurrent change and a missing key. */
function useFailure(): (code: string) => string {
  const { t } = useI18n();
  const reason = useReason();
  return (code) => {
    if (code === 'version_conflict' || code === 'epoch_stale') return t('credentials.orgkas.conflict');
    if (code === ORG_KEY_MISSING) return t('credentials.orgkas.key-missing');
    if (code === ORG_READERS_UNKNOWN) return t('credentials.orgkas.readers-unknown');
    return reason(code);
  };
}

/** The command that rotates the organization's key, offered after the words of a missing key (`ORG_KEY_MISSING`): only
 *  behind its copy control, as "My subscriptions" offers it (`OrgSubscriptions`; calm rules C9 and C11). Nothing for any
 *  other code. */
function RotateCommand({ org, code }: { readonly org: string; readonly code: string | null }) {
  const { t } = useI18n();
  if (code !== ORG_KEY_MISSING) return null;
  return (
    <CopyButton
      text={`agent-platform subscriptions org-rotate --org ${org}`}
      label={t('subscription-login.org.rotation-copy')}
      status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
      resetMs={COPIED_MS}
      testId="orgkas.rotation.copy"
    />
  );
}

/** A revealed password with the record it belongs to: the ID and version the reveal was asked for. */
interface Revealed extends ShownKas {
  readonly password: string;
}

/** The revealed password while it belongs to the record the card shows (the same ID and version), else null. */
function belongsTo(value: Revealed | null, shown: ShownKas | null): string | null {
  if (value === null || shown === null) return null;
  return value.recordId === shown.recordId && value.version === shown.version ? value.password : null;
}

/** The refusals of a delete after which the record its dialog names is no longer the one to delete: another record or
 *  version stored meanwhile, and a takeover's reservation (whose renewals and release write new versions). */
const STALE_DELETE: ReadonlySet<string> = new Set(['version_conflict', KAS_TAKEOVER_RUNNING]);

/** A failed delete: its code, and the time a takeover of the agent tool ends at the latest (`KasTakeoverRunning`). */
interface DeleteFailure {
  readonly code: string;
  readonly until: string | null;
  /** A conflict whose read after it showed no record (none, or a failed read): its text claims nothing of the card. */
  readonly unread?: boolean;
}

/** The state of a card a note is bound to (`useCardNote`): its status and the record and version it shows or names. */
const cardState = (status: string, named: ShownKas | null): string =>
  `${status}:${named === null ? '' : `${named.recordId}:${named.version}`}`;

/** The state the first read after an event must show for its note (`useCardNote`): one exact `cardState`, a test of
 *  it, or any (null). */
type Expect = string | ((card: string) => boolean) | null;
const matches = (expect: Expect, card: string): boolean =>
  expect === null || (typeof expect === 'string' ? expect === card : expect(card));
/** The card shows a record (stored, or one that does not open here): the state the conflict note of a refused delete
 *  speaks of ("the card now shows the stored KAS login"). */
const showsRecord = (card: string): boolean => card.startsWith('stored:') || card.startsWith('unverifiable:');

/** `seq`: the number of the read of the card that answered (every read of a card counts up from 1). */
type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly found: OrgKas; readonly seq: number }
  | { readonly kind: 'error'; readonly code: string; readonly seq: number };

/** A note of the card about something that happened to its record (a refused delete, a store), bound to the state of
 *  the card the first read after it shows (`card`, read `after` the read number `started` held then): the note shows from
 *  that read on, as long as the card still shows that record, version and state, and ends once the card shows another
 *  one (a replacement or deletion read by the section's refresh), so its present-tense text never outlives the state it
 *  describes. `expect` (of `set`) names the state of the card the first read must show for the note to show at all (the
 *  stored login: the record and version just written; or a test of the state, such as "a record"); a first read of any
 *  other state - none, a failed read, another record or version - shows `otherwise` instead (a text true for every
 *  state), or drops the note unshown when there is none. */
function useCardNote<T>(card: string, read: number, started: { readonly current: number }) {
  const [bound, setBound] = useState<{
    readonly value: T;
    readonly after: number;
    readonly at: string | null;
    readonly expect: Expect;
    readonly otherwise: T | null;
  } | null>(null);
  // the state follows the card during the render (React's adjustment of state to a prop, no effect): bound to the first
  // read after the event (its `otherwise`, or dropped, when that read shows another state than the expected one), ended
  // by another state of the card
  if (bound !== null && bound.at === null && read > bound.after)
    setBound(
      matches(bound.expect, card)
        ? { ...bound, at: card }
        : bound.otherwise === null
          ? null
          : { ...bound, value: bound.otherwise, at: card },
    );
  else if (bound !== null && bound.at !== null && bound.at !== card) setBound(null);
  const set = useCallback(
    (value: T, expect: Expect = null, otherwise: T | null = null) =>
      setBound({ value, after: started.current, at: null, expect, otherwise }),
    [started],
  );
  const clear = useCallback(() => setBound(null), []);
  return { value: bound !== null && bound.at === card ? bound.value : null, set, clear };
}

function KasForm({
  org,
  replace,
  onSaved,
  onClose,
}: {
  readonly org: string;
  readonly replace: boolean;
  readonly onSaved: (written: ShownKas) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const failure = useFailure();
  const [login, setLogin] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<'idle' | 'invalid' | { readonly code: string }>('idle');
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const body = { login: login.trim(), password };
    if (!isKasBody(body)) {
      setStatus('invalid');
      return;
    }
    setBusy(true);
    setStatus('idle');
    try {
      const written = await storeOrgKas(app.tasks, org, body);
      setPassword('');
      onSaved(written);
    } catch (error) {
      setStatus({ code: requestErrorCode(error) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="flex flex-col gap-2" onSubmit={(event) => void submit(event)} data-testid="orgkas.form">
      <label className="flex flex-col gap-1">
        {t('credentials.orgkas.login')}
        <input
          className={INPUT}
          value={login}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setLogin(event.target.value)}
          disabled={busy}
          data-testid="orgkas.form.login"
        />
      </label>
      <label className="flex flex-col gap-1">
        {t('credentials.orgkas.password')}
        <input
          className={INPUT}
          type="password"
          value={password}
          autoComplete="new-password"
          onChange={(event) => setPassword(event.target.value)}
          disabled={busy}
          data-testid="orgkas.form.password"
        />
      </label>
      {status === 'invalid' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.form.invalid">
          {t('credentials.orgkas.invalid', {
            login: formatNumber(KAS_LOGIN_MAX, locale),
            password: formatNumber(KAS_PASSWORD_MAX, locale),
          })}
        </p>
      )}
      {typeof status === 'object' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.form.failed" data-code={status.code}>
          {t('credentials.orgkas.save-failed', { reason: failure(status.code) })}
        </p>
      )}
      {typeof status === 'object' && <RotateCommand org={org} code={status.code} />}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={PRIMARY} disabled={busy} data-testid="orgkas.form.save">
          {replace ? t('credentials.orgkas.replace') : t('credentials.orgkas.set')}
        </button>
        <button type="button" className={BUTTON} disabled={busy} onClick={onClose} data-testid="orgkas.form.cancel">
          {t('credentials.cancel')}
        </button>
      </div>
    </form>
  );
}

function OrgKasCard({ org, round, now }: { readonly org: string; readonly round: number; readonly now: number }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const failure = useFailure();
  const reason = useReason();
  // a private organization is managed like any other, and its card says that it is the user's private one
  const privateOrg = useStore((state) => privateOrgIds(state).includes(org), app.store);
  const orgLabel = useOrgLabel(org, privateOrg);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [own, setOwn] = useState(0);
  const [editing, setEditing] = useState(false);
  // the number of the newest read of the card started (`Load.seq`), for the notes bound to a read after their event
  const started = useRef(0);
  // the shared reveal (`hooks/useReveal`, as the vault's): hidden after `REVEAL_MS` and when the page is hidden; the
  // revealed value carries the ID and version of the record it was asked for
  const revealing = useReveal<Revealed>({ hideAfterMs: REVEAL_MS, whileVisible: true });
  const revealFailure = revealing.failure;
  // the record the delete dialog was opened for: the delete names it, never one stored meanwhile
  const [deleting, setDeleting] = useState<ShownKas | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteFailure, setDeleteFailure] = useState<DeleteFailure | null>(null);
  const reload = useCallback(() => setOwn((value) => value + 1), []);
  useEffect(() => {
    let current = true;
    const seq = (started.current += 1);
    loadOrgKas(app.tasks, org).then(
      (found) => current && setLoad({ kind: 'ready', found, seq }),
      (error: unknown) => current && setLoad({ kind: 'error', code: requestErrorCode(error), seq }),
    );
    return () => {
      current = false;
    };
  }, [app, org, round, own]);
  const found = load.kind === 'ready' ? load.found : null;
  // the record the card displays: a reveal is bound to it, and one shown or on its way ends when another record or
  // version replaces it (a replacement or deletion read by the section's refresh), so the login, version and password
  // on the card always belong to one record
  const shown = found?.status === 'stored' ? { recordId: found.recordId, version: found.version } : null;
  const shownKey = shown === null ? (found?.status ?? load.kind) : `${shown.recordId}:${shown.version}`;
  // the record a delete names: the stored one, or one that does not open here by the ID and version its header names
  const named = found === null || found.status === 'none' ? null : { recordId: found.recordId, version: found.version };
  // the state of the card a note is bound to: the record and version it shows or names, and its status
  const card = cardState(found?.status ?? load.kind, named);
  const read = load.kind === 'loading' ? 0 : load.seq;
  // a refused delete that closed its dialog (`STALE_DELETE`), and a stored login (`orgkas.saved`): both say what the
  // card shows after them, so each ends with that state (`useCardNote`)
  const refused = useCardNote<DeleteFailure>(card, read, started);
  const saved = useCardNote<true>(card, read, started);
  // a takeover's refusal also ends once the card's clock reaches its `until`, by the comparison of `liveTakeover`: the
  // reservation no longer holds then, and "Delete" goes through (a run that ended without its release writes nothing)
  const refusal =
    refused.value !== null && (refused.value.until === null || Date.parse(refused.value.until) > now)
      ? refused.value
      : null;
  // the password only beside the record it was asked for: a value of another record or version is excluded in this
  // very render, so no committed render shows it (or offers its copy) beside a replacement (`belongsTo`)
  const revealed = belongsTo(revealing.value, shown);
  const { hide, pending: revealPending } = revealing;
  useEffect(() => {
    // the state follows: a value or a pending reveal of the record before is dropped (its answer shows nothing)
    if (revealing.value !== null || revealPending) hide();
    // only a change of the displayed record ends a reveal, not the reveal's own state
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shownKey]);
  const reveal = async (record: ShownKas) => {
    // the hub records the reveal first (`revealOrgKas` returns the password only after its answer); the password reaches
    // the page only while this reveal is still the current one and the page is visible (`useReveal`); a stored record
    // other than the displayed one is `version_conflict`, and the card reads the record again
    const outcome = await revealing.reveal(async () => {
      const found = await revealOrgKas(app.tasks, org, record);
      return { password: found.password, recordId: found.recordId, version: found.version };
    });
    if (outcome === 'failed') reload();
  };
  // the delete names the record the card shows: one stored meanwhile is `version_conflict`, and one a takeover of the
  // agent tool holds is refused with the reservation's current expiry, which a running takeover extends (its renewals
  // and its release write new versions); after either the dialog's record is no longer the one to delete, so the card reads the record again,
  // the dialog closes and the card says why, from the read after the refusal on and only while the card shows that read's
  // state (`refused`): "Delete" opened anew names the record then shown, never the old one
  const confirmDelete = async (record: ShownKas) => {
    setDeleteBusy(true);
    setDeleteFailure(null);
    try {
      await deleteOrgKas(app.tasks, org, record);
      setDeleting(null);
      saved.clear();
      reload();
    } catch (error) {
      const code = requestErrorCode(error);
      const failed = { code, until: error instanceof KasTakeoverRunning ? error.until : null };
      if (STALE_DELETE.has(code)) {
        // the conflict's text names the record the card shows: only after a read that shows one, else words true for
        // every state; the takeover's text claims nothing of the card
        if (code === 'version_conflict') refused.set(failed, showsRecord, { ...failed, unread: true });
        else refused.set(failed);
        reload();
        setDeleting(null);
      } else setDeleteFailure(failed);
    } finally {
      setDeleteBusy(false);
    }
  };
  const closeDelete = () => {
    setDeleting(null);
    setDeleteFailure(null);
  };
  // the text of a failed delete: in the open dialog (`deleteFailure`), or on the card after a refusal (`refusal`); the
  // takeover's text says what held the login when "Delete" was chosen and the reservation's current expiry (a running
  // takeover extends it), and shows only before that time (`refusal`)
  const deleteNote = (shown: DeleteFailure | null) =>
    shown !== null && (
      <p role="alert" className="text-sm text-red-800" data-testid="orgkas.delete.failed" data-code={shown.code}>
        {shown.until !== null ? (
          <TimeSentence
            text={(time) => t('credentials.orgkas.delete.running', { time })}
            at={Date.parse(shown.until)}
            now={now}
            testId="orgkas.delete.running"
          />
        ) : shown.code === 'version_conflict' ? (
          t(shown.unread === true ? 'credentials.orgkas.delete.conflict-unread' : 'credentials.orgkas.delete.conflict')
        ) : (
          t('credentials.delete.failed', { reason: failure(shown.code) })
        )}
      </p>
    );
  // "Store" without a login, "Replace" with one; both end a reveal and the card's notes first
  const edit: Action = {
    id: 'edit',
    label: found?.status === 'none' ? t('credentials.orgkas.set') : t('credentials.orgkas.replace'),
    testId: 'orgkas.edit',
    onSelect: () => {
      revealing.hide();
      saved.clear();
      refused.clear();
      setEditing(true);
    },
  };
  const startDelete: Action = {
    id: 'delete',
    label: t('credentials.list.delete'),
    testId: 'orgkas.delete',
    onSelect: () => {
      revealing.hide();
      refused.clear();
      setDeleteFailure(null);
      setDeleting(named);
    },
  };
  // the primary action: "Reveal password" (or "Hide password" while it is shown) of a stored login, else the edit
  const primaryAction = (shown: OrgKas): Action => {
    if (shown.status !== 'stored') return edit;
    if (revealed !== null)
      return { id: 'hide', label: t('credentials.orgkas.hide'), testId: 'orgkas.hide', onSelect: revealing.hide };
    return {
      id: 'reveal',
      label: t('credentials.orgkas.reveal'),
      testId: 'orgkas.reveal',
      disabled: revealing.pending,
      onSelect: () => void reveal({ recordId: shown.recordId, version: shown.version }),
    };
  };
  return (
    <section
      className="flex flex-col gap-2"
      data-testid="orgkas.org"
      data-org={org}
      data-status={found?.status ?? load.kind}
      data-private={privateOrg}
    >
      <h3 className="font-semibold">
        {t('credentials.orgkas.title')} – {orgLabel}
      </h3>
      {/* the explanation is detail, closed until asked for (ADR-796 C6) */}
      <Disclosure summary={t('credentials.orgkas.about')} testId="orgkas.about">
        <p className="text-sm text-gray-600">{t('credentials.orgkas.intro')}</p>
      </Disclosure>
      {load.kind === 'loading' && <p data-testid="orgkas.loading">{t('credentials.orgkas.loading')}</p>}
      {/* a failed read of the hub (also of the key wraps after the record was read, `loadOrgKas`): its reason and
          "Reload", as the shared read state (06-web.md section 9), never "replace or delete it" */}
      {load.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.load-failed" data-code={load.code}>
          {t('credentials.orgkas.load-failed', { reason: reason(load.code) })}{' '}
          <button type="button" className="min-h-11 underline" onClick={reload} data-testid="orgkas.reload">
            {t('app.error.reload')}
          </button>
        </p>
      )}
      {found?.status === 'none' && <p data-testid="orgkas.none">{t('credentials.orgkas.none')}</p>}
      {found?.status === 'stored' && (
        <p data-testid="orgkas.stored">
          {/* the time of the last change as the kit's label: the exact local time on demand (ADR-796 C7) */}
          <TimeSentence
            text={(time) =>
              t('credentials.orgkas.stored', { login: found.login, version: formatNumber(found.version, locale), time })
            }
            at={Date.parse(found.updatedAt)}
            now={now}
            testId="orgkas.stored.time"
          />
        </p>
      )}
      {found?.status === 'unverifiable' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.unverifiable" data-code={found.code}>
          {/* a key this admin does not hold is no defect of the record: its own words, not "replace or delete it" */}
          {found.code === ORG_KEY_MISSING
            ? t('credentials.orgkas.load-failed', { reason: failure(found.code) })
            : t('credentials.orgkas.unverifiable', { reason: reason(found.code) })}
        </p>
      )}
      {found?.status === 'unverifiable' && <RotateCommand org={org} code={found.code} />}
      {saved.value !== null && (
        <p role="status" data-testid="orgkas.saved">
          {t('credentials.orgkas.saved')}
        </p>
      )}
      {revealed !== null && (
        <div className="flex flex-wrap items-center gap-2" data-testid="orgkas.revealed">
          <span className="text-sm text-gray-700">
            {t('credentials.orgkas.revealed', { seconds: formatNumber(REVEAL_MS / 1000, locale) })}
          </span>
          {/* a long password wraps instead of scrolling sideways (ADR-796 C12); every space, tab and line break of it
              stays as it is (`whitespace-pre-wrap`, as the vault's `VaultReveal`) */}
          <code
            className="whitespace-pre-wrap break-all rounded bg-gray-100 px-2 py-1 font-mono text-sm"
            data-testid="orgkas.password"
          >
            {revealed}
          </code>
          <CopyButton
            text={revealed}
            label={t('credentials.orgkas.copy')}
            status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
            resetMs={COPIED_MS}
            testId="orgkas.copy"
          />
        </div>
      )}
      {revealFailure !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.reveal-failed" data-code={revealFailure}>
          {t('credentials.orgkas.reveal-failed', { reason: failure(revealFailure) })}
        </p>
      )}
      <RotateCommand org={org} code={revealFailure} />
      {/* a refusal that closed the dialog (`STALE_DELETE`) says on the card why nothing was deleted, while the card
          shows the state read after it */}
      {deleteNote(refusal)}
      {found !== null && !editing && (
        // the card's actions (ADR-796 C13): one primary action, "Replace" in the menu, "Delete" apart in red
        <ActionGroup
          primary={primaryAction(found)}
          more={found.status === 'stored' ? [edit] : []}
          destructive={found.status === 'none' ? [] : [startDelete]}
          label={t('credentials.orgkas.actions')}
          testId="orgkas.actions"
        />
      )}
      {editing && found !== null && (
        <KasForm
          org={org}
          replace={found.status !== 'none'}
          onSaved={(written) => {
            setEditing(false);
            refused.clear();
            // "stored" only when the first read after the store shows the record and version just written
            saved.set(true, cardState('stored', written));
            reload();
          }}
          onClose={() => setEditing(false)}
        />
      )}
      {deleting !== null && (
        <Dialog
          title={t('credentials.orgkas.delete.title')}
          testId="orgkas.delete.dialog"
          busy={deleteBusy}
          onClose={closeDelete}
        >
          <p>{t('credentials.orgkas.delete.body')}</p>
          {deleteNote(deleteFailure)}
          <DialogActions>
            <button
              type="button"
              className={BUTTON}
              onClick={closeDelete}
              disabled={deleteBusy}
              data-testid="orgkas.delete.cancel"
            >
              {t('credentials.cancel')}
            </button>
            <button
              type="button"
              className="min-h-11 rounded bg-red-700 px-4 font-semibold text-white"
              onClick={() => void confirmDelete(deleting)}
              disabled={deleteBusy}
              data-testid="orgkas.delete.confirm"
            >
              {t('credentials.list.delete')}
            </button>
          </DialogActions>
        </Dialog>
      )}
    </section>
  );
}

/** An organization in a list of this module (the overview, the full list, the move's `Picker`): its ID, whether it is
 *  the user's private one, its name for the search (the directory's, empty while it is not known yet) with the word for
 *  a private one, whether it is chosen (open), and what choosing it does. */
interface OrgItem {
  readonly org: string;
  readonly own: boolean;
  readonly name: string;
  readonly privateWord: string;
  readonly chosen: boolean;
  readonly disabled: boolean;
  readonly choose: () => void;
}

/** A row of the overview or the full list: the organization with what its open card reads with, and whether it is the
 *  user's only organization (its card is shown directly, without a control to open or close it). */
interface OrgRow extends OrgItem {
  readonly round: number;
  readonly now: number;
  readonly alone: boolean;
}

/** Each of `orgs` with its name as the store's directories hold it (`selectDirectory`, '' while it is not known), in
 *  their order, as a stable value - for every one of them, not only the rows shown: the profiles of all of them are
 *  pulled once, as the task dashboard names all organizations (`useDirectories`), so a search reaches every one. */
function useOrgNames(orgs: readonly string[]): readonly (readonly [string, string])[] {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  useEffect(() => {
    for (const org of key === '' ? [] : key.split(',')) {
      pullOnce(app.tasks, org, org, { kinds: PROFILE_KINDS }).catch(() => 0);
    }
  }, [app, key]);
  const joined = useStore(
    (state) => JSON.stringify(orgs.map((org) => [org, selectDirectory(org)(state).orgName ?? ''])),
    app.store,
  );
  return useMemo(() => JSON.parse(joined) as [string, string][], [joined]);
}

const orgKey = (item: OrgItem): string => item.org;
/** The text a search of the organizations matches: the organization's name, and "private" for the user's own. */
const orgText = (item: OrgItem): string => (item.own ? `${item.name} ${item.privateWord}` : item.name);

/** The full list of the organizations' KAS logins (ADR-796: the sub-page of its landing page `/subscriptions/access`). */
export const KAS_ALL_PATH = '/subscriptions/access/kas';

/** One organization of the overview or the full list: a compact row with its name that opens its card - which reads its
 *  record only while it is open - and closes it again. The user's only organization is its card alone: it is always
 *  open, so a control to open or close it would do nothing. */
function OrgKasRow({ item }: { readonly item: OrgRow }) {
  const { t } = useI18n();
  const label = useOrgLabel(item.org, item.own);
  if (item.alone) {
    return (
      <div className="flex min-w-0 flex-col gap-2" data-testid="orgkas.row" data-org={item.org} data-open="true">
        <OrgKasCard org={item.org} round={item.round} now={item.now} />
      </div>
    );
  }
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="orgkas.row" data-org={item.org} data-open={item.chosen}>
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 break-words font-medium">{label}</span>
        <button
          type="button"
          className={BUTTON}
          aria-expanded={item.chosen}
          onClick={item.choose}
          data-testid={`orgkas.open.${item.org}`}
        >
          {item.chosen ? t('credentials.orgkas.close') : t('credentials.orgkas.open')}
        </button>
      </div>
      {item.chosen && <OrgKasCard org={item.org} round={item.round} now={item.now} />}
    </div>
  );
}

/** The rows of the organizations whose KAS login the user manages: each with its name for the search and whether its
 *  card is open; the only organization's card is shown directly, without a control (a row to open would be one click
 *  for nothing, and "Close" could not close the only card). */
function useOrgRows(round: number, now: number): readonly OrgRow[] {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const orgs = useKasOrgs();
  const own = useStore((state) => privateOrgIds(state).join(','), app.store);
  const names = useOrgNames(orgs);
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  return useMemo(() => {
    const ownSet = new Set(own.split(','));
    return names.map(([org, name]): OrgRow => ({
      org,
      own: ownSet.has(org),
      name,
      privateWord: t('orgs.private'),
      chosen: names.length === 1 || opened.has(org),
      alone: names.length === 1,
      disabled: false,
      choose: () =>
        setOpened((before) => {
          const next = new Set(before);
          if (!next.delete(org)) next.add(org);
          return next;
        }),
      round,
      now,
    }));
  }, [own, names, opened, round, now, t]);
}

/** The KAS login of the organizations the user is an active admin of (module comment); nothing for anybody else and
 *  while the switch is off. The shared overview of a calm landing page (ADR-796 C2 to C4): a compact row per
 *  organization for the first `OVERVIEW_LIMIT`, each opening its card, which reads the record only while it is open, and
 *  "Show all {n}" to the full list (`OrgKasAllPage`) when there are more. `round` reads the open cards again (the
 *  section's refresh, `useFreshReload`, and a move of the user's own record). */
export function OrgKasLogins({ round, now }: { readonly round: number; readonly now: number }) {
  const { t } = useI18n();
  const items = useOrgRows(round, now);
  if (items.length === 0) return null;
  return (
    <section className="flex min-w-0 flex-col gap-2" data-testid="orgkas">
      <h3 className="font-semibold">{t('credentials.orgkas.list')}</h3>
      <Overview total={items.length} allTo={KAS_ALL_PATH} testId="orgkas.overview">
        <OverviewList
          items={items}
          getKey={orgKey}
          Row={OrgKasRow}
          label={t('credentials.orgkas.list')}
          testId="orgkas.list"
        />
      </Overview>
    </section>
  );
}

/** The full list of the organizations' KAS logins (`KAS_ALL_PATH`; ADR-796 C3 and C4): every organization the user is
 *  an active admin of as the row of the overview, in the shared `FullListPage` with its windowed list `settings.kas`
 *  (a window, "{n} more entries – show" on request) and a search over the names, which are read for every
 *  organization. The open cards are read again with the subscription list's refresh, as on the landing page. Its route
 *  exists only while the hub has `org_subscriptions` and `org_kas` on (the feature handles of its route). */
export function OrgKasAllPage() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [round, setRound] = useState(0);
  const refresh = useCallback(() => setRound((value) => value + 1), []);
  useFreshReload(app.store, refresh, SUBSCRIPTIONS_REFRESH_MS);
  const now = useNow(true, CLOCK_MS);
  const items = useOrgRows(round, now);
  return (
    <FullListPage<OrgRow>
      title={t('credentials.orgkas.all.title')}
      back={{ to: '/subscriptions/access', label: t('credentials.orgkas.all.back') }}
      listId="settings.kas"
      items={items}
      getKey={orgKey}
      Row={OrgKasRow}
      text={orgText}
      searchLabel={t('credentials.orgkas.search')}
      empty={<p data-testid="orgkas.all.none">{t('credentials.orgkas.all.none')}</p>}
      testId="orgkas.all"
    />
  );
}

/** The name of an organization from its verified log, marked when it is the user's private one. */
function useOrgLabel(org: string, own: boolean): string {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  // never an ID as visible text (ADR-796 C9): an organization without a verified name yet is named by its kind
  const name = useDirectory(org, verified).orgName ?? t('orgs.unnamed');
  return own ? `${name} (${t('orgs.private')})` : name;
}

/** An organization of the choice of the move: one radio of the shared `Picker`. */
function TargetRow({ item }: { readonly item: OrgItem }) {
  const label = useOrgLabel(item.org, item.own);
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="radio"
        name="kas-move-target"
        checked={item.chosen}
        disabled={item.disabled}
        onChange={item.choose}
        data-testid={`credentials.item.kas.move.org.${item.org}`}
      />
      {label}
    </label>
  );
}

/** Where the user's own KAS login may move (`kasMoveTargets`), as a stable value. */
function useMoveTargets(): KasMoveTargets {
  const { app } = useAppEnv();
  const joined = useStore((state) => JSON.stringify(kasMoveTargets(state)), app.store);
  return useMemo(() => JSON.parse(joined) as KasMoveTargets, [joined]);
}

/** The notice of an own KAS login from before: it must move. A record that does not open here cannot move from here (the
 *  move opens it with the user's key): one a replaced agent of the user wrote (`author_not_writer`) is signed again first
 *  (`credentials rotate --force`, the error catalog's repair and the tool's `kas_resign_first`) and then moved; any other
 *  moves with the agent tool on a computer where it opens, and only otherwise is it deleted - never deletion as the only
 *  step. Without an organization to move it to (the user is an admin of none), the user moves nothing, here or with the
 *  agent tool: an admin stores the login for the organization and the user then deletes the own one - after the
 *  repair first for `author_not_writer`, the same way for any other record. */
const notice = (opens: boolean, code: string | null, admin: boolean): string => {
  const resign = !opens && code === 'author_not_writer';
  if (!admin) return resign ? 'credentials.list.kas.resign-first-no-admin' : 'credentials.list.kas.no-admin';
  if (resign) return 'credentials.list.kas.resign-first';
  return opens ? 'credentials.list.kas.move-needed' : 'credentials.list.kas.unopened';
};

/** The organization the move goes to, named beside "Move" (with the private mark): also while a search of the choice
 *  hides its radio, so "Move" never goes to an organization the page does not show. */
function MoveTarget({ org, own }: { readonly org: string; readonly own: boolean }) {
  const { t } = useI18n();
  const label = useOrgLabel(org, own);
  return (
    <span className="text-sm" id="kas-move-target" data-testid="credentials.item.kas.move.target" data-org={org}>
      {t('credentials.list.kas.move.target', { org: label })}
    </span>
  );
}

/** The notice and the move of the user's own KAS login from before (module comment), in its row of the list. The
 *  target follows the agent tool's rule (`kasMoveTargets`): the only team organization is preselected; among several,
 *  and for a private organization, the user chooses explicitly, and "Move" waits for that choice. The target is named
 *  beside "Move" at all times (`MoveTarget`); a preselected target that was shown and then changes or disappears (a
 *  refresh of the memberships) is never replaced silently: "Move" waits for an explicit choice. `code` is the code of a
 *  record that does not open here (`opens` false), for its repair. */
export function KasMove({
  opens,
  code = null,
  onMoved,
}: {
  readonly opens: boolean;
  readonly code?: string | null;
  readonly onMoved: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const failure = useFailure();
  const targets = useMoveTargets();
  const orgs = [...targets.team, ...targets.private];
  const [chosen, setChosen] = useState<string | null>(null);
  // the preselected organization the user was shown first; another one later (or none) needs an explicit choice
  const [shownAuto, setShownAuto] = useState<string | null>(null);
  const autoChanged = chosen === null && shownAuto !== null && targets.preselected !== shownAuto;
  // (recorded during the render, as `failed` below, and only while the move is shown: `opens`)
  if (opens && chosen === null && shownAuto === null && targets.preselected !== null) setShownAuto(targets.preselected);
  const [busy, setBusy] = useState(false);
  // a failed move with the organization it was tried for: its text and its rotation command belong to that organization
  const [failed, setFailed] = useState<{ readonly org: string; readonly code: string } | null>(null);
  // "no choice yet" takes the preselected organization; an explicit choice that is no target any more (the user lost
  // that role meanwhile) is never replaced by another organization: "Move" waits for a new choice, so the login never
  // goes to an organization the user did not choose
  const lost = chosen !== null && !orgs.includes(chosen);
  const org = chosen === null ? (autoChanged ? null : targets.preselected) : lost ? null : chosen;
  // the failure follows the target during the render (no effect): another target - chosen, or preselected after a
  // refresh of the memberships - ends it, so no committed render shows it or offers its command beside another
  // organization; a preselected organization that changed (`autoChanged`, the move waits for a choice) ends it alike;
  // without any target (the user lost the role it was tried with) its words stay, its command does not
  if (failed !== null && failed.org !== org && (org !== null || (autoChanged && orgs.length > 0))) setFailed(null);
  // the target of the newest render, for an answer that arrives after the target changed (`move`)
  const target = useRef(org);
  useEffect(() => {
    target.current = org;
  }, [org]);
  // a choice is shown unless the only target is the one team organization, nothing was chosen that is gone and the
  // preselected organization is the one shown before
  const choice = lost || autoChanged || !(orgs.length === 1 && targets.preselected !== null);
  const names = useOrgNames(orgs);
  const own = useMemo(() => new Set(targets.private), [targets]);
  const items = useMemo(
    () =>
      names.map(([item, name]): OrgItem => ({
        org: item,
        own: own.has(item),
        name,
        privateWord: t('orgs.private'),
        chosen: item === org,
        disabled: busy,
        choose: () => setChosen(item),
      })),
    // `orgs` is built from `targets` on every render
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [targets, names, own, org, busy, t],
  );
  // "Move" is enabled only with a target (`org` not null)
  const move = async (tried: string) => {
    setBusy(true);
    setFailed(null);
    try {
      await moveKasToOrg(app.tasks, tried);
      onMoved();
    } catch (error) {
      // a late answer for an organization that is no longer the target says nothing about another one chosen now
      if (target.current === tried || target.current === null) setFailed({ org: tried, code: requestErrorCode(error) });
    } finally {
      setBusy(false);
    }
  };
  const message = (found: string): string => {
    if (found === KAS_EXISTS) return t('credentials.list.kas.move-exists');
    if (found === 'version_conflict') return t('credentials.list.kas.move-conflict');
    return t('credentials.list.kas.move-failed', { reason: failure(found) });
  };
  return (
    <div className="flex flex-col gap-2" data-testid="credentials.item.kas.move-needed">
      <span role="note" className="text-sm font-semibold text-red-800" data-opens={opens}>
        {t(notice(opens, code, orgs.length > 0))}
      </span>
      {opens && orgs.length > 0 && autoChanged && (
        <p role="status" className="text-sm" data-testid="credentials.item.kas.move.changed">
          {t('credentials.list.kas.move.changed')}
        </p>
      )}
      {opens && orgs.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          {choice && (
            // the shared searchable choice (`Picker`): bounded however many organizations the user is an admin of
            <fieldset
              className="flex flex-col gap-1"
              data-testid="credentials.item.kas.move.org"
              data-chosen={org ?? ''}
            >
              <legend className="text-sm">{t('credentials.list.kas.move.org')}</legend>
              <Picker
                items={items}
                getKey={orgKey}
                text={orgText}
                Row={TargetRow}
                testId="credentials.item.kas.move.targets"
                label={t('credentials.orgkas.search')}
              />
            </fieldset>
          )}
          <button
            type="button"
            className={PRIMARY}
            disabled={busy || org === null}
            onClick={() => void move(org!)}
            aria-describedby={org === null ? undefined : 'kas-move-target'}
            data-testid="credentials.item.kas.move"
          >
            {t('credentials.list.kas.move')}
          </button>
          {org !== null && <MoveTarget org={org} own={own.has(org)} />}
        </div>
      )}
      {/* never beside another organization (`failed.org`, the target of this render or none); its rotation command only
          while the organization it was tried for is still the target */}
      {failed !== null && (org === null || failed.org === org) && (
        <p
          role="alert"
          className="text-sm text-red-800"
          data-testid="credentials.item.kas.move-failed"
          data-code={failed.code}
          data-org={failed.org}
        >
          {message(failed.code)}
        </p>
      )}
      {failed !== null && failed.org === org && <RotateCommand org={failed.org} code={failed.code} />}
    </div>
  );
}
