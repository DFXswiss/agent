// One subscription of either provider with its actions (KOR-69, ADR-090, PR-3381), one row of "Manage subscriptions"
// (calm pages, ADR-796): one line with its name and address, its state in one word with a tone and its use in one word;
// the long explanation of the state, when the login ends, the note and the own mailbox are a detail that is closed until asked for and opens
// below that line. The actions are one group (`ActionGroup`): one primary action – "Log in now" for a subscription that
// needs a login –, the harmless ones in the quiet menu (log in again, label and note, use, mailbox) and the destructive
// ones in its separated last group (log out, remove; remove asks for confirmation as before). The own subscription of
// the own sessions (one per provider) links to "Model access"; it is changed here like every other one. No token
// is ever shown.
// KOR-73 (ADR-100 section 1): its own mailbox (address shown, set, removed, checked); a subscription with one a
// device can sign in with logs in automatically from it (`logsInByMailbox`). Every form opens below the row and
// works as before. One whose newest measurement failed says why below its line. ADR-1882 as amended on 2026-12-25 and
// 2026-12-27: the same card is every subscription
// of an organization (`item.owned`, `core/subscriptions/orgmanage.ts`) as its active admin manages it: no "Use" (its use
// mirror says whom it serves, by default its organization; an admin changes it with the agent tool) and "Move back to
// me"; an own one offers "Move to an organization" to an admin of one (`MoveSubscription.tsx`). Every card names its
// provider beside the state. The own subscription of the own sessions has the same actions, whichever its provider
// (ADR-1882 amendment of 2026-12-29).
import { type FormEvent, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  type Labels,
  logsInByMailbox,
  type Program,
  removeSubscription,
  type Subscription,
  type SubscriptionStatus,
} from '../../core/credentials/subscriptions';
import { isLabel } from '../../core/requests/bodies';
import { needsLogin, kindOfUse } from '../../core/subscriptions/manage-view';
import { labelManaged, logoutManaged, revokeUrl } from '../../core/subscriptions/orgmanage';
import { loginPath, providerName, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { type Action, ActionGroup } from '../calm/ActionGroup';
import { Disclosure } from '../calm/Disclosure';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { useFocusReturn } from './focusReturn';
import { MoveBack, MoveToOrg } from './MoveSubscription';
import { useAdminOrgs } from './orgNames';
import { useRefusal } from './refusal';
import { SubscriptionLogin } from './SubscriptionLogin';
import { SubscriptionMailbox } from './SubscriptionMailbox';
import { useTexts } from './texts';
import { UseEditor } from './UseEditor';
import { type Failure, isOpened, rest, useWrites, type Writes } from './writes';
import '../../core/i18n/lazy/subscription-login';

type Open = 'none' | 'login' | 'edit' | 'use' | 'mailbox' | 'move' | 'remove';

/** What failed and why, so a late failure below a form opened after it says which write it was. */
function CardFailure({ code, what }: Pick<Failure, 'code' | 'what'>) {
  const { t } = useI18n();
  const reason = useRefusal()(code, what);
  const text = () => {
    if (typeof what === 'string') return t(`subscription-login.${what}-failed`, { reason });
    const labels = [
      ...(what.name === undefined ? [] : [t('subscription-login.save-failed.name', { value: what.name })]),
      ...(what.note === undefined
        ? []
        : [
            what.note === ''
              ? t('subscription-login.save-failed.no-note')
              : t('subscription-login.save-failed.note', { value: what.note }),
          ]),
    ];
    return t('subscription-login.save-failed.of', { what: labels.join(', '), reason });
  };
  return (
    <p role="alert" className="[overflow-wrap:anywhere]" data-testid="subcard.failed" data-code={code}>
      {text()}
    </p>
  );
}

/** Whether the card of the subscription `id` has an open form now. */
export type OnOpen = (id: string, open: boolean) => void;

/** The tone of a state's word. */
export const STATUS_TONE: Readonly<Record<SubscriptionStatus, Tone>> = {
  logged_in: 'good',
  not_logged_in: 'warn',
  login_needed: 'bad',
  unverifiable: 'bad',
  unchecked: 'neutral',
};

/** A managed subscription as a row of the one naming rule (`subscriptionNames`): an own record that does not verify
 *  and one not checked yet whose address nobody read are named by their ID, every other one by the address its record
 *  names (else the one stored for it). */
export function cardRow(item: Subscription): SubscriptionRow {
  const own = item.owned === undefined;
  const broken = item.status === 'unverifiable';
  // one that opened and whose need alone is not known keeps its name and its address
  const unchecked = item.status === 'unchecked' && item.needCode === undefined;
  return {
    key: item.id,
    // empty when it is not known: no name and no login page of a provider is guessed from it
    provider: item.provider ?? '',
    source: 'record',
    // the primary one of an organization is nobody's "own sessions"
    primary: own && item.primary,
    name: item.name,
    note: item.note,
    email: item.email,
    status: broken ? 'unverifiable' : 'measured',
    code: broken ? item.code : unchecked ? 'unchecked' : null,
    use: own && item.primary && item.use === null ? 'own' : item.use,
    reading: null,
    changedAt: null,
    need: null,
    mailbox: logsInByMailbox(item),
  };
}

/** The login of the card's subscription, of either provider: by its ID, so the device fills that record and keeps what
 *  it holds, but an own primary one of the second provider and an organization's that holds nothing to keep by the
 *  plain login (`agent_platform.subscriptions.login`): the form of `program.login` every device takes. `claude.login`
 *  names the ID, because without it the login is another one, which no device renews. */
function CardLogin({
  item,
  provider,
  writes,
  onDone,
  onClose,
}: {
  readonly item: Subscription;
  readonly provider: Program;
  readonly writes: Writes;
  readonly onDone: () => void;
  readonly onClose: () => void;
}) {
  // nothing to keep only when that is sure: a save may have stored something the record on the screen does not say yet
  const plain = item.provider === 'openai' && item.primary && (item.owned === undefined || writes.holdsNothing(item));
  const input = {
    program: provider,
    subscriptionId: item.id,
    mode: 'manual' as const,
    stored: true,
    ownMailbox: logsInByMailbox(item),
    ...(plain && { plain }),
  };
  return (
    <SubscriptionLogin
      input={input}
      {...(item.owned !== undefined && { org: item.owned.org })}
      onDone={onDone}
      onClose={onClose}
    />
  );
}

/** The move of the card's subscription: an own one to an organization, an organization's back to the user. */
function CardMove({
  item,
  provider,
  onMoved,
  onClose,
}: {
  readonly item: Subscription;
  readonly provider: Program;
  readonly onMoved: () => void;
  readonly onClose: () => void;
}) {
  const { id, primary, owned } = item;
  if (owned === undefined) return <MoveToOrg target={{ id, provider, primary }} onMoved={onMoved} onClose={onClose} />;
  return <MoveBack org={owned.org} target={{ id, provider }} onMoved={onMoved} onClose={onClose} />;
}

export function SubscriptionCard({
  item,
  onChanged,
  onMoved = onChanged,
  onOpen,
}: {
  readonly item: Subscription;
  readonly onChanged: () => void;
  /** After a move, which changes the own list and the organization's (default `onChanged`). */
  readonly onMoved?: () => void;
  /** Told when a form of the card opens and when it closes, for a list that keeps an open card. */
  readonly onOpen?: OnOpen;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const names = useTexts();
  const reason = useReason();
  const user = useStore((state) => state.me.userId, app.store);
  const adminOf = useAdminOrgs();
  const { id, owned } = item;
  // the writes go on and are told when a search or another page has taken this card away
  const { writes, failures } = useWrites(id, owned?.org);
  useEffect(() => writes.show(item), [writes, item]);
  const [open, setOpen] = useState<Open>('none');
  const busy = open !== 'none';
  useEffect(() => {
    if (!busy || onOpen === undefined) return undefined;
    onOpen(id, true);
    return () => onOpen(id, false);
  }, [busy, id, onOpen]);
  // what the edit form opened with, and the fields the person typed in: only such a one is written, never one that the
  // record holds in another form below the open one
  const [from, setFrom] = useState(() => writes.startLabels(item));
  const [typed, setTyped] = useState<Partial<Labels>>({});
  const { name, note } = { ...from.values, ...typed };
  const type = (label: Partial<Labels>) => setTyped((before) => ({ ...before, ...label }));
  // the edit forms are counted: a save goes on when its form is closed, and then changes none opened after it
  const [form, setForm] = useState(0);
  const lastForm = useRef(form);
  useEffect(() => {
    lastForm.current = form;
  }, [form]);
  // a record that does not open (or is not checked yet) offers no change; one not checked yet offers nothing at all -
  // unless it opened and only what it needs is not known (`needCode`)
  // the marked record serves the own sessions, unless it says a use that leaves them out (`Subscription.use`)
  const ownSessions = owned === undefined && item.primary && item.use === null;
  const changeable = isOpened(item);
  // every own subscription that opened has a use to choose, the one of the own sessions too
  const usable = changeable && (ownSessions || item.use !== null);
  // the record as it last opened: a read that fails below the open form "Use" leaves the form and what the person chose
  // there, also below a subscription of the own sessions, which had no use to read before its first save
  const [lastRead, setLastRead] = useState(item);
  if (item !== lastRead && isOpened(item)) setLastRead(item);
  // the mark of the own sessions counts as the use that names them, as a save writes it (`setSubscriptionUse`)
  const servesMark = owned === undefined && lastRead.primary && lastRead.use === null;
  const marked = servesMark && user !== null ? { pool: false, orgs: [user] } : null;
  const edit = () => {
    setForm(form + 1);
    setFrom(writes.startLabels(item));
    setTyped({});
    setOpen('edit');
  };
  const [revoke, setRevoke] = useState(false);
  // what got no answer and reached the hub all the same, as a record read after it shows, did not fail; after a logout the
  // token is still to be revoked at the provider
  const told = failures.map((failure) => rest(failure, item));
  if (!revoke && failures.some(({ what }, index) => what === 'logout' && told[index] === null)) setRevoke(true);
  const run = async (what: Failure['what'], work: () => Promise<void>, after: () => void = () => setOpen('none')) => {
    writes.start();
    try {
      await work();
      after();
    } catch (error) {
      writes.failed(what, error);
    }
  };
  // the form whose save runs or waits for its turn: it closes with that save, so nothing is typed there meanwhile, and
  // it sends no second one
  const [saving, setSaving] = useState<number | null>(null);
  const holdFocus = useFocusReturn();
  const saveLabels = (event: FormEvent) => {
    event.preventDefault();
    const labels = writes.changes(from, typed);
    if (Object.keys(labels).length === 0) {
      // nothing is written, so what failed before is still to say
      setOpen('none');
      writes.reload();
      return;
    }
    const returnFocus = holdFocus();
    const shown = () => lastForm.current === form;
    setSaving(form);
    writes.start();
    writes
      // one write, so either both are stored or neither
      .saveLabels(app.tasks, labels, (context) => labelManaged(context, item, labels))
      .then(
        // closes its own form alone, neither a later one nor another form opened meanwhile
        () => shown() && setOpen((now) => (now === 'edit' ? 'none' : now)),
        returnFocus,
      )
      .finally(() => setSaving((now) => (now === form ? null : now)));
  };
  // a new name has to be one; one nobody changed stays as it is, also none (the subscription is titled by its address)
  const named = writes.changes(from, typed).name === undefined || isLabel(name.trim(), 64);
  // the one name of a subscription (`subscriptionNames`, owner order of 2026-12-23): its address; its own name or "own
  // sessions" is the second line
  const row = cardRow(item);
  const title = names.title(row);
  const detail = names.detail(row);
  const removable = item.status === 'unverifiable';
  const asksLogin = needsLogin(item.status);
  const use = owned === undefined ? kindOfUse(item, user) : null;
  // "logged in" and "not logged in" say everything in their word; the other states have a sentence of explanation
  const explained = item.status !== 'logged_in' && item.status !== 'not_logged_in';
  const action = (id: string, label: string, onSelect: () => void = () => setOpen(id as Open)): Action => ({
    id,
    label,
    onSelect,
    testId: `subcard.${id === 'mailbox' ? 'mailbox.open' : id}`,
  });
  const login = action('login', t(asksLogin ? 'subscription-login.login-now' : 'subscription-login.login-again'));
  const chooseUse = action('use', t('subscription-login.use.open'));
  const remove = action('remove', t('subscription-login.remove'));
  const logout = action(
    'logout',
    t('subscription-login.logout'),
    () =>
      void run(
        'logout',
        () => writes.atOnce(app.tasks, (context) => logoutManaged(context, item)),
        () => setRevoke(true),
      ),
  );
  return (
    <article className="flex min-w-0 flex-col gap-1" data-testid={`subcard.${item.id}`} data-status={item.status}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <div className="flex min-w-0 flex-1 basis-44 flex-col">
          {/* the address its own record names (also through an expired login), never the address of another record
              (`shownEmail`) */}
          <h3 className="font-semibold [overflow-wrap:anywhere]" data-testid="subcard.title">
            {title}
          </h3>
          {detail !== null && (
            <span className="text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="subcard.detail">
              {detail}
            </span>
          )}
        </div>
        <span data-testid="subcard.status" data-status={item.status}>
          <StateLabel
            label={t(`subscription-login.state.${item.status}`)}
            tone={STATUS_TONE[item.status]}
            code={item.status}
            testId="subcard.state"
          />
        </span>
        <span className="text-sm text-gray-700" data-testid="subcard.program" data-program={item.provider ?? ''}>
          {item.provider === null ? t('subscription-login.org.provider.unknown') : providerName(item.provider)}
        </span>
        {use !== null && (
          <span className="text-sm text-gray-700" data-testid="subcard.use-kind" data-use={use}>
            {t(`subscription-login.use.kind.${use}`)}
          </span>
        )}
        {(explained || item.note !== null || item.mailbox !== null || item.loginEndsAt !== undefined) && (
          // the row stays one line high: the detail opens on a line of its own below the row
          <Disclosure summary={t('subscription-login.details')} inline testId="subcard.details">
            <div className="flex min-w-0 flex-col gap-1 text-sm">
              {explained && <p data-testid="subcard.status.long">{t(`subscription-login.status.${item.status}`)}</p>}
              {item.status === 'unverifiable' && (
                // the code and the error catalog's text of it (ADR-082 §9.14): for `author_not_writer` it names the
                // repair
                <p className="text-red-800" data-testid="subcard.unverifiable" data-code={item.code}>
                  {reason(String(item.code))} ({item.code}): {error(String(item.code)).body}{' '}
                  {error(String(item.code)).action}
                </p>
              )}
              {item.loginEndsAt !== undefined && (
                <p data-testid="subcard.login-ends">
                  {t('subscription-login.ends', { at: names.clock(item.loginEndsAt) })}
                </p>
              )}
              {item.note !== null && (
                <p className="text-gray-700 [overflow-wrap:anywhere]" data-testid="subcard.note.text">
                  {item.note}
                </p>
              )}
              {item.mailbox !== null && (
                <p className="[overflow-wrap:anywhere]" data-testid="subcard.mailbox">
                  {t('subscription-login.mailbox.of', { email: item.mailbox })}
                </p>
              )}
            </div>
          </Disclosure>
        )}
        {owned === undefined && item.primary && (
          <Link
            className="ml-auto inline-flex min-h-11 items-center text-blue-700 underline"
            to={loginPath(row)}
            data-testid="subcard.access"
          >
            {t('shell.page.access')}
          </Link>
        )}
        {open === 'none' && (changeable || removable) && (
          // at the end of the row, also where the row breaks: the actions of every subscription stand in one column
          <span className={`${owned === undefined && item.primary ? '' : 'ml-auto '}flex min-w-0`}>
            <ActionGroup
              // the one action a subscription that needs a login asks for; every other action is in the menu
              {...(changeable && asksLogin && { primary: login })}
              more={
                changeable
                  ? [
                      ...(asksLogin ? [] : [login]),
                      action('edit', t('subscription-login.edit'), edit),
                      // an organization's subscription serves its own sessions
                      ...(usable ? [chooseUse] : []),
                      action('mailbox', t('subscription-login.mailbox')),
                      ...(owned !== undefined
                        ? [action('move', t('subscription-login.move.back'))]
                        : adminOf.length > 0
                          ? [action('move', t('subscription-login.move.to-org'))]
                          : []),
                    ]
                  : []
              }
              // apart, at the end of the menu: what signs out or removes
              destructive={changeable && item.status !== 'not_logged_in' ? [logout, remove] : [remove]}
              label={t('subscription-login.actions', { name: title })}
              testId="subcard.actions"
            />
          </span>
        )}
      </div>
      {item.failure !== null && item.status !== 'unverifiable' && item.status !== 'unchecked' && (
        <p className="text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="subcard.failure">
          {names.failureText(item.failure)}
        </p>
      )}
      {owned !== undefined && owned.sameAs !== null && (
        <p className="text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="subcard.same-account">
          {t('subscription-login.org.same-account-listed', { title: owned.sameAs })}
        </p>
      )}
      {revoke && item.provider !== null && (
        <p role="status" className="[overflow-wrap:anywhere]" data-testid="subcard.revoke">
          {t('subscription-login.revoke')}{' '}
          <a href={revokeUrl(item.provider)} target="_blank" rel="noopener noreferrer">
            {revokeUrl(item.provider)}
          </a>
        </p>
      )}
      {open === 'login' && item.provider !== null && (
        <CardLogin
          item={item}
          provider={item.provider}
          writes={writes}
          onDone={() => {
            setOpen('none');
            onChanged();
          }}
          onClose={() => setOpen('none')}
        />
      )}
      {open === 'edit' && (
        <form className="flex flex-col gap-2" onSubmit={saveLabels} data-testid="subcard.labels">
          <label htmlFor={`subname-${item.id}`}>{t('subscription-login.name')}</label>
          <input
            id={`subname-${item.id}`}
            maxLength={64}
            className="min-h-11 rounded border border-gray-400 px-4"
            value={name}
            disabled={saving === form}
            onChange={(event) => type({ name: event.target.value })}
            data-testid="subcard.name"
          />
          <label htmlFor={`subnote-${item.id}`}>{t('subscription-login.note')}</label>
          <input
            id={`subnote-${item.id}`}
            maxLength={500}
            className="min-h-11 rounded border border-gray-400 px-4"
            value={note}
            disabled={saving === form}
            onChange={(event) => type({ note: event.target.value })}
            data-testid="subcard.note"
          />
          <button type="submit" className={PRIMARY} disabled={!named || saving === form} data-testid="subcard.save">
            {t('subscription-login.save')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.cancel">
            {t('subscription-login.cancel')}
          </button>
        </form>
      )}
      {open === 'use' && (
        <>
          <UseEditor
            id={item.id}
            from={writes.useNow(marked ?? lastRead.use ?? { pool: false, orgs: [] }, lastRead.readAt ?? 0)}
            own={ownSessions}
            writes={writes}
          />
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.use.close">
            {t('subscription-login.close')}
          </button>
        </>
      )}
      {open === 'mailbox' && item.provider !== null && (
        <SubscriptionMailbox
          id={item.id}
          email={item.mailbox}
          checked={logsInByMailbox(item)}
          program={item.provider}
          {...(owned !== undefined && { org: owned.org })}
          writes={writes}
          onClose={() => setOpen('none')}
        />
      )}
      {open === 'move' && item.provider !== null && (
        <CardMove
          item={item}
          provider={item.provider}
          onMoved={() => {
            setOpen('none');
            onMoved();
          }}
          onClose={() => setOpen('none')}
        />
      )}
      {open === 'remove' && (
        <div className="flex flex-col gap-2" role="alertdialog" data-testid="subcard.confirm">
          <p>
            {t(owned === undefined ? 'subscription-login.remove.confirm' : 'subscription-login.org.remove.confirm')}
          </p>
          <button
            type="button"
            className={PRIMARY}
            onClick={() =>
              void run('remove', () =>
                writes.atOnce(app.tasks, (context) =>
                  removeSubscription(context, item.id, owned === undefined && item.provider === 'openai'),
                ),
              )
            }
            data-testid="subcard.remove.yes"
          >
            {t('subscription-login.remove')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.remove.no">
            {t('subscription-login.cancel')}
          </button>
        </div>
      )}
      {told.map((failure, index) => failure !== null && <CardFailure key={index} {...failure} />)}
    </article>
  );
}
