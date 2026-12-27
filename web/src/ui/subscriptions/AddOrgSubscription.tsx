// "Add a subscription" of an organization by its active admin, for both agent programs (ADR-1892, ADR-1882 as amended on
// 2026-12-25; the twin of `agent-platform subscriptions add --for-org`): the program (the second one only while the hub
// has it, `multiAgentOn`), a name and a note, then the login on a device of the organization's key, which stores the
// record itself. The organization's first key is made here when it has none (`ensureOrgKey`). The organization's first
// subscription of the second program without a name and a note is the plain login of its primary record, which every
// device takes; every other one gets its ID here.
import { type FormEvent, useState } from 'react';
import type { ProgramLoginTarget } from '../../core/credentials/login';
import { ensureOrgKey } from '../../core/credentials/orgkeys';
import { newSubscriptionId, type Program, PROGRAMS } from '../../core/credentials/subscriptions';
import { isLabel } from '../../core/requests/bodies';
import { providerName } from '../../core/subscriptions/subscriptions';
import { multiAgentOn } from '../../core/tasks/combination';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { PRIMARY_LOGIN } from './managed';
import { OrgProgramLogin } from './OrgProgramLogin';
import { failureCode, useRefusal } from './refusal';
import { SubscriptionLogin } from './SubscriptionLogin';
import '../../core/i18n/lazy/subscription-login';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

const labelOr = (text: string, most: number): boolean => text.trim() === '' || isLabel(text.trim(), most);

/** The login of a new subscription of the second program (module comment). */
export function programTarget(org: string, name: string, note: string, primaryHeld: boolean): ProgramLoginTarget {
  const words = {
    ...(name.trim() !== '' && { name: name.trim() }),
    ...(note.trim() !== '' && { note: note.trim() }),
  };
  if (!primaryHeld && Object.keys(words).length === 0) return { org };
  return { org, subscriptionId: newSubscriptionId(), ...words };
}

export function AddOrgSubscription({
  org,
  primaryHeld,
  onAdded,
  onClose,
}: {
  readonly org: string;
  /** The organization holds its primary subscription of the second program (`OrgManaged`). */
  readonly primaryHeld: boolean;
  /** The login ended: the ID of the new subscription (`PRIMARY_LOGIN` for the plain one), which the list names seconds
   *  later (`useAdded`); none when the login was taken back. */
  readonly onAdded: (ids: readonly string[]) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const refusal = useRefusal();
  const both = useStore(multiAgentOn, app.store);
  const [picked, setPicked] = useState<Program>('claude');
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [started, setStarted] = useState<
    | { readonly program: 'claude'; readonly id: string }
    | { readonly program: 'openai'; readonly target: ProgramLoginTarget }
    | null
  >(null);
  const program = both ? picked : 'claude';
  // the first program's subscription always has a name; the second program's is titled by its address
  const valid = labelOr(note, 500) && (program === 'claude' ? isLabel(name.trim(), 64) : labelOr(name, 64));
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setFailure(null);
    try {
      await ensureOrgKey(app.tasks, org);
      setStarted(
        program === 'claude'
          ? { program, id: newSubscriptionId() }
          : { program, target: programTarget(org, name, note, primaryHeld) },
      );
    } catch (error) {
      setFailure(failureCode(error));
    } finally {
      setBusy(false);
    }
  };
  if (started?.program === 'claude')
    return (
      <SubscriptionLogin
        org={org}
        input={{ subscriptionId: started.id, mode: 'manual', name, note }}
        onDone={() => onAdded([started.id])}
        onClose={onClose}
      />
    );
  if (started !== null)
    return (
      <OrgProgramLogin
        target={started.target}
        onDone={(kept) => onAdded(kept ? [started.target.subscriptionId ?? PRIMARY_LOGIN] : [])}
        onClose={onClose}
      />
    );
  return (
    <form
      className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4"
      onSubmit={(event) => void submit(event)}
      data-testid="orgadd"
    >
      {both && (
        <fieldset className="flex flex-col gap-1">
          <legend>{t('subscription-login.org.program')}</legend>
          {PROGRAMS.map((item) => (
            <label key={item} className="flex min-h-11 items-center gap-2">
              <input
                type="radio"
                name="orgadd-program"
                checked={program === item}
                onChange={() => setPicked(item)}
                data-testid={`orgadd.program.${item}`}
              />
              {providerName(item)}
            </label>
          ))}
        </fieldset>
      )}
      <label htmlFor="orgadd-name">
        {t(program === 'claude' ? 'subscription-login.name' : 'subscription-login.org.name-optional')}
      </label>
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
