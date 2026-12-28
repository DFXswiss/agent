// The open device invitations of an organization (06-web.md section 7.3): the workgroups each invitation gives the
// device, when it expires, and "Revoke" in the row menu (the member page shows the user invitations with their status,
// `InviteSection`). The hub's list - asked for by its own filters - is checked against the verified log
// (`openInvites`), newest first. The device page shows the newest ten as the design's card table and one link with the
// hub's total to the list page (`devices/DeviceInvitesScreen.tsx`), which reads the hub's list page by page
// (`usePagedList`) while the reader scrolls; a capped answer of an old hub says so.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/members';
import { useCallback, useMemo, useState } from 'react';
import { actionErrorCode } from '../../../core/org/batch';
import { type InviteRow, type OpenInvite, openInvites, revokeInvite } from '../../../core/org/invites';
import { PREVIEW } from '../../../core/org/pages';
import { Card } from '../../calm/Card';
import { Overview } from '../../calm/Overview';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { PagedNotes } from './PagedNotes';
import { type PagedList, usePagedList } from './usePagedList';

const PREFIX = 'devices.invites';

const NO_ROWS: readonly OpenInvite[] = [];

export const inviteKey = (row: InviteRow) => row.invite_id;

/** What an invitation gives (its workgroups). */
export type InviteLabel = (row: InviteRow) => string;

export interface OpenInviteList {
  readonly list: PagedList<OpenInvite>;
  /** The code of the last failed revocation or read. */
  readonly code: string | null;
  readonly revoking: boolean;
  readonly revoke: (id: string) => void;
}

/** The open device invitations, at most `limit` a page: the loaded range is read again whenever `version` changes and
 *  after a revocation. */
export function useOpenInvites(org: string, version: string | null, limit?: number): OpenInviteList {
  const { app } = useAppEnv();
  const [failed, setFailed] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [reload, setReload] = useState(0);
  const read = useCallback(
    (before: string | null) => openInvites(app.tasks, org, 'device', before, limit),
    [app, org, limit],
  );
  const list = usePagedList(read, inviteKey, `${version}/${reload}`, version !== null);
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
  return { list, code: failed ?? list.code, revoking, revoke };
}

/** The menu of an open invitation: "Revoke". */
export function InviteMenu(props: {
  readonly row: InviteRow;
  readonly label: string;
  readonly busy: boolean;
  readonly onRevoke: (id: string) => void;
}) {
  const { row, busy, onRevoke } = props;
  const { t } = useI18n();
  return (
    <RowMenu
      name={props.label}
      items={[
        {
          id: 'revoke',
          label: t('devices.invites.revoke'),
          onSelect: () => onRevoke(row.invite_id),
          disabled: busy,
          danger: true,
          testId: 'devices.invites.revoke',
        },
      ]}
      testId="devices.invites.menu"
    />
  );
}

/** Why the invitations could not be read or revoked. */
export function InviteError({ code }: { readonly code: string | null }) {
  const { error } = useI18n();
  if (code === null) return null;
  return (
    <p role="alert" className="px-4 pb-2 text-sm text-red-800" data-testid="devices.invites.error" data-code={code}>
      {error(code).title}
    </p>
  );
}

/** The newest ten open device invitations in their card, with the link to every one (`allTo`). */
export function OpenInvites(props: {
  readonly org: string;
  readonly version: string;
  readonly label: InviteLabel;
  readonly allTo: string;
}) {
  const { label } = props;
  const { t } = useI18n();
  const { list, code, revoking, revoke } = useOpenInvites(props.org, props.version, PREVIEW);
  const rows = list.rows ?? NO_ROWS;
  const columns = useMemo(
    (): readonly Column<OpenInvite>[] => [
      {
        id: 'invitation',
        header: t('members.invites.column.invitation'),
        kind: 'title',
        cell: (row) => <span data-testid="devices.invites.label">{label(row)}</span>,
      },
      {
        id: 'expires',
        header: t('members.invites.column.expires'),
        kind: 'time',
        numeric: true,
        cell: (row) => (
          // the kit's relative time ("in 2 d"), the exact one on demand
          <TimeLabel at={Date.parse(row.expires_at)} variant="until" testId="devices.invites.expires" />
        ),
      },
      {
        id: 'menu',
        header: t('members.column.actions'),
        kind: 'menu',
        cell: (row) => <InviteMenu row={row} label={label(row)} busy={revoking} onRevoke={revoke} />,
      },
    ],
    [t, label, revoking, revoke],
  );
  return (
    <Overview total={list.total} more={list.more} allTo={props.allTo} testId="devices.invites-list">
      {/* no number beside the card's title: the link below the card names the hub's total (rule E-58) */}
      <Card title={t('devices.invites.title')} testId={PREFIX}>
        <InviteError code={code} />
        {list.rows !== null && rows.length === 0 && !list.more && (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid="devices.invites.empty">
            {t('devices.invites.empty')}
          </p>
        )}
        <PagedNotes list={list} note="devices.invites.truncated" testId={PREFIX} />
        {rows.length > 0 && (
          <ResponsiveTable
            label={t('devices.invites.title')}
            columns={columns}
            rows={rows}
            getKey={inviteKey}
            rowAttributes={() => ({ 'data-testid': 'devices.invites.item' })}
            testId="devices.invites.rows"
          />
        )}
      </Card>
    </Overview>
  );
}
