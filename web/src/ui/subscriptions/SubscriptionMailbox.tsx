// The own mailbox of a further subscription (KOR-73, ADR-100 section 1): set or replace it (the password is entered
// anew, it is never shown), remove it, and check it on a device that runs logins side by side
// (`mailbox.check {subscription_id}`: IMAP login and LIST with the subscription's own mailbox). A device whose login
// program is missing takes no such check: without another device the failure names that cause (`login_cli_missing`).
// One that signs in at its provider is shown and removed like every other one; no device reads it, so it has no check.
import { useEffect, useRef, useState } from 'react';
import { checkProgress, startCheck } from '../../core/credentials/login';
import {
  type Mailbox,
  noDeviceCause,
  orgLoginDevices,
  type Program,
  PURPOSES,
  subscriptionDevices,
} from '../../core/credentials/subscriptions';
import type { PreparedRequest } from '../../core/requests/client';
import { mailboxManaged } from '../../core/subscriptions/orgmanage';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useRequestView } from '../settings/sections/credentials/useRequestView';
import { useAppEnv } from '../shell/context';
import { failureCode, useRefusal } from './refusal';
import { EMPTY_MAILBOX, MailboxFields, type MailboxDraft, mailboxOf } from './fields';
import { useFocusReturn } from './focusReturn';
import type { Writes } from './writes';
import '../../core/i18n/lazy/subscription-login';

/** The failure code of a check without a device because the login program is missing (`noDeviceCause`). */
const LOGIN_CLI_MISSING = 'login_cli_missing';

function CheckOutcome({ prepared }: { readonly prepared: PreparedRequest }) {
  const { t } = useI18n();
  const reason = useRefusal();
  const { view } = useRequestView(prepared);
  const progress = view === null ? { step: 'waiting' as const } : checkProgress(view);
  if (progress.step === 'waiting')
    return (
      <p aria-live="polite" data-testid="submailbox.checking">
        {t('subscription-login.mailbox.checking')}
      </p>
    );
  if (progress.step === 'failed')
    return (
      <p role="alert" data-testid="submailbox.check-failed" data-code={progress.code}>
        {t('subscription-login.mailbox.check-failed', { reason: reason(progress.code) })}
      </p>
    );
  return (
    <p role="status" data-testid="submailbox.checked" data-valid={String(progress.valid)}>
      {t(progress.valid ? 'subscription-login.mailbox.valid' : 'subscription-login.mailbox.invalid')}
    </p>
  );
}

export function SubscriptionMailbox({
  id,
  email,
  checked,
  org,
  program,
  writes,
  onClose,
}: {
  readonly id: string;
  /** The address of the current own mailbox, null without one. */
  readonly email: string | null;
  /** A device can sign in with that mailbox (`logsInByMailbox`), so the form offers its check. */
  readonly checked: boolean;
  /** The organization that owns the subscription (ADR-1892): an active admin sets, removes and checks its mailbox
   *  like the owner, sealed under the organization's key and checked on a device of that key. */
  readonly org?: string;
  readonly program: Program;
  /** The writes of the subscription: one of the form takes its turn among them, and one that failed after the form was
   *  closed is told there, as the form itself can say it no more. */
  readonly writes: Writes;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [draft, setDraft] = useState<MailboxDraft>(EMPTY_MAILBOX);
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [check, setCheck] = useState<PreparedRequest | null>(null);
  const mailbox = mailboxOf(draft);
  // a write goes on when the form is closed, and then closes none opened after it; its failure is the card's to say
  const shown = useRef(false);
  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);
  const holdFocus = useFocusReturn();
  const write = async (value: Mailbox | null) => {
    const returnFocus = holdFocus();
    setFailure(null);
    setSaving(true);
    writes.start();
    try {
      const named = { id, ...(org !== undefined && { owned: { org, sameAs: null } }) };
      await writes.saveMailbox(app.tasks, value !== null, (context) => mailboxManaged(context, named, value));
      if (shown.current) onClose();
    } catch (error) {
      if (shown.current) setFailure(failureCode(error));
      else writes.failed(value === null ? 'mailbox-remove' : 'mailbox', error);
      returnFocus();
    }
    setSaving(false);
  };
  const runCheck = async () => {
    setFailure(null);
    setCheck(null);
    try {
      const found =
        org === undefined
          ? await subscriptionDevices(app.tasks, program)
          : await orgLoginDevices(app.tasks, org, true, program);
      // `parallel` names a preselected device that reads the subscription's own mailbox
      const device = found.parallel ? found.preselected : null;
      // without one: a missing login program is named (such a device takes no mailbox check of a subscription either)
      if (device === null) {
        const cause = 'cause' in found ? found.cause : await noDeviceCause(app.tasks, PURPOSES[program].parallel);
        return setFailure(cause === 'login_cli_missing' ? LOGIN_CLI_MISSING : 'no_device_available');
      }
      setCheck(await startCheck(app.tasks, device, 'mailbox', id, org));
    } catch (error) {
      setFailure(failureCode(error));
    }
  };
  return (
    <section className="flex flex-col gap-2" data-testid="submailbox">
      {email !== null && <p data-testid="submailbox.current">{t('subscription-login.mailbox.of', { email })}</p>}
      {/* nothing is typed or sent while the form's write runs or waits: it closes the form */}
      <MailboxFields id="submailbox.fields" value={draft} onChange={setDraft} disabled={saving} />
      <button
        type="button"
        className={PRIMARY}
        disabled={!mailbox || saving}
        onClick={() => void write(mailbox as Mailbox)}
        data-testid="submailbox.save"
      >
        {t('subscription-login.mailbox.save')}
      </button>
      {checked && (
        <button type="button" className={BUTTON} onClick={() => void runCheck()} data-testid="submailbox.check">
          {t('subscription-login.mailbox.check')}
        </button>
      )}
      {email !== null && (
        <button
          type="button"
          className={BUTTON}
          disabled={saving}
          onClick={() => void write(null)}
          data-testid="submailbox.remove"
        >
          {t('subscription-login.mailbox.remove')}
        </button>
      )}
      {check !== null && <CheckOutcome prepared={check} />}
      {failure !== null && (
        <p role="alert" data-testid="submailbox.failed" data-code={failure}>
          {failure === LOGIN_CLI_MISSING
            ? t('subscription-login.login-cli-missing')
            : t('subscription-login.save-failed', { reason: reason(failure) })}
        </p>
      )}
      <button type="button" className={BUTTON} onClick={onClose} data-testid="submailbox.close">
        {t('subscription-login.close')}
      </button>
    </section>
  );
}
