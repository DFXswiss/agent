// The organization's KAS login of the mail provider in the section "Credentials" (ADR-418 and ADR-1892 as amended on
// 2026-12-23, behind the hub's switch `org_kas`; `core/credentials/orgkas.ts`). For every organization the user is an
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
import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react';
import {
  deleteOrgKas,
  KAS_EXISTS,
  kasAdminOrgs,
  kasMoveTargets,
  type KasMoveTargets,
  loadOrgKas,
  privateOrgIds,
  moveKasToOrg,
  ORG_KEY_MISSING,
  ORG_READERS_UNKNOWN,
  type OrgKas,
  putOrgKas,
  revealOrgKas,
} from '../../../../core/credentials/orgkas';
import { isKasBody, KAS_LOGIN_MAX, KAS_PASSWORD_MAX } from '../../../../core/credentials/records';
import { formatNumber } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import { type Action, ActionGroup } from '../../../calm/ActionGroup';
import { CopyButton } from '../../../calm/CopyButton';
import { Disclosure } from '../../../calm/Disclosure';
import { COPIED_MS } from '../../../calm/NameWithId';
import { OVERVIEW_LIMIT } from '../../../calm/Overview';
import { TimeSentence } from '../../../calm/TimeSentence';
import { orgEntry } from '../../../../core/store/slices/orgs';
import { selectDirectory } from '../../../../core/tasks/directory';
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

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly found: OrgKas }
  | { readonly kind: 'error'; readonly code: string };

function KasForm({
  org,
  replace,
  onSaved,
  onClose,
}: {
  readonly org: string;
  readonly replace: boolean;
  readonly onSaved: () => void;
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
      await putOrgKas(app.tasks, org, body);
      setPassword('');
      onSaved();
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
  const [saved, setSaved] = useState(false);
  // the shared reveal (`hooks/useReveal`, as the vault's): hidden after `REVEAL_MS` and when the page is hidden
  const revealing = useReveal({ hideAfterMs: REVEAL_MS, whileVisible: true });
  const revealed = revealing.value;
  const revealFailure = revealing.failure;
  const [deleting, setDeleting] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteFailure, setDeleteFailure] = useState<string | null>(null);
  const reload = useCallback(() => setOwn((value) => value + 1), []);
  useEffect(() => {
    let current = true;
    loadOrgKas(app.tasks, org).then(
      (found) => current && setLoad({ kind: 'ready', found }),
      (error: unknown) => current && setLoad({ kind: 'error', code: requestErrorCode(error) }),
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
  const { hide, pending: revealPending } = revealing;
  useEffect(() => {
    if (revealed !== null || revealPending) hide();
    // only a change of the displayed record ends a reveal, not the reveal's own state
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shownKey]);
  const reveal = async () => {
    if (shown === null) return;
    // the hub records the reveal first (`revealOrgKas` returns the password only after its answer); the password reaches
    // the page only while this reveal is still the current one and the page is visible (`useReveal`); a stored record
    // other than the displayed one is `version_conflict`, and the card reads the record again
    const outcome = await revealing.reveal(async () => (await revealOrgKas(app.tasks, org, shown)).password);
    if (outcome === 'failed') reload();
  };
  const confirmDelete = async () => {
    setDeleteBusy(true);
    setDeleteFailure(null);
    try {
      await deleteOrgKas(app.tasks, org);
      setDeleting(false);
      setSaved(false);
      reload();
    } catch (error) {
      setDeleteFailure(requestErrorCode(error));
    } finally {
      setDeleteBusy(false);
    }
  };
  // "Store" without a login, "Replace" with one; both end a reveal first
  const edit: Action = {
    id: 'edit',
    label: found?.status === 'none' ? t('credentials.orgkas.set') : t('credentials.orgkas.replace'),
    testId: 'orgkas.edit',
    onSelect: () => {
      revealing.hide();
      setSaved(false);
      setEditing(true);
    },
  };
  const startDelete: Action = {
    id: 'delete',
    label: t('credentials.list.delete'),
    testId: 'orgkas.delete',
    onSelect: () => {
      revealing.hide();
      setDeleteFailure(null);
      setDeleting(true);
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
      onSelect: () => void reveal(),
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
      {load.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.load-failed" data-code={load.code}>
          {t('credentials.orgkas.load-failed', { reason: reason(load.code) })}
        </p>
      )}
      {found?.status === 'none' && <p data-testid="orgkas.none">{t('credentials.orgkas.none')}</p>}
      {found?.status === 'stored' && (
        <p data-testid="orgkas.stored">
          {/* the time of the last change as the kit's label: the exact local time on demand (ADR-796 C7) */}
          <TimeSentence
            text={(time) =>
              t('credentials.orgkas.stored', { login: found.login, version: String(found.version), time })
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
      {saved && (
        <p role="status" data-testid="orgkas.saved">
          {t('credentials.orgkas.saved')}
        </p>
      )}
      {revealed !== null && (
        <div className="flex flex-wrap items-center gap-2" data-testid="orgkas.revealed">
          <span className="text-sm text-gray-700">
            {t('credentials.orgkas.revealed', { seconds: formatNumber(REVEAL_MS / 1000, locale) })}
          </span>
          {/* a long password wraps instead of scrolling sideways (ADR-796 C12) */}
          <code className="break-all rounded bg-gray-100 px-2 py-1 font-mono text-sm" data-testid="orgkas.password">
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
          onSaved={() => {
            setEditing(false);
            setSaved(true);
            reload();
          }}
          onClose={() => setEditing(false)}
        />
      )}
      {deleting && (
        <Dialog
          title={t('credentials.orgkas.delete.title')}
          testId="orgkas.delete.dialog"
          busy={deleteBusy}
          onClose={() => setDeleting(false)}
        >
          <p>{t('credentials.orgkas.delete.body')}</p>
          {deleteFailure !== null && (
            <p role="alert" data-testid="orgkas.delete.failed" data-code={deleteFailure}>
              {t('credentials.delete.failed', { reason: reason(deleteFailure) })}
            </p>
          )}
          <DialogActions>
            <button
              type="button"
              className={BUTTON}
              onClick={() => setDeleting(false)}
              disabled={deleteBusy}
              data-testid="orgkas.delete.cancel"
            >
              {t('credentials.cancel')}
            </button>
            <button
              type="button"
              className="min-h-11 rounded bg-red-700 px-4 font-semibold text-white"
              onClick={() => void confirmDelete()}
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

/** An organization in a picker of this module (`Picker`): its ID, whether it is the user's private one, its name for
 *  the search (the directory's, empty while it is not known yet), and what choosing it does. */
interface OrgItem {
  readonly org: string;
  readonly own: boolean;
  readonly name: string;
  readonly chosen: boolean;
  readonly disabled: boolean;
  readonly choose: () => void;
}

/** The names of `orgs` as the store's directories hold them (`selectDirectory`), in their order, as a stable value. */
function useOrgNames(orgs: readonly string[]): readonly string[] {
  const { app } = useAppEnv();
  const joined = useStore(
    (state) => JSON.stringify(orgs.map((org) => selectDirectory(org)(state).orgName ?? '')),
    app.store,
  );
  return useMemo(() => JSON.parse(joined) as string[], [joined]);
}

const orgKey = (item: OrgItem): string => item.org;
const orgText = (item: OrgItem): string => item.name;

/** One organization of the further ones, opened by choosing it. */
function OrgChoiceRow({ item }: { readonly item: OrgItem }) {
  const label = useOrgLabel(item.org, item.own);
  return (
    <button
      type="button"
      className={BUTTON}
      aria-pressed={item.chosen}
      onClick={item.choose}
      data-testid={`orgkas.others.${item.org}`}
    >
      {label}
    </button>
  );
}

/** The KAS login of the organizations the user is an active admin of (module comment); nothing for anybody else and
 *  while the switch is off. A bounded overview (calm rules C2 and C3): the cards of the first `OVERVIEW_LIMIT`
 *  organizations, each read when shown; the further ones only through the shared searchable `Picker` behind a closed
 *  disclosure, and a card - with its read - only for the one chosen there. `round` reads the shown cards again (the
 *  section's refresh, `useFreshReload`, and a move of the user's own record). */
export function OrgKasLogins({ round, now }: { readonly round: number; readonly now: number }) {
  const { t, locale } = useI18n();
  const orgs = useKasOrgs();
  const own = useStore((state) => privateOrgIds(state).join(','), useAppEnv().app.store);
  const [opened, setOpened] = useState<string | null>(null);
  const shown = orgs.slice(0, OVERVIEW_LIMIT);
  const further = orgs.slice(OVERVIEW_LIMIT);
  const names = useOrgNames(further);
  const ownSet = useMemo(() => new Set(own.split(',')), [own]);
  const items = useMemo(
    () =>
      further.map((org, index): OrgItem => ({
        org,
        own: ownSet.has(org),
        name: names[index] ?? '',
        chosen: org === opened,
        disabled: false,
        choose: () => setOpened(org),
      })),
    [further, names, ownSet, opened],
  );
  if (orgs.length === 0) return null;
  const chosen = opened !== null && further.includes(opened) ? opened : null;
  return (
    <div className="flex flex-col gap-6" data-testid="orgkas">
      {shown.map((org) => (
        <OrgKasCard key={org} org={org} round={round} now={now} />
      ))}
      {further.length > 0 && (
        <Disclosure
          summary={t('credentials.orgkas.further', { count: formatNumber(further.length, locale) })}
          testId="orgkas.further"
        >
          <div className="flex flex-col gap-2">
            <Picker
              items={items}
              getKey={orgKey}
              text={orgText}
              Row={OrgChoiceRow}
              testId="orgkas.others"
              label={t('credentials.orgkas.search')}
            />
          </div>
        </Disclosure>
      )}
      {chosen !== null && <OrgKasCard key={chosen} org={chosen} round={round} now={now} />}
    </div>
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

/** The notice of an own KAS login from before: it must move; a record that does not open here cannot (the move opens it
 *  with the user's key), so it is deleted and an admin stores the organization's; without an organization to move it to,
 *  an admin of one moves it. */
const notice = (opens: boolean, admin: boolean): string =>
  !opens
    ? 'credentials.list.kas.unopened'
    : admin
      ? 'credentials.list.kas.move-needed'
      : 'credentials.list.kas.no-admin';

/** The notice and the move of the user's own KAS login from before (module comment), in its row of the list. The
 *  target follows the agent tool's rule (`kasMoveTargets`): the only team organization is preselected; among several,
 *  and for a private organization, the user chooses explicitly, and "Move" waits for that choice. */
export function KasMove({ opens, onMoved }: { readonly opens: boolean; readonly onMoved: () => void }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const failure = useFailure();
  const targets = useMoveTargets();
  const orgs = [...targets.team, ...targets.private];
  const [chosen, setChosen] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const org = chosen !== null && orgs.includes(chosen) ? chosen : targets.preselected;
  // a choice is shown unless the only target is the one team organization
  const choice = !(orgs.length === 1 && targets.preselected !== null);
  const names = useOrgNames(orgs);
  const own = useMemo(() => new Set(targets.private), [targets]);
  const items = useMemo(
    () =>
      orgs.map((item, index): OrgItem => ({
        org: item,
        own: own.has(item),
        name: names[index] ?? '',
        chosen: item === org,
        disabled: busy,
        choose: () => setChosen(item),
      })),
    // `orgs` is built from `targets` on every render
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [targets, names, own, org, busy],
  );
  // "Move" is enabled only with a target (`org` not null)
  const move = async (target: string) => {
    setBusy(true);
    setCode(null);
    try {
      await moveKasToOrg(app.tasks, target);
      onMoved();
    } catch (error) {
      setCode(requestErrorCode(error));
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
        {t(notice(opens, orgs.length > 0))}
      </span>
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
            data-testid="credentials.item.kas.move"
          >
            {t('credentials.list.kas.move')}
          </button>
        </div>
      )}
      {code !== null && (
        <p
          role="alert"
          className="text-sm text-red-800"
          data-testid="credentials.item.kas.move-failed"
          data-code={code}
        >
          {message(code)}
        </p>
      )}
      {org !== null && <RotateCommand org={org} code={code} />}
    </div>
  );
}
