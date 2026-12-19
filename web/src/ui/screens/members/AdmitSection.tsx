// "Add existing account" of the member dialog (06-web.md section 7.1, ADR-060): the admin types the account code the
// person sees in its settings, or picks one of the accounts registered through the admin's own platform invitations;
// chooses the role and the workgroups (the default workgroup is always write), enters the person's name and admits
// with one button. The name is the provisional name every member sees until the person's own one is written (ADR-073,
// `member.name`); an open invitation the same account registered with is closed right after. The person does nothing;
// it finds the organization the next time it opens the app. The identity shown before the button is the proven one
// (checked against the platform log in `core/org/admit.ts`), never the hub's word. The invited accounts (up to the
// hub's cap) are a searchable picker that renders a bounded number of them (`lists/Picker.tsx`).
import '../../../core/i18n/lazy/members';
import { useEffect, useId, useState } from 'react';
import { formatAccountCode } from '../../../core/crypto/identity';
import { admitAccount, findAccount, type Invitee, loadInvitees, type ProvenIdentity } from '../../../core/org/admit';
import { actionErrorCode, refuse, verifiedPlatform } from '../../../core/org/batch';
import { type Access, type Role } from '../../../core/org/members';
import { closeSettledInvites, giveName } from '../../../core/org/names';
import { displayName } from '../../../core/account/genesis';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { Info, InfoField } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { DialogActions } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { BUTTON, FIELD, LABEL, PRIMARY } from './ActionDialog';
import '../../../core/i18n/lazy/names';

/** An admitted account with its name and whether the name could be saved (else it can be entered at the entry). */
export interface Admitted {
  readonly identity: ProvenIdentity;
  readonly name: string;
  readonly named: boolean;
}

/** An account registered through the admin's invitations, offered to pick. */
interface Pick {
  readonly identity: ProvenIdentity;
  readonly pick: (identity: ProvenIdentity) => void;
}

const pickKey = (item: Pick) => item.identity.userId;
const pickText = (item: Pick) => formatAccountCode(item.identity.accountCode);

function InviteeRow({ item }: RowProps<Pick>) {
  return (
    <button
      type="button"
      className={`${BUTTON} self-start font-mono text-sm`}
      onClick={() => item.pick(item.identity)}
      data-testid="members.admit.invitee"
    >
      {pickText(item)}
    </button>
  );
}

interface AdmitFormProps {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onDone: (admitted: Admitted) => void;
  readonly onCancel: () => void;
}

/** The form of "Add existing account" in the member dialog: find the account, then its fields, Cancel and "Add". */
export function AdmitForm({ org, state, directory, onDone, onCancel }: AdmitFormProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const ids = { code: useId(), role: useId(), name: useId() };
  const [text, setText] = useState('');
  const [name, setName] = useState('');
  const [found, setFound] = useState<ProvenIdentity | null>(null);
  const [invitees, setInvitees] = useState<Invitee[]>([]);
  const [role, setRole] = useState<Role>('member');
  const [wgs, setWgs] = useState<Record<string, Access>>({});
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  useEffect(() => {
    // the list is a convenience: a failure leaves it empty, the code field still works
    loadInvitees(app.tasks).then(
      (rows) => setInvitees(rows.filter((row) => row.identity !== null && state.member(row.userId) === null)),
      () => setInvitees([]),
    );
  }, [app, state]);
  const picks = invitees.map((row): Pick => ({ identity: row.identity!, pick: setFound }));
  const choices = [...state.workgroups.keys()].filter((wg) => wg !== state.defaultWg && state.writable(wg)).sort();
  const look = async () => {
    setBusy(true);
    setCode(null);
    setFound(null);
    try {
      const platform = verifiedPlatform(app.store) ?? refuse('identity_unproven');
      const identity = await findAccount(app.tasks.client, platform, { code: text });
      if (state.member(identity.userId) !== null) refuse('already_member');
      setFound(identity);
    } catch (failure) {
      setCode(actionErrorCode(failure));
    }
    setBusy(false);
  };
  const admit = async (subject: ProvenIdentity) => {
    setBusy(true);
    setCode(null);
    try {
      await admitAccount(app.tasks, org, subject, role, wgs);
      // the admission stands; the name and the settled invitation follow (a failure leaves "Enter name" at the entry)
      const named = await giveName(app.tasks, org, subject.userId, name).then(
        () => true,
        () => false,
      );
      await closeSettledInvites(app.tasks, org, subject.userId).catch(() => []);
      onDone({ identity: subject, name: displayName(name)!, named });
    } catch (failure) {
      setCode(actionErrorCode(failure));
    }
    setBusy(false);
  };
  const choose = (wg: string, value: string) => {
    const next = { ...wgs };
    if (value === '') delete next[wg];
    else next[wg] = value as Access;
    setWgs(next);
  };
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="members.admit.form">
      <form
        className="flex min-w-0 flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          void look();
        }}
      >
        <label htmlFor={ids.code} className={`${LABEL} min-w-0 flex-1 basis-60`}>
          {t('members.admit.code')}
          <input
            id={ids.code}
            className={`${FIELD} font-mono uppercase`}
            value={text}
            autoComplete="off"
            spellCheck={false}
            placeholder={t('members.admit.placeholder')}
            onChange={(event) => setText(event.target.value)}
            data-testid="members.admit.code"
          />
        </label>
        <button type="submit" className={BUTTON} disabled={busy || text.trim() === ''} data-testid="members.admit.find">
          {t('members.admit.find')}
        </button>
        <span className="flex h-11 shrink-0 items-center">
          <Info topic={t('members.add.mode.admit')} testId="members.admit.info">
            {t('members.admit.hint')}
          </Info>
        </span>
      </form>
      {invitees.length > 0 && (
        <fieldset className="flex min-w-0 flex-col gap-1" data-testid="members.admit.invitees">
          <legend className="text-sm font-medium">{t('members.admit.invitees')}</legend>
          <Picker
            items={picks}
            getKey={pickKey}
            text={pickText}
            Row={InviteeRow}
            testId="members.admit.invitees"
            label={t('members.admit.invitees.search')}
          />
        </fieldset>
      )}
      {found !== null && (
        <p className="font-mono text-xs text-gray-600" data-testid="members.admit.found">
          {t('members.admit.found', { code: formatAccountCode(found.accountCode) })}
        </p>
      )}
      <InfoField
        info={
          <Info topic={t('names.give.label')} testId="members.admit.name.info">
            {t('members.admit.name-hint')}
          </Info>
        }
      >
        <label htmlFor={ids.name} className={LABEL}>
          {t('names.give.label')}
          <input
            id={ids.name}
            className={FIELD}
            value={name}
            maxLength={200}
            autoComplete="off"
            onChange={(event) => setName(event.target.value)}
            data-testid="members.admit.name"
          />
        </label>
      </InfoField>
      {/* the default workgroup has no choice of access (always write): its (i) beside the role says so */}
      <InfoField
        info={
          <Info topic={t('members.invite.role')} testId="members.admit.default.info">
            {t('members.invite.default', {
              name: directory.workgroups.get(state.defaultWg) ?? t('members.wg.unnamed'),
            })}
          </Info>
        }
      >
        <label htmlFor={ids.role} className={LABEL}>
          {t('members.invite.role')}
          <select
            id={ids.role}
            className={FIELD}
            value={role}
            onChange={(event) => setRole(event.target.value as Role)}
            data-testid="members.admit.role"
          >
            <option value="member">{t('members.role.member')}</option>
            <option value="admin">{t('members.role.admin')}</option>
          </select>
        </label>
      </InfoField>
      {choices.map((wg) => (
        <label key={wg} className={LABEL}>
          {directory.workgroups.get(wg) ?? t('members.wg.unnamed')}
          <select
            className={FIELD}
            value={wgs[wg] ?? ''}
            onChange={(event) => choose(wg, event.target.value)}
            data-testid={`members.admit.wg.${wg}`}
          >
            <option value="">{t('members.access.none')}</option>
            <option value="read">{t('members.access.read')}</option>
            <option value="write">{t('members.access.write')}</option>
          </select>
        </label>
      ))}
      {code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="members.admit.error" data-code={code}>
          {code === 'already_member' ? t('members.admit.already') : error(code).title}
        </p>
      )}
      <DialogActions>
        <button type="button" className={BUTTON} onClick={onCancel} data-testid="members.admit.cancel">
          {t('members.cancel')}
        </button>
        <button
          type="button"
          className={PRIMARY}
          disabled={busy || found === null || displayName(name) === null}
          onClick={() => found !== null && void admit(found)}
          data-testid="members.admit.submit"
        >
          {t('members.admit.submit')}
        </button>
      </DialogActions>
    </div>
  );
}
