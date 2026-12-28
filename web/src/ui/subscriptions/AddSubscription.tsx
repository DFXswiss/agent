// "Add a subscription" (KOR-69, ADR-090): a label (and an optional note), one button – the login on a platform device
// starts at once (`SubscriptionLogin`) and the new subscription is only measured until its use is switched on.
// KOR-73 (ADR-100): with a device that runs logins side by side (`useParallel`) the form also takes the subscription's
// own mailbox (then the login is automatic and the record is written first), the data of a new account with the
// account holder's consents, and the organizations that may use it; otherwise it stays the single login of KOR-69. Both
// agent programs have the same form (the owner's order of 2026-12-27; the second one while the hub has it): the name is
// optional, a subscription without one is titled by its address.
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
import { SubscriptionLogin } from './SubscriptionLogin';
import '../../core/i18n/lazy/subscription-login';

/** Whether a device that takes no login with options still takes an automatic one of the provider. */
const PLAIN_AUTOMATIC: Readonly<Record<Program, boolean>> = { claude: true, openai: false };
const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

const emailOk = (email: string) => email.trim() === '' || (EMAIL_RE.test(email.trim()) && email.trim().length <= 254);

/** An optional label: empty, or of the contract's form. */
export const labelOr = (text: string, most: number): boolean => text.trim() === '' || isLabel(text.trim(), most);

/** The login input of the form (`null` while it is not valid). */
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
): LoginInput | null {
  const { name, note, email } = form;
  if (!labelOr(name, 64) || !labelOr(note, 500) || !emailOk(email)) return null;
  const base = { program, subscriptionId: id };
  if (!parallel) {
    return form.automatic ? { ...base, mode: 'automatic', name, note, email } : { ...base, mode: 'manual', name, note };
  }
  const mailbox = mailboxOf(form.mailbox);
  // registration data count only for an automatic login with its own mailbox
  const account = mailbox === undefined ? undefined : accountOf(form.account);
  if (mailbox === null || account === null) return null;
  const create = {
    name,
    note,
    email,
    orgs: form.orgs,
    ...(mailbox !== undefined && { mailbox }),
  };
  const mode = mailbox === undefined ? ('manual' as const) : ('automatic' as const);
  return {
    ...base,
    mode,
    create,
    ...(mode === 'automatic' && email.trim() !== '' && { email }),
    ...(account !== undefined && { account }),
  };
}

export function AddSubscription({ onAdded, onClose }: { readonly onAdded: () => void; readonly onClose: () => void }) {
  const { t } = useI18n();
  // until the device is known the form is the single login of KOR-69; the new fields appear with a parallel device
  const { both, program, setProgram } = useProgram();
  const offered = useParallel(program);
  const parallel = offered === true || offered === null;
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [started, setStarted] = useState<LoginInput | null>(null);
  const [automatic, setAutomatic] = useState(false);
  const [email, setEmail] = useState('');
  const [mailbox, setMailbox] = useState<MailboxDraft>(EMPTY_MAILBOX);
  const [account, setAccount] = useState<AccountDraft>(EMPTY_ACCOUNT);
  const [orgs, setOrgs] = useState<readonly string[]>([]);
  const [id] = useState(() => newSubscriptionId());
  const offersAutomatic = !parallel && PLAIN_AUTOMATIC[program];
  const form = { name, note, automatic: automatic && offersAutomatic, email, mailbox, account, orgs };
  const input = addInput(id, form, parallel, program);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setStarted(input);
  };
  if (started !== null) return <SubscriptionLogin input={started} onDone={onAdded} onClose={onClose} />;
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
            onChange={() => setAutomatic(!automatic)}
            data-testid="subadd.automatic"
          />
          {t('subscription-login.automatic')}
        </label>
      )}
      {parallel && <MailboxFields id="subadd.mailbox" value={mailbox} onChange={setMailbox} />}
      {(form.automatic || parallel) && (
        <>
          <label htmlFor="subadd-email">
            {t(parallel ? 'subscription-login.sign-in-email' : 'subscription-login.email')}
          </label>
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
      {parallel && mailboxOf(mailbox) !== undefined && (
        <AccountFields id="subadd.account" value={account} onChange={setAccount} />
      )}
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
