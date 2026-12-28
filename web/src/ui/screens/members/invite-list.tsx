// The user invitations of an organization and where each stands (KOR-36, 06-web.md section 7.1), as the members page
// (its ten newest, `InviteSection.tsx`) and their list page (`MemberInvitesScreen.tsx`) show them: the hub's list of
// the current ones - open, or accepted and not past their expiry - with its status, checked against the verified log,
// the columns with the row menu ("Enter name", "Revoke") and the dialog for the name. What was read is read again
// after a new invitation (`version`), a revocation and a name.
import '../../../core/i18n/lazy/members';
import '../../../core/i18n/lazy/names';
import { type ReactNode, useCallback, useMemo, useState } from 'react';
import type { OrgState } from '../../../core/log/state';
import { actionErrorCode } from '../../../core/org/batch';
import {
  inviteHints,
  type InviteRow,
  inviteStatuses,
  type InviteStatusRow,
  revokeInvite,
} from '../../../core/org/invites';
import type { Directory } from '../../../core/tasks/directory';
import type { Column } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { NameDialog } from './NameDialog';
import { type PagedList, usePagedList } from './usePagedList';

export interface StatusEntry {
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

export const statusKey = (entry: StatusEntry) => entry.row.inviteId;
export const statusAttributes = (entry: StatusEntry) => ({
  'data-testid': entry.row.status === 'accepted' ? 'members.invites.accepted' : 'members.invites.item',
  'data-status': entry.row.status,
});
const hintKey = (row: InviteRow) => row.invite_id;
const NO_HINTS: readonly InviteRow[] = [];
/** The invitations of the list: the hub keeps the users' ones that are open, or accepted and not past their expiry. */
const CURRENT = { kind: 'user', state: 'current' } as const;

/** The status of an invitation in words, as the prototype's column "Status" ("Accepted"): who joined only for a
 *  settled one, whose title names the invited person. */
function statusText(t: (key: string, params?: Record<string, string>) => string, entry: StatusEntry): string {
  const { status } = entry.row;
  return status === 'settled'
    ? t(`members.invites.status.${status}`, { name: entry.joined })
    : t(`members.invites.status.${status}`);
}

export interface InviteStatusList {
  readonly list: PagedList<InviteRow>;
  /** The code of the last failed revocation or read. */
  readonly code: string | null;
  readonly entries: readonly StatusEntry[];
  readonly columns: readonly Column<StatusEntry>[];
  /** Every invitation is read and none of them is open. */
  readonly none: boolean;
  /** The dialog that names an invitation, null while it is closed. */
  readonly dialog: ReactNode;
}

/** The invitations, at most `limit` a page; nothing is read while `state` is null (no verified log, or no admin). */
export function useInviteStatuses(props: {
  readonly org: string;
  readonly state: OrgState | null;
  readonly version: number;
  readonly directory: Directory;
  readonly limit?: number;
}): InviteStatusList {
  const { org, state, version, directory, limit } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [failed, setFailed] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [naming, setNaming] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const read = useCallback(
    (before: string | null) =>
      inviteHints(app.tasks, org, before, { filters: CURRENT, ...(limit !== undefined && { limit }) }),
    [app, org, limit],
  );
  const list = usePagedList(read, hintKey, `${version}/${reload}`, state !== null);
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
  const rows = useMemo(() => (state === null ? [] : inviteStatuses(state, hints)), [state, hints]);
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
  return {
    list,
    code: failed ?? list.code,
    entries,
    columns,
    none: list.rows !== null && !list.more && rows.every((row) => row.status === 'accepted'),
    dialog: naming !== null && (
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
    ),
  };
}

/** Why the invitations could not be read or revoked. */
export function InviteFailure({ code }: { readonly code: string | null }) {
  const { error } = useI18n();
  if (code === null) return null;
  return (
    <p role="alert" className="px-4 pb-2 text-sm text-red-800" data-testid="members.invites.error" data-code={code}>
      {error(code).title}
    </p>
  );
}
