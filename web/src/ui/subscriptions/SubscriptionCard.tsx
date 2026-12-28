// One subscription of either provider with its actions (KOR-69, ADR-090, PR-3381), one row of "Manage subscriptions"
// (calm pages, ADR-796): one line with its name and address, its state in one word with a tone and its use in one word;
// the long explanation of the state, the note and the own mailbox are a detail that is closed until asked for and opens
// below that line. The actions are one group (`ActionGroup`): one primary action – "Log in now" for a subscription that
// needs a login –, the harmless ones in the quiet menu (log in again, label and note, use, mailbox) and the destructive
// ones in its separated last group (log out, remove; remove asks for confirmation as before). The own subscription of
// the own sessions (one per provider) links to "Model access", where it is logged in; the first provider's is changed
// there only. No token is ever shown.
// KOR-73 (ADR-100 section 1): its own mailbox (address shown, set, removed, checked); a subscription with one logs in
// automatically from it. Every form opens below the row and works as before. One whose newest measurement
// failed says why below its line. ADR-1882 as amended on 2026-12-25 and 2026-12-27: the same card is every subscription
// of an organization (`item.owned`, `core/subscriptions/orgmanage.ts`) as its active admin manages it: no use (an
// organization's subscription serves its own sessions) and "Move back to me"; an own one offers "Move to an
// organization" to an admin of one (`MoveSubscription.tsx`). Every card names its provider beside the state; a mailbox
// is the first provider's only until #3379 builds the second one's automatic login.
import { type FormEvent, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  type Program,
  removeSubscription,
  type Subscription,
  type SubscriptionStatus,
} from '../../core/credentials/subscriptions';
import { isLabel } from '../../core/requests/bodies';
import { needsLogin, kindOfUse } from '../../core/subscriptions/manage-view';
import { logoutManaged, noteManaged, renameManaged, revokeUrl } from '../../core/subscriptions/orgmanage';
import { loginPath, providerName, startLoginPath, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { type Action, ActionGroup } from '../calm/ActionGroup';
import { Disclosure } from '../calm/Disclosure';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { MoveBack, MoveToOrg } from './MoveSubscription';
import { useAdminOrgs } from './orgNames';
import { OrgProgramLogin } from './OrgProgramLogin';
import { failureCode, useRefusal } from './refusal';
import { SubscriptionLogin } from './SubscriptionLogin';
import { type MailboxWrite, SubscriptionMailbox } from './SubscriptionMailbox';
import { useTexts } from './texts';
import { UseEditor } from './UseEditor';
import '../../core/i18n/lazy/subscription-login';

type Open = 'none' | 'login' | 'edit' | 'use' | 'mailbox' | 'move' | 'remove';

/** What the form "Name and note" edits, '' for none. */
interface Labels {
  readonly name: string;
  readonly note: string;
}

/** Whether the person changed a field that opened with `seen`: a stored value nobody touched is never written again,
 *  also one with spaces around it, and neither is a change that is stored as `seen` (it is stored trimmed). */
const edited = (value: string, seen: string): boolean => value !== seen && value.trim() !== seen;

/** A write of the card that failed: `what` was to be done, of a save the labels that are not stored; one of the mailbox
 *  only when its form was closed before (`SubscriptionMailbox`). */
interface Failure {
  readonly code: string;
  readonly what: 'logout' | 'remove' | MailboxWrite | Partial<Labels>;
}

/** What failed and why, so a late failure below a form opened after it says which write it was. */
function CardFailure({ code, what }: Failure) {
  const { t } = useI18n();
  const reason = useRefusal()(code);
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

/** Whether the subscription `id` has an open form now. */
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
    use: own && item.primary ? 'own' : item.use,
    reading: null,
    changedAt: null,
    need: null,
    mailbox: item.mailbox !== null,
  };
}

/** The login of the card's subscription: of the second provider the one with a code (`OrgProgramLogin`) - an own one
 *  and an organization's primary one without a name and a note by the plain login every device takes, any other one by
 *  its ID, so the device keeps what the record holds (`agent_platform.subscriptions._login_program`) -, else the first
 *  one's. */
function CardLogin({
  item,
  onDone,
  onClose,
}: {
  readonly item: Subscription;
  readonly onDone: () => void;
  readonly onClose: () => void;
}) {
  if (item.provider === 'openai') {
    const plain = item.primary && item.name === null && item.note === null;
    const target =
      item.owned === undefined ? null : { org: item.owned.org, ...(!plain && { subscriptionId: item.id }) };
    return <OrgProgramLogin target={target} onDone={onDone} onClose={onClose} />;
  }
  const input = { subscriptionId: item.id, mode: 'manual' as const, ownMailbox: item.mailbox !== null };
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
  const adminOf = useAdminOrgs();
  const { id, owned } = item;
  const [open, setOpen] = useState<Open>('none');
  const busy = open !== 'none';
  useEffect(() => {
    if (!busy || onOpen === undefined) return undefined;
    onOpen(id, true);
    return () => onOpen(id, false);
  }, [busy, id, onOpen]);
  // the labels the edit form opened with: only a field changed against what the person saw there is written, also when
  // the record is read again below the open form
  const [seen, setSeen] = useState<Labels>({ name: '', note: '' });
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  // what was written since the record shown here (`over`) was read: the form opens with it until the next one arrives
  const [written, setWritten] = useState<{ readonly over: Subscription; readonly labels: Partial<Labels> } | null>(
    null,
  );
  const latest = useRef(item);
  useEffect(() => {
    latest.current = item;
  }, [item]);
  // the edit forms are counted: a save goes on when its form is closed, and then changes none opened after it
  const [form, setForm] = useState(0);
  const lastForm = useRef(form);
  useEffect(() => {
    lastForm.current = form;
  }, [form]);
  const wrote = (labels: Partial<Labels>, shown: boolean) => {
    const over = latest.current;
    if (shown) setSeen((before) => ({ ...before, ...labels }));
    setWritten((before) => ({ over, labels: { ...(before?.over === over && before.labels), ...labels } }));
  };
  // the use the record was last read with: a read that fails below the open form "Use" leaves the form and what the
  // person chose there
  const [lastUse, setLastUse] = useState(item.use);
  if (item.use !== null && item.use !== lastUse) setLastUse(item.use);
  const edit = () => {
    setForm(form + 1);
    const labels = { name: item.name ?? '', note: item.note ?? '', ...(written?.over === item && written.labels) };
    setSeen(labels);
    setName(labels.name);
    setNote(labels.note);
    setOpen('edit');
  };
  // the ones since the last write was started: a save that waited for another one leaves that one's failure
  const [failures, setFailures] = useState<readonly Failure[]>([]);
  const failed = (what: Failure['what'], error: unknown) => {
    const failure = { code: failureCode(error), what };
    setFailures((before) => [...before, failure]);
  };
  const [revoke, setRevoke] = useState(false);
  const run = async (
    what: () => Failure['what'],
    work: () => Promise<void>,
    after: () => void = () => setOpen('none'),
  ) => {
    setFailures([]);
    try {
      await work();
      after();
      onChanged();
    } catch (error) {
      failed(what(), error);
    }
  };
  // the saves of the card run one after the other, in the order they were sent: an older one never writes over a later
  // one. The form that sent the running or waiting one sends no second one
  const saves = useRef<Promise<void>>(Promise.resolve());
  const [saving, setSaving] = useState<number | null>(null);
  const inTurn = (save: () => Promise<void>): Promise<void> => {
    const turn = saves.current.then(save);
    saves.current = turn.catch(() => undefined);
    return turn;
  };
  const saveLabels = (event: FormEvent) => {
    event.preventDefault();
    const shown = () => lastForm.current === form;
    let unsaved: Partial<Labels> = {
      ...(edited(name, seen.name) && { name: name.trim() }),
      ...(edited(note, seen.note) && { note: note.trim() }),
    };
    const save = async () => {
      const { name: newName, note: newNote } = unsaved;
      if (newName !== undefined) {
        await renameManaged(app.tasks, item, newName);
        wrote({ name: newName }, shown());
        unsaved = newNote === undefined ? {} : { note: newNote };
      }
      if (newNote === undefined) return;
      try {
        await noteManaged(app.tasks, item, newNote);
      } catch (error) {
        // the new name is written all the same, so the list is read again below the open form
        if (newName !== undefined) onChanged();
        throw error;
      }
      wrote({ note: newNote }, shown());
    };
    setSaving(form);
    void run(
      () => unsaved,
      () => inTurn(save).finally(() => setSaving((now) => (now === form ? null : now))),
      () => {
        // closes its own form alone, neither a later one nor another form opened meanwhile
        if (shown()) setOpen((now) => (now === 'edit' ? 'none' : now));
      },
    );
  };
  // a new name has to be one; one nobody changed stays as it is, also none (the subscription is titled by its address)
  const named = !edited(name, seen.name) || isLabel(name.trim(), 64);
  // the one name of a subscription (`subscriptionNames`, owner order of 2026-12-23): its address; its own name or "own
  // sessions" is the second line
  const row = cardRow(item);
  const title = names.title(row);
  const detail = names.detail(row);
  // a record that does not open (or is not checked yet) offers no change; one not checked yet offers nothing at all -
  // unless it opened and only what it needs is not known (`needCode`)
  const locked = owned === undefined && item.primary && item.provider !== 'openai';
  const changeable =
    !locked && item.status !== 'unverifiable' && (item.status !== 'unchecked' || item.needCode !== undefined);
  const removable = !locked && item.status === 'unverifiable';
  const asksLogin = needsLogin(item.status);
  const use = owned === undefined ? kindOfUse(item) : null;
  // "logged in" and "not logged in" say everything in their word; the other states have a sentence of explanation
  const explained = item.status !== 'logged_in' && item.status !== 'not_logged_in';
  const action = (id: string, label: string, onSelect: () => void = () => setOpen(id as Open)): Action => ({
    id,
    label,
    onSelect,
    testId: `subcard.${id === 'mailbox' ? 'mailbox.open' : id}`,
  });
  const login = action('login', t(asksLogin ? 'subscription-login.login-now' : 'subscription-login.login-again'));
  const remove = action('remove', t('subscription-login.remove'));
  const logout = action(
    'logout',
    t('subscription-login.logout'),
    () =>
      void run(
        () => 'logout',
        () => logoutManaged(app.tasks, item),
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
        {(explained || item.note !== null || item.mailbox !== null) && (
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
          // logged in on "Model access"; one without actions of its own here starts a login it needs there at once
          <Link
            className="ml-auto inline-flex min-h-11 items-center text-blue-700 underline"
            to={locked && asksLogin ? startLoginPath(row) : loginPath(row)}
            data-testid="subcard.access"
          >
            {t(locked && asksLogin ? 'subscription-login.login-now' : 'shell.page.access')}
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
                      // the use of a further one alone is a choice: a primary one serves the own sessions, an
                      // organization's its own
                      ...(item.use === null ? [] : [action('use', t('subscription-login.use.open'))]),
                      // the second provider's automatic login from a mailbox comes with #3379
                      ...(item.provider === 'openai' ? [] : [action('mailbox', t('subscription-login.mailbox'))]),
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
      {open === 'login' && (
        <CardLogin
          item={item}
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
            onChange={(event) => setName(event.target.value)}
            data-testid="subcard.name"
          />
          <label htmlFor={`subnote-${item.id}`}>{t('subscription-login.note')}</label>
          <input
            id={`subnote-${item.id}`}
            maxLength={500}
            className="min-h-11 rounded border border-gray-400 px-4"
            value={note}
            onChange={(event) => setNote(event.target.value)}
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
      {open === 'use' && lastUse !== null && (
        <>
          <UseEditor id={item.id} use={lastUse} onSaved={onChanged} />
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.use.close">
            {t('subscription-login.close')}
          </button>
        </>
      )}
      {open === 'mailbox' && (
        <SubscriptionMailbox
          id={item.id}
          email={item.mailbox}
          {...(owned !== undefined && { org: owned.org })}
          onWrite={() => setFailures([])}
          onLateFailure={failed}
          onChanged={onChanged}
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
              void run(
                () => 'remove',
                () => removeSubscription(app.tasks, item.id, owned === undefined && item.provider === 'openai'),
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
      {failures.map((failure, index) => (
        <CardFailure key={index} {...failure} />
      ))}
    </article>
  );
}
