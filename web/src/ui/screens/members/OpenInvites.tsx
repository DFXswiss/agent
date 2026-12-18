// The open device invitations of an organization (06-web.md section 7.3) on the device page, as the design's card
// table: the workgroups each invitation gives the device, when it expires, and "Revoke" in the row menu (the member
// page shows the user invitations with their status, `InviteSection`). The hub's list is checked against the verified
// log (`openInvites`), newest first. The rows are windowed (ADR-086 section 1, `useRowWindow`) over the hub's list read
// page by page ("Load more", `usePagedList`); a capped answer of an old hub says so.
import { TimeLabel } from '../../calm/TimeLabel';
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/members';
import { useCallback, useMemo, useState } from 'react';
import type { ListPaging } from '../../../core/lists/window';
import { actionErrorCode } from '../../../core/org/batch';
import { type InviteRow, type OpenInvite, openInvites, revokeInvite } from '../../../core/org/invites';
import { Card } from '../../calm/Card';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useRowWindow } from './lists';
import { PagedNotes } from './PagedNotes';
import { usePagedList } from './usePagedList';
import { WindowMoves } from './WindowMoves';

type Prefix = 'members.invites' | 'devices.invites';

const NO_ROWS: readonly OpenInvite[] = [];

const inviteKey = (row: InviteRow) => row.invite_id;

/** The rows of open invitations as a card table (without the card: its caller's). */
export function InviteList(props: {
  readonly prefix: Prefix;
  readonly rows: readonly InviteRow[];
  readonly busy: boolean;
  readonly onRevoke: (id: string) => void;
  readonly paging?: ListPaging;
  /** What an invitation gives (its workgroups); absent: "Invitation". */
  readonly label?: (row: InviteRow) => string;
}) {
  const { prefix, rows, busy, onRevoke, paging, label } = props;
  const { t, locale } = useI18n();
  const columns = useMemo(
    (): readonly Column<InviteRow>[] => [
      {
        id: 'invitation',
        header: t('members.invites.column.invitation'),
        kind: 'title',
        sortable: true,
        sortValue: (row) => label?.(row) ?? '',
        cell: (row) => (
          <span data-testid={`${prefix}.label`}>{label?.(row) ?? t('members.invites.column.invitation')}</span>
        ),
      },
      {
        id: 'expires',
        header: t('members.invites.column.expires'),
        kind: 'time',
        sortable: true,
        numeric: true,
        sortValue: (row) => Date.parse(row.expires_at),
        cell: (row) => (
          // the kit's relative time ("in 2 d"), the exact one on demand
          <TimeLabel at={Date.parse(row.expires_at)} variant="until" testId={`${prefix}.expires`} />
        ),
      },
      {
        id: 'menu',
        header: t('members.column.actions'),
        kind: 'menu',
        cell: (row) => (
          <RowMenu
            name={label?.(row) ?? t('members.invites.column.invitation')}
            items={[
              {
                id: 'revoke',
                label: t(`${prefix}.revoke`),
                onSelect: () => onRevoke(row.invite_id),
                disabled: busy,
                danger: true,
                testId: `${prefix}.revoke`,
              },
            ]}
            testId={`${prefix}.menu`}
          />
        ),
      },
    ],
    [t, prefix, label, busy, onRevoke],
  );
  const sorted = useTableSort(columns, rows, { locale });
  const window = useRowWindow(sorted.rows);
  return (
    <>
      {rows.length > 0 && (
        <ResponsiveTable
          label={t(`${prefix}.title`)}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={inviteKey}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={() => ({ 'data-testid': `${prefix}.item` })}
          listId={prefix}
          testId={`${prefix}.rows`}
        />
      )}
      <div className="px-4 empty:hidden [&:not(:empty)]:pb-4">
        <WindowMoves
          window={window}
          above={`${prefix}.above`}
          below={`${prefix}.more`}
          {...(paging !== undefined && { paging })}
          testId={`${prefix}.rows`}
        />
      </div>
    </>
  );
}

const openKey = (row: OpenInvite) => row.invite_id;

/**
 * The open device invitations, page by page (`usePagedList`), in their card: the loaded range is read again whenever
 * `version` changes and after a revocation.
 */
export function OpenInvites({
  org,
  version,
  label,
}: {
  readonly org: string;
  readonly version: string | number;
  readonly label?: (row: InviteRow) => string;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const prefix: Prefix = 'devices.invites';
  const [failed, setFailed] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);
  const [reload, setReload] = useState(0);
  const read = useCallback((before: string | null) => openInvites(app.tasks, org, 'device', before), [app, org]);
  const list = usePagedList(read, openKey, `${version}/${reload}`);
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
  const code = failed ?? list.code;
  const rows = list.rows ?? NO_ROWS;
  return (
    // no number beside the card's title: the invitations are read in pages (rule E-58)
    <Card title={t(`${prefix}.title`)} testId={prefix}>
      {code !== null && (
        <p role="alert" className="px-4 pb-2 text-sm text-red-800" data-testid={`${prefix}.error`} data-code={code}>
          {error(code).title}
        </p>
      )}
      {list.rows !== null && rows.length === 0 && !list.more && (
        <p className="px-4 pb-4 text-sm text-gray-600" data-testid={`${prefix}.empty`}>
          {t(`${prefix}.empty`)}
        </p>
      )}
      <PagedNotes list={list} note={`${prefix}.truncated`} testId={prefix} />
      <InviteList
        prefix={prefix}
        rows={rows}
        busy={revoking}
        onRevoke={revoke}
        paging={list.paging}
        {...(label !== undefined && { label })}
      />
    </Card>
  );
}
