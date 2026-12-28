// "Add a subscription" (KOR-69, ADR-090): a label (and a note), both optional, one button – the login on a platform
// device starts at once (`SubscriptionLogin`) and the new subscription is only measured until its use is switched on.
// KOR-73 (ADR-100): with a device that runs logins side by side (`useParallel`) the form also takes the data of a new
// account with the account holder's consents (automatic login), the subscription's own mailbox and the organizations
// that may use it; otherwise it stays the single login of KOR-69. Both agent programs have the same form (the owner's
// order of 2026-12-27; the second one while the hub has it): a subscription without a label is titled by its address.
// No record is written before the login is complete: the device stores it with the account's own address and the mailbox
// the request brought (ADR-1892 section 6e), then its use is set (`CompleteSubscription.tsx`). A login that fails or is
// closed leaves nothing behind; closed before it ended, a login that still completes is a subscription without a use,
// which is only measured, so "Close" says that the chosen use is not saved yet (`CloseLogin`).
import { type FormEvent, useState } from 'react';
import { type LoginInput, newSubscriptionId, type Program } from '../../core/credentials/subscriptions';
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
  ProgramChoice,
  useParallel,
  useProgram,
} from './fields';
import { CompleteSubscription } from './CompleteSubscription';
import { SubscriptionLogin } from './SubscriptionLogin';
import '../../core/i18n/lazy/subscription-login';

/** Whether a device that takes no login with options still takes an automatic one of the provider. */
const PLAIN_AUTOMATIC: Readonly<Record<Program, boolean>> = { claude: true, openai: false };
const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

const emailOk = (email: string) => email.trim() === '' || (EMAIL_RE.test(email.trim()) && email.trim().length <= 254);

/** An optional label: empty, or of the contract's form. */
export const labelOr = (text: string, most: number): boolean => text.trim() === '' || isLabel(text.trim(), most);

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
  program: Program,
): AddInput | null {
  const { name, note, email, automatic } = form;
  if (!labelOr(name, 64) || !labelOr(note, 500)) return null;
  if (automatic && !emailOk(email)) return null;
  const login: LoginInput = {
    program,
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
  const { both, program, setProgram } = useProgram();
  const offered = useParallel(program);
  const parallel = offered === true || offered === null;
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [started, setStarted] = useState<AddInput | null>(null);
  // the login is done: the organizations its use still has to name
  const [use, setUse] = useState<readonly string[] | null>(null);
  const [picked, setPicked] = useState(false);
  const [email, setEmail] = useState('');
  const [mailbox, setMailbox] = useState<MailboxDraft>(EMPTY_MAILBOX);
  const [account, setAccount] = useState<AccountDraft>(EMPTY_ACCOUNT);
  const [orgs, setOrgs] = useState<readonly string[]>([]);
  const [id] = useState(() => newSubscriptionId());
  const offersAutomatic = parallel || PLAIN_AUTOMATIC[program];
  const automatic = picked && offersAutomatic;
  const input = addInput(id, { name, note, automatic, email, mailbox, account, orgs }, parallel, program);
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
    return (
      <SubscriptionLogin
        input={started.login}
        useAfter={started.orgs.length > 0}
        onDone={() => loggedIn(started.orgs)}
        onClose={onClose}
      />
    );
  return (
    <form className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" onSubmit={submit} data-testid="subadd">
      {both && <ProgramChoice id="subadd" value={program} onChange={setProgram} />}
      <label htmlFor="subadd-name">{t('subscription-login.org.name-optional')}</label>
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
      {offersAutomatic && (
        <label className="flex min-h-11 items-center gap-2">
          <input
            type="checkbox"
            checked={automatic}
            onChange={() => setPicked(!picked)}
            data-testid="subadd.automatic"
          />
          {t('subscription-login.automatic')}
        </label>
      )}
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
