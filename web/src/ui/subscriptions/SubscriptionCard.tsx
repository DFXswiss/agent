// One Claude subscription with its actions (KOR-69, ADR-090), one row of "Manage subscriptions" (calm pages,
// ADR-796): one line with its name and address, its state in one word with a tone and its use in one word; the long
// explanation of the state, the note and the own mailbox are a detail that is closed until asked for and opens below
// that line. The actions are one group
// (`ActionGroup`): one primary action – "Log in now" for a subscription that needs a login –, the harmless ones in the
// quiet menu (log in again, label and note, use, mailbox) and the destructive ones in its separated last group (log
// out, remove; remove asks for confirmation as before). The primary subscription (own sessions) is shown only; it is
// changed in the credentials section. No token is ever shown. KOR-73 (ADR-100 section 1): its own mailbox (address
// shown, set, removed, checked); a subscription with one logs in automatically from it. Every form opens below the
// row and works as before.
import { type FormEvent, useState } from 'react';
import {
  logoutSubscription,
  noteSubscription,
  removeSubscription,
  renameSubscription,
  REVOKE_URL,
  type Subscription,
  type SubscriptionStatus,
} from '../../core/credentials/subscriptions';
import { isLabel } from '../../core/requests/bodies';
import { requestErrorCode } from '../../core/requests/client';
import { needsLogin, kindOfUse } from '../../core/subscriptions/manage-view';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { type Action, ActionGroup } from '../calm/ActionGroup';
import { Disclosure } from '../calm/Disclosure';
import { StateLabel } from '../calm/StateLabel';
import type { Tone } from '../calm/tone';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { SubscriptionLogin } from './SubscriptionLogin';
import { SubscriptionMailbox } from './SubscriptionMailbox';
import { useTexts } from './texts';
import { UseEditor } from './UseEditor';
import '../../core/i18n/lazy/subscription-login';

type Open = 'none' | 'login' | 'edit' | 'use' | 'mailbox' | 'remove';

/** The tone of a state's word. */
export const STATUS_TONE: Readonly<Record<SubscriptionStatus, Tone>> = {
  logged_in: 'good',
  not_logged_in: 'warn',
  login_needed: 'bad',
  unverifiable: 'bad',
  unchecked: 'neutral',
};

/** A managed subscription as a row of the one naming rule (`subscriptionNames`): an own record that does not verify
 *  says so, one not checked yet says that its address is not loaded (with the reload), every other one names the
 *  address its record holds. */
export function cardRow(item: Subscription): SubscriptionRow {
  const broken = item.status === 'unverifiable';
  const unchecked = item.status === 'unchecked';
  return {
    key: item.id,
    provider: 'claude',
    source: 'record',
    primary: item.primary,
    name: item.name,
    note: item.note,
    email: item.email,
    status: broken ? 'unverifiable' : 'measured',
    code: broken ? item.code : unchecked ? 'unchecked' : null,
    use: item.primary ? 'own' : item.use,
    state: null,
    reading: null,
    changedAt: null,
    need: null,
    mailbox: item.mailbox !== null,
  };
}

export function SubscriptionCard({ item, onChanged }: { readonly item: Subscription; readonly onChanged: () => void }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const names = useTexts();
  const reason = useReason();
  const [open, setOpen] = useState<Open>('none');
  const current = { name: item.name ?? '', note: item.note ?? '' };
  const [name, setName] = useState(current.name);
  const [note, setNote] = useState(current.note);
  const [failure, setFailure] = useState<string | null>(null);
  const [revoke, setRevoke] = useState(false);
  const run = async (work: () => Promise<void>, after: () => void = () => setOpen('none')) => {
    setFailure(null);
    try {
      await work();
      after();
      onChanged();
    } catch (error) {
      setFailure(requestErrorCode(error));
    }
  };
  const saveLabels = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      if (name.trim() !== current.name) await renameSubscription(app.tasks, item.id, name);
      if (note.trim() !== current.note) await noteSubscription(app.tasks, item.id, note);
    });
  };
  // the one name of a subscription (`subscriptionNames`, owner order of 2026-12-23): its address, else the sentence
  // with its ID and the repair; its own name or "own sessions" is the second line
  const row = cardRow(item);
  const title = names.title(row);
  const detail = names.detail(row);
  // a record that does not open (or is not checked yet) offers no change; one not checked yet offers nothing at all
  const changeable = !item.primary && item.status !== 'unverifiable' && item.status !== 'unchecked';
  const removable = !item.primary && item.status === 'unverifiable';
  const asksLogin = needsLogin(item.status);
  const use = kindOfUse(item);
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
        () => logoutSubscription(app.tasks, item.id),
        () => setRevoke(true),
      ),
  );
  return (
    <article className="flex min-w-0 flex-col gap-1" data-testid={`subcard.${item.id}`} data-status={item.status}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <div className="flex min-w-0 flex-1 basis-44 flex-col">
          {/* the address its own record names (also through an expired login), never the address of another record
              (`shownEmail`); without one the sentence why, with its ID and the repair */}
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
        {open === 'none' && (changeable || removable) && (
          // at the end of the row, also where the row breaks: the actions of every subscription stand in one column
          <span className="ml-auto flex min-w-0">
            <ActionGroup
              // the one action a subscription that needs a login asks for; every other action is in the menu
              {...(changeable && asksLogin && { primary: login })}
              more={
                changeable
                  ? [
                      ...(asksLogin ? [] : [login]),
                      action('edit', t('subscription-login.edit')),
                      action('use', t('subscription-login.use.open')),
                      action('mailbox', t('subscription-login.mailbox')),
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
      {revoke && (
        <p role="status" className="[overflow-wrap:anywhere]" data-testid="subcard.revoke">
          {t('subscription-login.revoke')}{' '}
          <a href={REVOKE_URL} target="_blank" rel="noopener noreferrer">
            {REVOKE_URL}
          </a>
        </p>
      )}
      {open === 'login' && (
        <SubscriptionLogin
          input={{ subscriptionId: item.id, mode: 'manual', ownMailbox: item.mailbox !== null }}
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
          <button type="submit" className={PRIMARY} disabled={!isLabel(name.trim(), 64)} data-testid="subcard.save">
            {t('subscription-login.save')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.cancel">
            {t('subscription-login.cancel')}
          </button>
        </form>
      )}
      {open === 'use' && item.use !== null && (
        <>
          <UseEditor id={item.id} use={item.use} onSaved={onChanged} />
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.use.close">
            {t('subscription-login.close')}
          </button>
        </>
      )}
      {open === 'mailbox' && (
        <SubscriptionMailbox id={item.id} email={item.mailbox} onChanged={onChanged} onClose={() => setOpen('none')} />
      )}
      {open === 'remove' && (
        <div className="flex flex-col gap-2" role="alertdialog" data-testid="subcard.confirm">
          <p>{t('subscription-login.remove.confirm')}</p>
          <button
            type="button"
            className={PRIMARY}
            onClick={() => void run(() => removeSubscription(app.tasks, item.id))}
            data-testid="subcard.remove.yes"
          >
            {t('subscription-login.remove')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setOpen('none')} data-testid="subcard.remove.no">
            {t('subscription-login.cancel')}
          </button>
        </div>
      )}
      {failure !== null && (
        <p role="alert" data-testid="subcard.failed" data-code={failure}>
          {t('subscription-login.save-failed', { reason: reason(failure) })}
        </p>
      )}
    </article>
  );
}
