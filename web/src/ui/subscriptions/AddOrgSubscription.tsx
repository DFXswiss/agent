// "Add a subscription" of an organization by its active admin, for both providers (ADR-1892, ADR-1882 as amended on
// 2026-12-25; the twin of `agent-platform subscriptions add --for-org`): the provider (the second one only while the
// hub has it, `multiAgentOn`), a name and a note, then the login on a device of the organization's key, which stores
// the record itself. The organization's first key is made here when it has none (`ensureOrgKey`). Every new subscription
// of either provider gets its ID here, also the first one: a login without an ID replaces the one the organization holds
// by then, which the list of this page may not know yet (its last read failed, or another admin added one meanwhile).
import { type FormEvent, useState } from 'react';
import { ensureOrgKey } from '../../core/credentials/orgkeys';
import { type LoginInput, newSubscriptionId, type Program } from '../../core/credentials/subscriptions';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { labelOr } from './AddSubscription';
import { ProgramChoice, useProgram } from './fields';
import { failureCode, useRefusal } from './refusal';
import { SubscriptionLogin } from './SubscriptionLogin';
import '../../core/i18n/lazy/subscription-login';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

/** The login of a new subscription (module comment). */
export function newLogin(program: Program, name: string, note: string): LoginInput {
  return {
    program,
    subscriptionId: newSubscriptionId(),
    mode: 'manual',
    ...(name.trim() !== '' && { name: name.trim() }),
    ...(note.trim() !== '' && { note: note.trim() }),
  };
}

export function AddOrgSubscription({
  org,
  onAdded,
  onClose,
}: {
  readonly org: string;
  /** The login ended: the ID of the new subscription, which the list names seconds later (`useAdded`); none when the
   *  login was taken back. */
  readonly onAdded: (ids: readonly string[]) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const refusal = useRefusal();
  const { both, program, setProgram } = useProgram();
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [started, setStarted] = useState<LoginInput | null>(null);
  // a subscription without a name is titled by its address
  const valid = labelOr(note, 500) && labelOr(name, 64);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setFailure(null);
    try {
      await ensureOrgKey(app.tasks, org);
      setStarted(newLogin(program, name, note));
    } catch (error) {
      setFailure(failureCode(error));
    } finally {
      setBusy(false);
    }
  };
  if (started !== null)
    return (
      <SubscriptionLogin
        org={org}
        input={started}
        onDone={(kept) => onAdded(kept ? [started.subscriptionId] : [])}
        onClose={onClose}
      />
    );
  return (
    <form
      className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4"
      onSubmit={(event) => void submit(event)}
      data-testid="orgadd"
    >
      {both && <ProgramChoice id="orgadd" value={program} onChange={setProgram} />}
      <label htmlFor="orgadd-name">{t('subscription-login.org.name-optional')}</label>
      <input
        id="orgadd-name"
        className={INPUT}
        maxLength={64}
        value={name}
        onChange={(event) => setName(event.target.value)}
        data-testid="orgadd.name"
      />
      <label htmlFor="orgadd-note">{t('subscription-login.note')}</label>
      <input
        id="orgadd-note"
        className={INPUT}
        maxLength={500}
        value={note}
        onChange={(event) => setNote(event.target.value)}
        data-testid="orgadd.note"
      />
      <button type="submit" className={PRIMARY} disabled={busy || !valid} data-testid="orgadd.start">
        {t('subscription-login.add.start')}
      </button>
      <button type="button" className={BUTTON} onClick={onClose} data-testid="orgadd.close">
        {t('subscription-login.close')}
      </button>
      {failure !== null && (
        <p role="alert" data-testid="orgadd.failed" data-code={failure}>
          {t('subscription-login.failed', { reason: refusal(failure) })}
        </p>
      )}
    </form>
  );
}
