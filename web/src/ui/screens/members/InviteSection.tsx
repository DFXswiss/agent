// "Invite by link" of the member dialog and the invitations of the member page (06-web.md section 7.1; ADR-005): role
// (member by default), further workgroups with read or write (the default workgroup is always write; only workgroups
// whose key the admin holds), expiry 1 h – 30 d (72 h default). The result shows the link `<origin>/invite#<code>` and
// the code once, with copy buttons and the warning to pass them on confidentially; "Done" forgets them. The admin names
// the invited person; the name is a `member.name` event for the invitation (ADR-073), shown in the list ("Invitation
// for <name>") and – once the person joins with it – as the member's provisional name. Open invitations (checked
// against the verified log) can be revoked; one whose account was meanwhile admitted directly is shown as settled with
// one action to close it. Every user invitation shows where it stands (KOR-36) in the design's card table with its
// row menu, read page by page (ADR-086 sections 1 and 2).
import { TimeLabel } from '../../calm/TimeLabel';
import '../../../core/i18n/lazy/members';
import { useCallback, useId, useMemo, useState } from 'react';
import { type Access, type Role } from '../../../core/org/members';
import {
  type CreatedInvite,
  createInvite,
  EXPIRY_HOURS,
  invitable,
  inviteHints,
  type InviteRow,
  inviteStatuses,
  type InviteStatusRow,
  revokeInvite,
  USER_EXPIRY_HOURS,
} from '../../../core/org/invites';
import { actionErrorCode, keyRing } from '../../../core/org/batch';
import { giveName } from '../../../core/org/names';
import { displayName } from '../../../core/account/genesis';
import { personName } from '../../names/names';
import { NameDialog } from './NameDialog';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Card } from '../../calm/Card';
import { Info, InfoField } from '../../calm/Info';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { useTableSort } from '../../calm/useTableSort';
import { DialogActions } from '../../responsive/Sheet';
import { BUTTON, FIELD, LABEL, PRIMARY } from './ActionDialog';
import { sameValue, useRowWindow } from './lists';
import { PagedNotes } from './PagedNotes';
import { usePagedList } from './usePagedList';
import { WindowMoves } from './WindowMoves';
import '../../../core/i18n/lazy/names';

const clipboardWrite = (text: string) => navigator.clipboard.writeText(text);

/** `72 h` / `3 d` style label key and count of an expiry in hours. */
export function expiryLabel(hours: number): { key: string; count: number } {
  return hours % 24 === 0
    ? { key: 'members.invite.expiry.days', count: hours / 24 }
    : { key: 'members.invite.expiry.hours', count: hours };
}

interface InviteFormProps {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onCreated: (created: CreatedInvite) => void;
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
      // the invitation stands; a name that could not be saved can be entered in the list
      await giveName(app.tasks, org, created.inviteId, name).catch(() => null);
      onCreated(created);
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
      {choices.map((wg) => (
        <label key={wg} className={LABEL}>
          {directory.workgroups.get(wg) ?? t('members.wg.unnamed')}
          <select
            className={FIELD}
            value={wgs[wg] ?? ''}
            onChange={(event) => choose(wg, event.target.value)}
            data-testid={`members.invite.wg.${wg}`}
          >
            <option value="">{t('members.access.none')}</option>
            <option value="read">{t('members.access.read')}</option>
            <option value="write">{t('members.access.write')}</option>
          </select>
        </label>
      ))}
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

/** The created invitation in the member dialog: the warning, the link and the code with their copy buttons. Its one
 *  closing button ("Done") is the dialog's. */
export function InviteResult({ created }: { readonly created: CreatedInvite }) {
  const { t } = useI18n();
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
    </div>
  );
}

interface StatusEntry {
  readonly row: InviteStatusRow;
  /** "Invitation for <name>" (or without a name) of an invitation that is not accepted. */
  readonly invited: string;
  /** The row's title, as the prototype's column "Invitation": "Invitation for <name>", for an accepted invitation the
   *  name of the member who joined with it where the page knows it. */
  readonly title: string;
  /** Whether the invitation has a name (else it can be entered). */
  readonly named: boolean;
  /** The person who joined with it (`accepted`) or was admitted directly (`settled`). */
  readonly joined: string;
}

const statusKey = (entry: StatusEntry) => entry.row.inviteId;
const statusAttributes = (entry: StatusEntry) => ({
  'data-testid': entry.row.status === 'accepted' ? 'members.invites.accepted' : 'members.invites.item',
  'data-status': entry.row.status,
});
const hintKey = (row: InviteRow) => row.invite_id;
const NO_HINTS: readonly InviteRow[] = [];

/** The status of an invitation in words, as the prototype's column "Status" ("Accepted"): who joined only for a
 *  settled one, whose title names the invited person. */
function statusText(t: (key: string, params?: Record<string, string>) => string, entry: StatusEntry): string {
  const { status } = entry.row;
  return status === 'settled'
    ? t(`members.invites.status.${status}`, { name: entry.joined })
    : t(`members.invites.status.${status}`);
}

/**
 * The user invitations and where each stands (KOR-36): the hub's list with its status, read page by page
 * (`usePagedList`, "Load more") and checked against the verified log, in the design's card table. The loaded range is
 * read again after a new invitation (`version`) and a revocation.
 */
export function InviteStatuses({
  org,
  state,
  version,
  directory,
}: {
  readonly org: string;
  readonly state: OrgState;
  readonly version: number;
  readonly directory: Directory;
}) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const [failed, setFailed] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [naming, setNaming] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const read = useCallback((before: string | null) => inviteHints(app.tasks, org, before), [app, org]);
  const list = usePagedList(read, hintKey, `${version}/${reload}`);
  const revoke = useCallback(
    (id: string) => {
      setRevoking(true);
      setFailed(null);
      void revokeInvite(app.tasks, org, id)
        .then(
          () => setReload((n) => n + 1),
          (failure: unknown) => setFailed(actionErrorCode(failure)),
        )
        .finally(() => setRevoking(false));
    },
    [app, org],
  );
  const hints = list.rows ?? NO_HINTS;
  const rows = useMemo(() => inviteStatuses(state, hints), [state, hints]);
  const entries = useMemo(
    () =>
      rows.map((row): StatusEntry => {
        const named = directory.invitations.get(row.inviteId)?.name;
        const invited =
          named === undefined ? t('members.invites.for-unnamed') : t('members.invites.for', { name: named });
        const member =
          row.acceptedBy === undefined || !directory.members.has(row.acceptedBy)
            ? null
            : personName(t, directory, row.acceptedBy);
        return {
          row,
          invited,
          title: row.status === 'accepted' && member !== null ? t('members.invites.for', { name: member }) : invited,
          named: named !== undefined,
          joined: member ?? named ?? t('members.invites.someone'),
        };
      }),
    [rows, directory, t],
  );
  const columns = useMemo(
    (): readonly Column<StatusEntry>[] => [
      {
        id: 'invitation',
        header: t('members.invites.column.invitation'),
        kind: 'title',
        sortable: true,
        sortValue: (entry) => entry.title,
        cell: (entry) => <span data-testid="members.invites.for">{entry.title}</span>,
      },
      {
        id: 'status',
        header: t('members.invites.column.status'),
        kind: 'status',
        sortable: true,
        sortValue: (entry) => statusText(t, entry),
        cell: (entry) => (
          <span className="text-sm text-gray-600" data-testid="members.invites.status">
            {statusText(t, entry)}
          </span>
        ),
      },
      {
        id: 'expires',
        header: t('members.invites.column.expires'),
        kind: 'time',
        sortable: true,
        numeric: true,
        sortValue: (entry) =>
          entry.row.status === 'accepted' || entry.row.status === 'settled' ? null : Date.parse(entry.row.expires),
        cell: (entry) =>
          entry.row.status === 'accepted' || entry.row.status === 'settled' ? null : (
            <TimeLabel at={Date.parse(entry.row.expires)} variant="until" testId="members.invites.expires" />
          ),
      },
      {
        id: 'menu',
        header: t('members.column.actions'),
        kind: 'menu',
        cell: (entry) => {
          if (entry.row.status === 'accepted') return null;
          const items: RowMenuItem[] = [];
          if (!entry.named && entry.row.status !== 'settled') {
            items.push({
              id: 'name',
              label: t('names.give.open'),
              onSelect: () => setNaming(entry.row.inviteId),
              testId: 'members.invites.give-name',
            });
          }
          items.push({
            id: 'revoke',
            label: entry.row.status === 'settled' ? t('members.invites.close') : t('members.invites.revoke'),
            onSelect: () => revoke(entry.row.inviteId),
            disabled: revoking,
            danger: true,
            testId: 'members.invites.revoke',
          });
          return <RowMenu name={entry.invited} items={items} testId="members.invites.menu" />;
        },
      },
    ],
    [t, revoking, revoke],
  );
  const sorted = useTableSort(columns, entries, { locale });
  const window = useRowWindow(sorted.rows);
  const code = failed ?? list.code;
  const open = rows.filter((row) => row.status !== 'accepted').length;
  return (
    // no number beside the card's title: the invitations are read in pages (rule E-58)
    <Card title={t('members.invites.title')} testId="members.invites">
      {code !== null && (
        <p role="alert" className="px-4 pb-2 text-sm text-red-800" data-testid="members.invites.error" data-code={code}>
          {error(code).title}
        </p>
      )}
      <PagedNotes list={list} note="members.invites.truncated" testId="members.invites" />
      {list.rows !== null && !list.more && open === 0 && (
        <p className="px-4 pb-4 text-sm text-gray-600" data-testid="members.invites.empty">
          {t('members.invites.empty')}
        </p>
      )}
      {entries.length > 0 && (
        <ResponsiveTable
          label={t('members.invites.title')}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={statusKey}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={statusAttributes}
          // each hub page read builds every entry anew: a row whose content stayed renders not again
          same={sameValue}
          listId="members.invites"
          testId="members.invites.rows"
        />
      )}
      <div className="px-4 empty:hidden [&:not(:empty)]:pb-4">
        <WindowMoves
          window={window}
          above="members.invites.above"
          below="members.invites.more"
          paging={list.paging}
          testId="members.invites"
        />
      </div>
      {naming !== null && (
        <NameDialog
          org={org}
          subject={naming}
          current=""
          invite
          onClose={() => {
            setNaming(null);
            setReload((n) => n + 1);
          }}
        />
      )}
    </Card>
  );
}
