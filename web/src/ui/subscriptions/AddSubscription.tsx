// "Add a subscription" (KOR-69, ADR-090): a label (and an optional note), one button – the login on a platform device
// starts at once (`SubscriptionLogin`) and the new subscription is only measured until its use is switched on.
// KOR-73 (ADR-100): with a device that runs logins side by side (`useParallel`) the form also takes the data of a new
// account with the account holder's consents (automatic login), the subscription's own mailbox and the organizations
// that may use it; otherwise it stays the single login of KOR-69. No record is written before the login is complete:
// the device stores it with the account's own address and the mailbox the request brought (ADR-1892 section 6e), then
// its use is set (`CompleteSubscription.tsx`). A login that fails or is closed leaves nothing behind; closed before it
// ended, a login that still completes is a subscription without a use, which is only measured.
import { type FormEvent, useState } from 'react';
import { type LoginInput, newSubscriptionId } from '../../core/credentials/subscriptions';
import { EMAIL_RE, isLabel } from '../../core/requests/bodies';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import {
  AccountFields,
  type AccountDraft,
  accountOf,
  EMPTY_ACCOUNT,
  EMPTY_MAILBOX,
  MailboxFields,
  type MailboxDraft,
  mailboxOf,
  OrgChoice,
  useParallel,
} from './fields';
import { CompleteSubscription } from './CompleteSubscription';
import { SubscriptionLogin } from './SubscriptionLogin';
import '../../core/i18n/lazy/subscription-login';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

const emailOk = (email: string) => email.trim() === '' || (EMAIL_RE.test(email.trim()) && email.trim().length <= 254);

/** What the form starts: the login, and the organizations its use names once it is done (`setSubscriptionUse`). */
export interface AddInput {
  readonly login: LoginInput;
  readonly orgs: readonly string[];
}

/** The input of the form (`null` while it is not valid). The address is what the automatic login signs in with: the
 *  record names the one the account itself has. */
export function addInput(
  id: string,
  form: {
    readonly name: string;
    readonly note: string;
    readonly automatic: boolean;
    readonly email: string;
    readonly mailbox: MailboxDraft;
    readonly account: AccountDraft;
    readonly orgs: readonly string[];
  },
  parallel: boolean,
): AddInput | null {
  const { name, note, email, automatic } = form;
  if (!isLabel(name.trim(), 64) || !(note.trim() === '' || isLabel(note.trim(), 500))) return null;
  if (automatic && !emailOk(email)) return null;
  const login: LoginInput = {
    subscriptionId: id,
    mode: automatic ? 'automatic' : 'manual',
    name,
    note,
    ...(automatic && { email }),
  };
  if (!parallel) return { login, orgs: [] };
  const mailbox = mailboxOf(form.mailbox);
  // registration data count only for an automatic login
  const account = automatic ? accountOf(form.account) : undefined;
  if (mailbox === null || account === null) return null;
  return {
    // the own mailbox makes the login automatic, like the agent tool's
    login: {
      ...login,
      ...(account !== undefined && { account }),
      ...(mailbox !== undefined && { mode: 'automatic' as const, mailbox }),
    },
    orgs: form.orgs,
  };
}

export function AddSubscription({
  onAdded,
  onClose,
}: {
  /** The login ended: the ID of the new subscription, which its list names seconds later (`useAdded`). */
  readonly onAdded: (ids: readonly string[]) => void;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  // until the device is known the form is the single login of KOR-69; the new fields appear with a parallel device
  const offered = useParallel();
  const parallel = offered === true || offered === null;
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [started, setStarted] = useState<AddInput | null>(null);
  // the login is done: the organizations its use still has to name
  const [use, setUse] = useState<readonly string[] | null>(null);
  const [automatic, setAutomatic] = useState(false);
  const [email, setEmail] = useState('');
  const [mailbox, setMailbox] = useState<MailboxDraft>(EMPTY_MAILBOX);
  const [account, setAccount] = useState<AccountDraft>(EMPTY_ACCOUNT);
  const [orgs, setOrgs] = useState<readonly string[]>([]);
  const [id] = useState(() => newSubscriptionId());
  const input = addInput(id, { name, note, automatic, email, mailbox, account, orgs }, parallel);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setStarted(input);
  };
  const added = () => onAdded([id]);
  const loggedIn = (wanted: readonly string[]) => {
    if (wanted.length === 0) return added();
    setUse(wanted);
    // the device holds the mailbox now: its password stays nowhere on the page
    setStarted(null);
    setMailbox(EMPTY_MAILBOX);
  };
  if (use !== null)
    return (
      <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid="subadd.complete">
        <CompleteSubscription id={id} orgs={use} onDone={added} />
        {/* the subscription is there already: closing leaves only the use that could not be set */}
        <button type="button" className={BUTTON} onClick={added} data-testid="subadd.complete.close">
          {t('subscription-login.close')}
        </button>
      </section>
    );
  if (started !== null)
    return <SubscriptionLogin input={started.login} onDone={() => loggedIn(started.orgs)} onClose={onClose} />;
  return (
    <form className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" onSubmit={submit} data-testid="subadd">
      <label htmlFor="subadd-name">{t('subscription-login.name')}</label>
      <input
        id="subadd-name"
        className={INPUT}
        maxLength={64}
        value={name}
        onChange={(event) => setName(event.target.value)}
        data-testid="subadd.name"
      />
      <label htmlFor="subadd-note">{t('subscription-login.note')}</label>
      <input
        id="subadd-note"
        className={INPUT}
        maxLength={500}
        value={note}
        onChange={(event) => setNote(event.target.value)}
        data-testid="subadd.note"
      />
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="checkbox"
          checked={automatic}
          onChange={() => setAutomatic(!automatic)}
          data-testid="subadd.automatic"
        />
        {t('subscription-login.automatic')}
      </label>
      {automatic && (
        <>
          <label htmlFor="subadd-email">{t('subscription-login.email')}</label>
          <input
            id="subadd-email"
            type="email"
            className={INPUT}
            maxLength={254}
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            data-testid="subadd.email"
          />
        </>
      )}
      {parallel && automatic && <AccountFields id="subadd.account" value={account} onChange={setAccount} />}
      {parallel && <MailboxFields id="subadd.mailbox" value={mailbox} onChange={setMailbox} />}
      {parallel && <OrgChoice id="subadd.orgs" value={orgs} onChange={setOrgs} />}
      <button type="submit" className={PRIMARY} disabled={input === null} data-testid="subadd.start">
        {t('subscription-login.add.start')}
      </button>
      <button type="button" className={BUTTON} onClick={onClose} data-testid="subadd.close">
        {t('subscription-login.close')}
      </button>
    </form>
  );
}
