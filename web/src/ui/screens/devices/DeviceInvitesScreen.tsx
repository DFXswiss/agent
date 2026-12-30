// Every open device invitation of an organization, the list page `/o/:org/devices/invites` of the page "Devices"
// (06-web.md section 7.3), for admins: the workgroups it gives the device, when it expires, and "Revoke". The hub
// filters and pages the list (`core/org/invites.ts`, `openInvites`); further invitations come while the reader scrolls,
// and all of them while another order than the newest first is chosen (`useWholeList`).
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/lists';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { OpenInvite } from '../../../core/org/invites';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { InviteErrors } from '../members/InviteErrors';
import { sameValue } from '../members/lists';
import { inviteKey, InviteMenu, useOpenInvites } from '../members/OpenInvites';
import { PagedNotes } from '../members/PagedNotes';
import { useInviteLabel } from './AddDevice';
import { DevicesClosed, useDeviceOrg } from './device-org';
import { devicesPath } from './paths';

interface Item {
  readonly row: OpenInvite;
  readonly label: string;
  readonly busy: boolean;
  readonly onRevoke: (id: string) => void;
}

const itemKey = (item: Item) => inviteKey(item.row);
const itemText = (item: Item) => item.label;
/** The invitation that expires first stands first. */
const byExpiry = (a: Item, b: Item): number => Date.parse(a.row.expires_at) - Date.parse(b.row.expires_at);
const itemAttributes = () => ({ 'data-testid': 'devices.invites.item' });

function InviteRowView({ item }: RowProps<Item>) {
  return (
    <div className="flex min-w-0 items-center gap-2">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-semibold [overflow-wrap:anywhere]" data-testid="devices.invites.label">
          {item.label}
        </span>
        <TimeLabel at={Date.parse(item.row.expires_at)} variant="until" testId="devices.invites.expires" />
      </div>
      <InviteMenu row={item.row} label={item.label} busy={item.busy} onRevoke={item.onRevoke} />
    </div>
  );
}

export function DeviceInvitesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const view = useDeviceOrg(org);
  const label = useInviteLabel(view.state, view.directory);
  const { list, failed, revoking, revoke } = useOpenInvites(org, view.admin ? view.head : null);
  const items = useMemo(
    () => (list.rows ?? []).map((row): Item => ({ row, label: label(row), busy: revoking, onRevoke: revoke })),
    [list.rows, label, revoking, revoke],
  );
  const sorts = useMemo(
    (): readonly SortDef<Item>[] => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      { id: 'workgroups', label: t('devices.workgroups'), compare: byText(itemText, locale) },
      { id: 'expires', label: t('devices.invites.expiry'), compare: byExpiry },
    ],
    [t, locale],
  );
  useWholeList(sorts, list.paging);
  // the invitations are the admins', as on the page of the devices
  if (!view.admin) return <DevicesClosed view={view} />;
  const none = list.rows === null ? 'lists.loading' : 'devices.invites.empty';
  return (
    <FullListPage<Item>
      listId="devices.invites"
      title={t('devices.invites.title')}
      back={{ to: devicesPath(org), label: t('devices.title') }}
      {...((failed !== null || list.code !== null || list.truncated) && {
        intro: (
          <>
            <InviteErrors failed={failed} list={list} testId="devices.invites" />
            <PagedNotes list={list} note="devices.invites.truncated" testId="devices.invites" />
          </>
        ),
      })}
      items={items}
      getKey={itemKey}
      Row={InviteRowView}
      same={sameValue}
      rowAttributes={itemAttributes}
      text={itemText}
      sorts={sorts}
      ready={list.rows !== null}
      empty={
        list.rows === null && list.code !== null ? null : (
          <p className="text-gray-600" data-testid={none}>
            {t(none)}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="devices.invites-all"
    />
  );
}
