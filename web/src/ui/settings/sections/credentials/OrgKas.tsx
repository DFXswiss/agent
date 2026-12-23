// The organization's KAS login of the mail provider in the section "Credentials" (ADR-418 and ADR-1892 as amended on
// 2026-12-23, behind the hub's switch `org_kas`; `core/credentials/orgkas.ts`). For every organization the user is an
// active admin of (`kasAdminOrgs`) one card: whether a login is stored (its login name and the time of its last change,
// never the password), "Store" or "Replace" (a form of login and password), "Reveal password" and "Delete" with a
// confirmation. Nobody but an active admin sees anything of it, and with the switch off nothing is shown.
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
import { isKasBody } from '../../../../core/credentials/records';
import { relativeTime } from '../../../../core/calm/time';
import { requestErrorCode } from '../../../../core/requests/client';
import { type Action, ActionGroup } from '../../../calm/ActionGroup';
import { CopyButton } from '../../../calm/CopyButton';
import { COPIED_MS } from '../../../calm/NameWithId';
import { orgEntry } from '../../../../core/store/slices/orgs';
import { useStore } from '../../../hooks/useStore';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useI18n } from '../../../i18n';
import { Dialog } from '../../../screens/members/Dialog';
import { DialogActions } from '../../../responsive/Sheet';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { BUTTON, PRIMARY } from './DevicePicker';
import '../../../../core/i18n/lazy/credentials';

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

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly found: OrgKas }
  | { readonly kind: 'error'; readonly code: string };

/** A reveal of the password: `pending` while the hub records it, then the password on the page. */
interface Reveal {
  readonly password: string | null;
  readonly pending: boolean;
  /** Starts a reveal; its token is valid until the next `start` or `hide`. */
  readonly start: () => number;
  /** Shows the answer of the reveal `token` - only while it is still the current one and the page is visible. */
  readonly show: (token: number, password: string) => boolean;
  /** Whether `token` is the current reveal (an answer of an older one is dropped, also its failure). */
  readonly current: (token: number) => boolean;
  /** Hides the password and cancels a pending reveal. */
  readonly hide: () => void;
}

const visible = (): boolean => document.visibilityState !== 'hidden';

/** A reveal from its request on (`Reveal`): every reveal has a generation, and hiding the page, leaving it (unmount),
 *  "Hide", "Replace" and "Delete" end the current one, so a late answer shows nothing; a shown password is hidden after
 *  `REVEAL_MS`. */
function useReveal(): Reveal {
  const generation = useRef(0);
  const [password, setPassword] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const hide = useCallback(() => {
    generation.current += 1;
    setPassword(null);
    setPending(false);
  }, []);
  useEffect(() => {
    const changed = () => {
      if (!visible()) hide();
    };
    document.addEventListener('visibilitychange', changed);
    return () => {
      document.removeEventListener('visibilitychange', changed);
      // leaving the page ends a pending reveal: its answer finds no current generation
      generation.current += 1;
    };
  }, [hide]);
  useEffect(() => {
    if (password === null) return;
    const timer = setTimeout(hide, REVEAL_MS);
    return () => clearTimeout(timer);
  }, [password, hide]);
  const start = useCallback(() => {
    generation.current += 1;
    setPassword(null);
    setPending(true);
    return generation.current;
  }, []);
  const current = useCallback((token: number) => token === generation.current, []);
  const show = useCallback(
    (token: number, found: string) => {
      if (token !== generation.current) return false;
      if (!visible()) {
        hide();
        return false;
      }
      setPending(false);
      setPassword(found);
      return true;
    },
    [hide],
  );
  return { password, pending, start, show, current, hide };
}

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
  const { t } = useI18n();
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
          {t('credentials.orgkas.invalid')}
        </p>
      )}
      {typeof status === 'object' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.form.failed" data-code={status.code}>
          {t('credentials.orgkas.save-failed', { reason: failure(status.code) })}
        </p>
      )}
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
  const revealing = useReveal();
  const revealed = revealing.password;
  const [revealFailure, setRevealFailure] = useState<string | null>(null);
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
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const reveal = async () => {
    const token = revealing.start();
    setRevealFailure(null);
    try {
      // the hub records the reveal first; the password reaches the page only after its answer, and only while this
      // reveal is still the current one and the page is visible (`useReveal`)
      const opened = await revealOrgKas(app.tasks, org);
      revealing.show(token, opened.password);
    } catch (error) {
      if (!revealing.current(token)) return;
      revealing.hide();
      setRevealFailure(requestErrorCode(error));
      reload();
    }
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
  const found = load.kind === 'ready' ? load.found : null;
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
  const time = (at: string) => relativeTime(Date.parse(at), { locale, timeZone, now });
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
      <p className="text-sm text-gray-600">{t('credentials.orgkas.intro')}</p>
      {load.kind === 'loading' && <p data-testid="orgkas.loading">{t('credentials.orgkas.loading')}</p>}
      {load.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.load-failed" data-code={load.code}>
          {t('credentials.orgkas.load-failed', { reason: reason(load.code) })}
        </p>
      )}
      {found?.status === 'none' && <p data-testid="orgkas.none">{t('credentials.orgkas.none')}</p>}
      {found?.status === 'stored' && (
        <p data-testid="orgkas.stored">
          {t('credentials.orgkas.stored', {
            login: found.login,
            version: String(found.version),
            time: time(found.updatedAt),
          })}
        </p>
      )}
      {found?.status === 'unverifiable' && (
        <p role="alert" className="text-sm text-red-800" data-testid="orgkas.unverifiable" data-code={found.code}>
          {t('credentials.orgkas.unverifiable', { reason: reason(found.code) })}
        </p>
      )}
      {saved && (
        <p role="status" data-testid="orgkas.saved">
          {t('credentials.orgkas.saved')}
        </p>
      )}
      {revealed !== null && (
        <div className="flex flex-wrap items-center gap-2" data-testid="orgkas.revealed">
          <span className="text-sm text-gray-700">{t('credentials.orgkas.revealed')}</span>
          <code className="rounded bg-gray-100 px-2 py-1 font-mono text-sm" data-testid="orgkas.password">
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

/** The KAS login of every organization the user is an active admin of (module comment); nothing for anybody else and
 *  while the switch is off. `round` reads them again (after a move of the user's own record). */
export function OrgKasLogins({ round, now }: { readonly round: number; readonly now: number }) {
  const orgs = useKasOrgs();
  if (orgs.length === 0) return null;
  return (
    <div className="flex flex-col gap-6" data-testid="orgkas">
      {orgs.map((org) => (
        <OrgKasCard key={org} org={org} round={round} now={now} />
      ))}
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

/** An organization of the choice of the move (an option holds text only). */
function OrgOption({ org, own }: { readonly org: string; readonly own: boolean }) {
  return <option value={org}>{useOrgLabel(org, own)}</option>;
}

/** Where the user's own KAS login may move (`kasMoveTargets`), as a stable value. */
function useMoveTargets(): KasMoveTargets {
  const { app } = useAppEnv();
  const joined = useStore((state) => JSON.stringify(kasMoveTargets(state)), app.store);
  return useMemo(() => JSON.parse(joined) as KasMoveTargets, [joined]);
}

/** The notice and the move of the user's own KAS login from before (module comment), in its row of the list. The
 *  target follows the agent tool's rule (`kasMoveTargets`): the only team organization is preselected; among several,
 *  and for a private organization, the user chooses explicitly, and "Move" waits for that choice. */
export function KasMove({ onMoved }: { readonly onMoved: () => void }) {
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
      <span role="note" className="text-sm font-semibold text-red-800">
        {t(orgs.length === 0 ? 'credentials.list.kas.no-admin' : 'credentials.list.kas.move-needed')}
      </span>
      {orgs.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          {choice && (
            <label className="flex items-center gap-2 text-sm">
              {t('credentials.list.kas.move.org')}
              <select
                className="min-h-11 rounded border border-gray-300 px-2"
                value={org ?? ''}
                onChange={(event) => setChosen(event.target.value === '' ? null : event.target.value)}
                disabled={busy}
                data-testid="credentials.item.kas.move.org"
              >
                {targets.preselected === null && <option value="">{t('credentials.list.kas.move.choose')}</option>}
                {targets.team.map((item) => (
                  <OrgOption key={item} org={item} own={false} />
                ))}
                {targets.private.map((item) => (
                  <OrgOption key={item} org={item} own />
                ))}
              </select>
            </label>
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
    </div>
  );
}
