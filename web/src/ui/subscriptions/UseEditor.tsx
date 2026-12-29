// The use of an own subscription (KOR-69, ADR-090 section 3): "only measure" (the default) or "for sessions of"
// the organizations of the user (and, for a user with the platform role `operator`, the operator's pool). Saved as the
// sealed use of the record (`setSubscriptionUse`); nobody else's session uses the subscription otherwise. Only what the
// person changed is written: what another device set while the form was open stays, and the form shows it after a save.
// A subscription without a chosen use serves its owner's own sessions (`own`): the form says so and saves nothing before
// the person chooses "only measure" or a place it serves, which ends that for good (ADR-1882, amendment of 2026-12-28).
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { meOrgs } from '../../core/account/session';
import { type SubscriptionUse, setSubscriptionUse, UseChanged } from '../../core/credentials/subscriptions';
import { orgsOf, servesOwn } from '../../core/credentials/use';
import { isPlatformOperator } from '../../core/platform/admin';
import { orgEntry } from '../../core/store/slices/orgs';
import { ADMIN_PRIVATE_ACCESSES, featureOn } from '../../core/work/features';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useDirectory } from '../screens/tasks/hooks';
import { PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { useFocusReturn } from './focusReturn';
import { OrgChecks } from './OrgChecks';
import { failureCode, useRefusal } from './refusal';
import { useOrgNames } from './orgNames';
import { type Doubt, joined, NO_DOUBT, sinceRound, type UseStart, type Writes } from './writes';
import '../../core/i18n/lazy/subscription-login';

export function OrgName({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org, verified);
  return <>{directory.orgName ?? org.slice(0, 8)}</>;
}

/** What a release to an organization also does while the hub has `admin_private_accesses` on (ADR-1907): it serves
 *  the private organization of each admin of that organization as well. Nothing while the switch is off. */
export function AdminPrivateNote({ id }: { readonly id: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore((state) => featureOn(state.config.config, ADMIN_PRIVATE_ACCESSES), app.store);
  if (!on) return null;
  return (
    <p className="text-sm text-gray-700" data-testid={`${id}.admin-private`}>
      {t('subscription-login.orgs.admin-private')}
    </p>
  );
}

function PoolChoice({
  show,
  pool,
  onPool,
}: {
  readonly show: boolean;
  readonly pool: boolean;
  readonly onPool: () => void;
}) {
  const { t } = useI18n();
  // nothing to show while the editor is closed
  if (!show) return null;
  return (
    <label className="flex min-h-11 items-center gap-2">
      <input type="checkbox" checked={pool} onChange={onPool} data-testid="subuse.pool" />
      {t('subscription-login.use.pool')}
    </label>
  );
}

/** The own sessions as one of the choices: a use of the user's record that names the user itself (`servesOwn`), never
 *  an organization without a name. */
function OwnChoice({
  show,
  own,
  onOwn,
}: {
  readonly show: boolean;
  readonly own: boolean;
  readonly onOwn: () => void;
}) {
  const { t } = useI18n();
  if (!show) return null;
  return (
    <label className="flex min-h-11 items-center gap-2">
      <input type="checkbox" checked={own} onChange={onOwn} data-testid="subuse.own-sessions" />
      {t('subscription-login.use.own-sessions')}
    </label>
  );
}

function Choices({
  user,
  showPool,
  pool,
  onPool,
  orgs,
  chosen,
  onToggle,
}: {
  readonly user: string | null;
  readonly showPool: boolean;
  readonly pool: boolean;
  readonly onPool: () => void;
  /** What can be chosen: organizations, and the user itself where the own sessions are a choice. */
  readonly orgs: readonly string[];
  readonly chosen: readonly string[];
  readonly onToggle: (org: string) => void;
}) {
  return (
    <div className="ml-6 flex flex-col gap-1">
      <AdminPrivateNote id="subuse" />
      <OwnChoice
        show={servesOwn({ orgs }, user)}
        own={servesOwn({ orgs: chosen }, user)}
        onOwn={() => user !== null && onToggle(user)}
      />
      <PoolChoice show={showPool} pool={pool} onPool={onPool} />
      <OrgChecks id="subuse.org" orgs={orgsOf({ orgs }, user)} chosen={chosen} onToggle={onToggle} />
    </div>
  );
}

/** The use a save of `mine` counts as seen. An access is given or withdrawn only by a choice the person `touched` in the
 *  open form, or by "Only measure" when that is saved. Of a touched one it is the opposite of what the form shows, so it
 *  is written as shown, whatever the hub holds; of any other it is what the form shows, so it stays as the hub holds it:
 *  neither given again nor withdrawn. What is known to be in doubt has no part in this: it is never known in full. */
const assumed = (mine: SubscriptionUse, touched: Doubt): SubscriptionUse => ({
  pool: mine.pool !== touched.pool,
  orgs: [
    ...mine.orgs.filter((org) => !touched.orgs.includes(org)),
    ...touched.orgs.filter((org) => !mine.orgs.includes(org)),
  ],
});

/** Names the choices nobody knows the state of, and what becomes of them. */
function InDoubt({ user, doubt: { pool, orgs } }: { readonly user: string | null; readonly doubt: Doubt }) {
  const { t } = useI18n();
  const names = useOrgNames(orgsOf({ orgs }, user));
  if (!pool && orgs.length === 0) return null;
  const all = [
    ...(servesOwn({ orgs }, user) ? [t('subscription-login.use.own-sessions')] : []),
    ...(pool ? [t('subscription-login.use.pool')] : []),
    // never an ID as visible text (ADR-796 C9)
    ...names.map(([, name]) => (name === '' ? t('orgs.unnamed') : name)),
  ];
  return (
    <p role="status" className="text-sm [overflow-wrap:anywhere]" data-testid="subuse.doubt">
      {t('subscription-login.use.doubt', { names: all.join(', ') })}
    </p>
  );
}

export function UseEditor({
  id,
  from: { use, doubt: open, round: opened, outdated },
  own = false,
  writes,
}: {
  readonly id: string;
  /** The record on the screen says that the subscription serves its owner's own sessions: nobody chose its use yet. */
  readonly own?: boolean;
  /** The use the form opens with, and what of it is in doubt; a later one changes no choice the person sees or made. */
  readonly from: UseStart;
  /** The writes of the subscription: a save takes its turn among them, and one that failed after the form was closed is
   *  told there, as the form itself can say it no more. */
  readonly writes: Writes;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const profile = useStore((state) => state.me.profile, app.store);
  const platform = useStore((state) => (state.orgs.platform === null ? null : state.orgs.platform.state), app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  const operator = isPlatformOperator(platform, userId);
  // what the choices started from: "Only measure" withdraws these and what is in doubt (`setSubscriptionUse`)
  const [seen, setSeen] = useState(use);
  // the choices whose write had no answer when the form started, or got none for an own save: the hub may hold them
  const [left, setLeft] = useState(open);
  const [round, setRound] = useState(opened);
  // the save this form sent, while it runs: it leaves nothing in doubt before it ended
  const [sending, setSending] = useState<Doubt | null>(null);
  // with them what the other saves of the subscription do, also while this form is open; the choices stay as they are
  const saves = useSyncExternalStore(writes.subscribe, writes.useSaves);
  const doubt = joined(left, sinceRound(saves, round, sending));
  // the choices the person toggled in this form, also back again, and never what "Only measure" stands for: only these
  // are written, each as the form shows it
  const [touched, setTouched] = useState(NO_DOUBT);
  // an organization the user left, or the pool after losing the role, stays visible so it can be switched off, also while
  // it is only in doubt; one the person toggled stays once the doubt is over, as it is saved
  const mark = joined({ pool: seen.pool, orgs: seen.orgs }, doubt, touched);
  const orgs = [...new Set([...meOrgs(profile).map((item) => item.org_id), ...mark.orgs])];
  const showPool = operator || mark.pool;
  const [shared, setShared] = useState(use.pool || use.orgs.length > 0);
  // whether the person still has to choose: the form opened with a subscription of the own sessions
  const [unchosen, setUnchosen] = useState(own && !shared);
  // whether the own sessions surely use it now: any save of another form may have ended that, also "Only measure", which
  // leaves no choice in doubt
  const serving = own && saves.running.length === 0 && !outdated();
  const choose = (forOthers: boolean) => {
    setUnchosen(false);
    setShared(forOthers);
  };
  const [pool, setPool] = useState(use.pool);
  const [chosen, setChosen] = useState<readonly string[]>(use.orgs);
  // nobody loses the own sessions by a release without a place: that would be stored as "Only measure"
  // (`own` as the record on the screen says it, also when another save may have ended that)
  const undecided = unchosen || (own && shared && !pool && chosen.length === 0);
  const [state, setState] = useState<{ readonly kind: 'idle' | 'saving' | 'saved' } | { kind: 'error'; code: string }>({
    kind: 'idle',
  });
  const toggle = (org: string) => {
    setTouched((before) => joined(before, { pool: false, orgs: [org] }));
    setChosen((current) => (current.includes(org) ? current.filter((item) => item !== org) : [...current, org]));
  };
  const togglePool = () => {
    setTouched((before) => ({ ...before, pool: true }));
    setPool(!pool);
  };
  /** Starts the choices anew from what the record holds now. */
  const start = (now: SubscriptionUse) => {
    const next = writes.useStart(now);
    setSeen(now);
    setLeft(next.doubt);
    setRound(next.round);
    setTouched(NO_DOUBT);
    setShared(now.pool || now.orgs.length > 0);
    setPool(now.pool);
    setChosen(now.orgs);
  };
  // a write goes on when the form is closed; its failure is the card's to say then
  const shown = useRef(false);
  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);
  const holdFocus = useFocusReturn();
  const save = async () => {
    const returnFocus = holdFocus();
    setState({ kind: 'saving' });
    writes.start();
    const wanted = shared ? { pool, orgs: chosen } : null;
    // what "Only measure" withdraws: every release the form names, also what another form of the subscription sent just
    // now; it is refused for any other one the record holds (`UseChanged`)
    const named = joined({ pool: seen.pool, orgs: seen.orgs }, left, sinceRound(writes.useSaves(), round));
    const from = wanted === null ? named : assumed(wanted, touched);
    // a choice the person left alone is not written, so this save leaves nothing of it in doubt; an object of its own, by
    // which the save is known, also beside another one without a toggled choice
    const sent = wanted === null ? named : { ...touched };
    setSending(sent);
    try {
      start(await writes.chooseUse(app.tasks, sent, (context) => setSubscriptionUse(context, id, from, wanted)));
      setState({ kind: 'saved' });
      returnFocus();
    } catch (error) {
      if (shown.current) setState({ kind: 'error', code: failureCode(error) });
      else writes.failed('use', error);
      returnFocus();
      setSending(null);
      if (writes.leavesDoubt(error)) setLeft(joined(left, sent));
      // refused for what another device set meanwhile, which the list does not say yet
      if (error instanceof UseChanged) start(error.use);
      // too many with what another device added: the choices stay, and the form opens with the current use next time
      else if (failureCode(error) !== 'invalid_argument') return;
      writes.reload();
    }
  };
  return (
    // no choice changes while it is written
    <fieldset className="flex flex-col gap-1" disabled={state.kind === 'saving'} data-testid="subuse">
      <legend>{t('subscription-login.use.label')}</legend>
      {undecided && serving && (
        <p className="text-sm text-gray-700" data-testid="subuse.own">
          {t('subscription-login.use.own')}
        </p>
      )}
      {undecided && (
        <p className="text-sm text-gray-700" data-testid="subuse.place">
          {t('subscription-login.use.place')}
        </p>
      )}
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="radio"
          name={`subuse-${id}`}
          checked={!shared && !unchosen}
          onChange={() => choose(false)}
          data-testid="subuse.measure"
        />
        {t('subscription-login.use.measure')}
      </label>
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="radio"
          name={`subuse-${id}`}
          checked={shared}
          onChange={() => choose(true)}
          data-testid="subuse.shared"
        />
        {t('subscription-login.use.shared')}
      </label>
      {shared && (
        <Choices
          user={userId}
          showPool={showPool}
          pool={pool}
          onPool={togglePool}
          orgs={orgs}
          chosen={chosen}
          onToggle={toggle}
        />
      )}
      <InDoubt
        user={userId}
        doubt={{
          pool: doubt.pool && !touched.pool,
          orgs: doubt.orgs.filter((org) => !touched.orgs.includes(org)),
        }}
      />
      <button
        type="button"
        className={PRIMARY}
        disabled={undecided}
        onClick={() => void save()}
        data-testid="subuse.save"
      >
        {t('subscription-login.use.save')}
      </button>
      {state.kind === 'saved' && (
        <p role="status" data-testid="subuse.saved">
          {t('subscription-login.saved')}
        </p>
      )}
      {state.kind === 'error' && (
        <p role="alert" data-testid="subuse.failed" data-code={state.code}>
          {t('subscription-login.save-failed', { reason: reason(state.code, 'use') })}
        </p>
      )}
    </fieldset>
  );
}
