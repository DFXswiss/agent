// "Invite by link" of the member dialog and the invitations of the member page (06-web.md section 7.1; ADR-005): role
// (member by default), further workgroups with read or write (the default workgroup is always write; only workgroups
// whose key the admin holds), expiry 1 h – 30 d (72 h default). The result shows the link `<origin>/invite#<code>` and
// the code once, with copy buttons and the warning to pass them on confidentially; "Done" forgets them. The admin names
// the invited person; the name is a `member.name` event for the invitation (ADR-073), shown in the list ("Invitation
// for <name>") and – once the person joins with it – as the member's provisional name. Open invitations (checked
// against the verified log) can be revoked; one whose account was meanwhile admitted directly is shown as settled with
// one action to close it. The page shows the ten newest user invitations and where each stands (KOR-36,
// `invite-list.tsx`) in the design's card table with its row menu, and the link to all of them.
import '../../../core/i18n/lazy/members';
import { useId, useState } from 'react';
import { type Access, type Role } from '../../../core/org/members';
import {
  type CreatedInvite,
  createInvite,
  EXPIRY_HOURS,
  invitable,
  USER_EXPIRY_HOURS,
} from '../../../core/org/invites';
import { actionErrorCode, keyRing } from '../../../core/org/batch';
import { giveName } from '../../../core/org/names';
import { PREVIEW } from '../../../core/org/pages';
import { displayName } from '../../../core/account/genesis';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Card } from '../../calm/Card';
import { Info, InfoField } from '../../calm/Info';
import { Overview } from '../../calm/Overview';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { FailedStep, useFailedStep } from '../../followups/FailedStep';
import { DialogActions } from '../../responsive/Sheet';
import { AccessPicker } from './AccessPicker';
import { BUTTON, FIELD, LABEL, PRIMARY } from './ActionDialog';
import { statusAttributes, statusKey, useInviteStatuses } from './invite-list';
import { InviteErrors } from './InviteErrors';
import { sameValue } from './lists';
import { PagedNotes } from './PagedNotes';
import '../../../core/i18n/lazy/names';

const clipboardWrite = (text: string) => navigator.clipboard.writeText(text);

/** `72 h` / `3 d` style label key and count of an expiry in hours. */
export function expiryLabel(hours: number): { key: string; count: number } {
  return hours % 24 === 0
    ? { key: 'members.invite.expiry.days', count: hours / 24 }
    : { key: 'members.invite.expiry.hours', count: hours };
}

/** A created invitation, the name entered for its person, and why that name could not be saved (null: it was). */
export interface Invited {
  readonly created: CreatedInvite;
  readonly name: string;
  readonly unnamed: string | null;
}

interface InviteFormProps {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onCreated: (invited: Invited) => void;
  readonly onCancel: () => void;
}

/** The form of "Invite by link" in the member dialog: its fields, then Cancel and "Create invitation". */
export function InviteForm({ org, state, directory, onCreated, onCancel }: InviteFormProps) {
  const { app, origin } = useAppEnv();
  const { t, error } = useI18n();
  const ids = { role: useId(), expiry: useId(), message: useId(), name: useId() };
  const [name, setName] = useState('');
  const [role, setRole] = useState<Role>('member');
  const [hours, setHours] = useState<number>(USER_EXPIRY_HOURS);
  const [wgs, setWgs] = useState<Record<string, Access>>({});
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const held = keyRing(app.store, org);
  const choices = [...state.workgroups.keys()]
    .filter((wg) => wg !== state.defaultWg && invitable(state, held, wg))
    .sort();
  const submit = async () => {
    setBusy(true);
    setCode(null);
    try {
      const created = await createInvite(app.tasks, org, {
        request: { kind: 'user', role, wgs, hours, ...(message.trim() === '' ? {} : { message: message.trim() }) },
        directory,
        hubKey: app.config.hub_key,
        origin,
      });
      // the invitation stands; the result says that its name could not be saved, and tries again
      const unnamed = await giveName(app.tasks, org, created.inviteId, name).then(() => null, actionErrorCode);
      onCreated({ created, name, unnamed });
    } catch (failure) {
      setCode(actionErrorCode(failure));
    }
    setBusy(false);
  };
  return (
    <form
      className="flex min-w-0 flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      data-testid="members.invite.form"
    >
      <label htmlFor={ids.name} className={LABEL}>
        {t('members.invite.name')}
        <input
          id={ids.name}
          className={FIELD}
          value={name}
          maxLength={200}
          autoComplete="off"
          onChange={(event) => setName(event.target.value)}
          data-testid="members.invite.name"
        />
      </label>
      {/* the default workgroup has no choice of access (always write): its (i) beside the role says so */}
      <InfoField
        info={
          <Info topic={t('members.invite.role')} testId="members.invite.default.info">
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
            data-testid="members.invite.role"
          >
            <option value="member">{t('members.role.member')}</option>
            <option value="admin">{t('members.role.admin')}</option>
          </select>
        </label>
      </InfoField>
      <label htmlFor={ids.expiry} className={LABEL}>
        {t('members.invite.expiry')}
        <select
          id={ids.expiry}
          className={FIELD}
          value={hours}
          onChange={(event) => setHours(Number(event.target.value))}
          data-testid="members.invite.expiry"
        >
          {EXPIRY_HOURS.map((value) => {
            const label = expiryLabel(value);
            return (
              <option key={value} value={value}>
                {t(label.key, { count: label.count })}
              </option>
            );
          })}
        </select>
      </label>
      <AccessPicker wgs={choices} directory={directory} value={wgs} onChange={setWgs} testId="members.invite.wg" />
      <InfoField
        info={
          <Info topic={t('members.invite.message')} testId="members.invite.message.info">
            {t('members.invite.message.hint')}
          </Info>
        }
      >
        <label htmlFor={ids.message} className={LABEL}>
          {t('members.invite.message')}
          <textarea
            id={ids.message}
            rows={3}
            maxLength={500}
            className={`${FIELD} py-2`}
            value={message}
            onChange={(event) => setMessage(event.target.value)}
            data-testid="members.invite.message"
          />
        </label>
      </InfoField>
      {code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="members.invite.error" data-code={code}>
          {error(code).title}
        </p>
      )}
      <DialogActions>
        <button type="button" className={BUTTON} onClick={onCancel} data-testid="members.invite.cancel">
          {t('members.cancel')}
        </button>
        <button
          type="submit"
          className={PRIMARY}
          disabled={busy || displayName(name) === null}
          data-testid="members.invite.submit"
        >
          {t('members.invite.submit')}
        </button>
      </DialogActions>
    </form>
  );
}

/** The created invitation in the member dialog: the warning, the link and the code with their copy buttons, and that its
 *  name could not be saved, with another attempt. Its one closing button ("Done") is the dialog's. */
export function InviteResult({ org, invited }: { readonly org: string; readonly invited: Invited }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { created, name } = invited;
  const naming = useFailedStep(invited.unnamed, () => giveName(app.tasks, org, created.inviteId, name));
  const [copied, setCopied] = useState<string | null>(null);
  const copy = (what: string, text: string) => {
    clipboardWrite(text).then(
      () => setCopied(what),
      () => setCopied(null),
    );
  };
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="members.invite.result">
      <p role="note" className="text-sm" data-testid="members.invite.warning">
        {t('members.invite.result.warning')}
      </p>
      <p className="break-all font-mono text-xs text-gray-600" data-testid="members.invite.link">
        {created.link}
      </p>
      <p className="font-mono text-base" data-testid="members.invite.code">
        {created.code}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className={BUTTON}
          onClick={() => copy('link', created.link)}
          data-testid="members.invite.copy-link"
        >
          {copied === 'link' ? t('members.invite.copied') : t('members.invite.copy-link')}
        </button>
        <button
          type="button"
          className={BUTTON}
          onClick={() => copy('code', created.code)}
          data-testid="members.invite.copy-code"
        >
          {copied === 'code' ? t('members.invite.copied') : t('members.invite.copy-code')}
        </button>
      </div>
      {naming.code !== null && (
        <FailedStep
          kind="invite-name"
          about={displayName(name)!}
          code={naming.code}
          again={naming.again}
          testId="members.invite.unnamed"
        />
      )}
    </div>
  );
}

/** The ten newest user invitations and where each stands (KOR-36) in the design's card table, with the hub's total and
 *  the link to all of them (`allTo`). They are read again after a new invitation (`version`) and a revocation. */
export function InviteStatuses(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly version: number;
  readonly directory: Directory;
  readonly allTo: string;
}) {
  const { t } = useI18n();
  const { list, failed, entries, columns, none, dialog } = useInviteStatuses({ ...props, limit: PREVIEW });
  return (
    <Overview total={list.total} more={list.more} allTo={props.allTo} testId="members.invites-list">
      {/* no number beside the card's title: the link below the card names the hub's total (rule E-58) */}
      <Card title={t('members.invites.title')} testId="members.invites">
        <InviteErrors failed={failed} list={list} testId="members.invites" />
        <PagedNotes list={list} note="members.invites.truncated" testId="members.invites" />
        {none && (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid="members.invites.empty">
            {t('members.invites.empty')}
          </p>
        )}
        {entries.length > 0 && (
          <ResponsiveTable
            label={t('members.invites.title')}
            columns={columns}
            rows={entries}
            getKey={statusKey}
            rowAttributes={statusAttributes}
            // each hub page read builds every entry anew: a row whose content stayed renders not again
            same={sameValue}
            testId="members.invites.rows"
          />
        )}
        {dialog}
      </Card>
    </Overview>
  );
}
