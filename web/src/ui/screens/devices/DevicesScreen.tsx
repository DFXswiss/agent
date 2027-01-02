// Devices of an organization (06-web.md section 7.3, route `/o/:org/devices`, right org:member, edit: admin): the one
// place of a device (ADR-760, ADR-642). In the DFX Work design the devices are a card table (`DeviceTable.tsx`: name,
// kind, the ring Online / Limited / Offline, the capacity meter, last seen, workgroups, the row menu); a device's name
// opens its detail, the dialog with its one card (`DeviceDetail.tsx`, `DeviceCard.tsx`): online, last seen, agent
// version, the memory, CPU and disk bars, the Limited ring's reason and its (i) (`Capacity.tsx`, 03-api.md section
// 4.6.2), network, uptime, the prepared VMs, the drill-down to the VMs of the user's workgroups with their sessions and
// work VMs, and the charts. The page reads no measured value itself: the open detail reads those of its device with ten
// entries of each opened level, and keeps them live (`useDeviceDetail.ts`).
//
// Each list of the page has at most ten entries, asks the hub for no more, and names the hub's total in the one link to
// its list page (section 12.3c C3): the newest devices (`/devices/all`), the open device invitations
// (`/devices/invites`) and the retired devices (`/devices/all?state=retired`). The hub names the devices, the verified
// log confirms each of them (labels from `device.profile`, kind, assigned workgroups); once both lists of the hub are
// whole, a device of the log that neither names stands here as well, with its presence unknown. A retired device
// (ADR-1006) is in no card and no count; for an admin a card names each retired org device that is still a member,
// with "Remove from the organization" - the unpair dialog.
//
// Admins get the controls: add an org device (the page head's one primary action, a dialog), assign a platform device
// (the secondary action beside it, only with platform access, ADR-026 – else the reason from the error catalog,
// `platform_access_denied`, above the list), and in each device's row menu: assign an org device to a further workgroup,
// assign a device to the whole organization and remove it from there (rotation batch), unassign (rotation batch), unpair
// (rotation batch), rename and retire one of the organization's own devices for good (ADR-5845). Controls the user's verified rights do not allow are not rendered (section 1.2).
import '../../../core/i18n/lazy/devices';
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  type DeviceQuery,
  type DeviceRow,
  deviceRows,
  hasPlatformAccess,
  type HubDevice,
  hasPlatformDevice,
  listedRows,
  type RetiredDevice,
  retiredOrgDevices,
} from '../../../core/org/devices';
import { PREVIEW } from '../../../core/org/pages';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { Overview } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { BUTTON } from '../members/ActionDialog';
import { Dialog } from '../members/Dialog';
import { PagedNotes } from '../members/PagedNotes';
import { DeviceInvites } from './AddDevice';
import { DeviceDetail } from './DeviceDetail';
import { DeviceTable } from './DeviceTable';
import { DeviceDialogs, DevicesClosed, HubFailure, useDeviceOrg, useHubDevices, useOneDevice } from './device-org';
import { deviceName } from './parts';
import { allDevicesPath, retiredDevicesPath } from './paths';

export type { Open } from './DeviceCard';
export { POLL_MS } from './device-org';

const NEWEST: DeviceQuery = { retired: 'none', limit: PREVIEW };
const RETIRED: DeviceQuery = { retired: 'only', kind: 'org', limit: PREVIEW };
/** The retired platform devices still in the log: no removal is owed for them, they are only left out of the list. Ten
 *  are enough: while the hub has more, the list shows only the devices the hub names (`partial`). */
const LEAVING: DeviceQuery = { retired: 'only', kind: 'platform', limit: PREVIEW };

const NO_HUB: readonly HubDevice[] = [];
const NO_RETIRED: readonly RetiredDevice[] = [];

/** Why an admin cannot assign platform devices (ADR-026), in place of the head's secondary action. */
function PlatformDenied() {
  const { error } = useI18n();
  const reason = error('platform_access_denied');
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" role="note" data-testid="devices.platform.denied">
      <p className="font-medium">{reason.title}</p>
      <p>{reason.body}</p>
      <p className="text-gray-600">{reason.action}</p>
    </div>
  );
}

/** For an admin: each retired org device that is still a member (ADR-1006 section 4) with its name, who retired it,
 *  when and why, and the one action that removes it - the "Unpair" of its card with its confirmation. At most ten; the
 *  link below names the hub's total and leads to every one. */
export function RetiredNotices(props: {
  readonly items: readonly RetiredDevice[];
  readonly total: number | null;
  readonly more: boolean;
  readonly allTo: string;
  readonly onRemove: (row: DeviceRow) => void;
}) {
  const { t } = useI18n();
  const { onRemove } = props;
  const columns = useMemo(
    (): readonly Column<RetiredDevice>[] => [
      // the prototype's columns: the device (its retirement's reason as the name's tooltip), when it was retired, menu
      {
        id: 'name',
        header: t('devices.retired.column.device'),
        kind: 'title',
        cell: ({ row, retired }) => (
          <span data-testid="devices.retired.name" title={t('devices.retired.reason', { reason: retired.reason })}>
            {deviceName(t, row)}
            <span className="sr-only" data-testid="devices.retired.reason">
              {` ${retired.reason}`}
            </span>
          </span>
        ),
      },
      {
        id: 'when',
        header: t('devices.retired.column.when'),
        kind: 'time',
        cell: ({ retired }) => <TimeLabel at={Date.parse(retired.at)} testId="devices.retired.time" />,
      },
      {
        id: 'menu',
        header: t('devices.retired.column.actions'),
        kind: 'menu',
        cell: ({ row }) => (
          <RowMenu
            name={deviceName(t, row)}
            items={[
              {
                id: 'remove',
                label: t('devices.retired.remove'),
                onSelect: () => onRemove(row),
                danger: true,
                testId: 'devices.retired.remove',
              },
            ]}
            testId="devices.retired.menu"
          />
        ),
      },
    ],
    [t, onRemove],
  );
  if (props.items.length === 0) return null;
  return (
    <Overview total={props.total} more={props.more} allTo={props.allTo} testId="devices.retired-list">
      <Card
        title={t('devices.retired.title')}
        // no number beside the title: the link below the card names the hub's total (rule E-58)
        info={
          <Info topic={t('devices.retired.title')} testId="devices.retired.info">
            {t('devices.retired.body')}
          </Info>
        }
        testId="devices.retired"
      >
        <p className="px-4 text-sm text-gray-700" data-testid="devices.retired.remove-each">
          {t('devices.retired.remove-each')}
        </p>
        <ResponsiveTable
          label={t('devices.retired.title')}
          columns={columns}
          rows={props.items}
          getKey={(item) => item.row.id}
          rowAttributes={(item) => ({ 'data-testid': 'devices.retired.item', 'data-device': item.row.id })}
          testId="devices.retired.rows"
        />
      </Card>
    </Overview>
  );
}

export function DevicesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const view = useDeviceOrg(org);
  const { state, verified, labels, admin, context, setOpen } = view;
  const newest = useHubDevices(org, view.head, NEWEST, true);
  // whom nobody expects back has no presence to poll: read again when the log changes, on the live frame of a
  // retirement, after a reconnect and after a failure
  const gone = useHubDevices(org, view.head, RETIRED, false);
  const serves = useMemo(() => state !== null && hasPlatformDevice(state), [state]);
  const leaving = useHubDevices(org, serves ? view.head : null, LEAVING, false);
  const hubRows = useMemo(
    () => [...(newest.rows ?? NO_HUB), ...(gone.rows ?? NO_HUB), ...(leaving.rows ?? NO_HUB)],
    [newest.rows, gone.rows, leaving.rows],
  );
  // rebuilt when the log, the platform log, the hub's lists or the labels change, not on every render
  const all = useMemo(
    () => (state === null ? [] : deviceRows(state, verified, hubRows, labels)),
    [state, verified, hubRows, labels],
  );
  // a device the hub names in none of the lists stands here once they are whole: until then it may be a further or a
  // retired one
  const open = (list: typeof gone) => list.rows === null || list.more;
  const partial = newest.rows !== null && (newest.more || open(gone) || (serves && open(leaving)));
  const rows = useMemo(() => listedRows(all, partial).slice(0, PREVIEW), [all, partial]);
  // the removals the admins owe for retired org devices (members who are no admins see nothing of it)
  const retired = useMemo(
    () => (admin ? retiredOrgDevices(state!, verified, hubRows, labels) : NO_RETIRED),
    [admin, state, verified, hubRows, labels],
  );
  // the ID of the device whose detail is open (the dialog the table's name opens): the detail stays open when newer
  // devices push it out of the ten - what the hub says of it is then read on its own, never kept from the list before -,
  // and closes when the organization no longer has the device
  const [detail, setDetail] = useState<string | null>(null);
  const known = useMemo(() => all.find((row) => row.id === detail) ?? null, [all, detail]);
  const beyond = partial && known !== null && known.hub === null;
  const further = useOneDevice(view, detail ?? '', beyond);
  const detailRow = beyond ? further.row : known;
  if (detail !== null && detailRow === null) setDetail(null);
  const onDetail = useCallback((row: DeviceRow) => setDetail(row.id), []);
  const onRemove = useCallback((row: DeviceRow) => setOpen({ kind: 'unpair', row }), [setOpen]);
  if (state === null || !view.member) return <DevicesClosed view={view} />;
  // a non-private org while the platform log is not verified yet: no claim either way
  const platform = !admin ? null : verified === null && !state.private ? null : hasPlatformAccess(state, verified);
  // the prototype's head: "Add org device" and "Assign platform device" as its outlined pair of buttons
  const tools = admin ? (
    <>
      <button
        type="button"
        className={BUTTON}
        aria-haspopup="dialog"
        onClick={() => setOpen({ kind: 'add' })}
        data-testid="devices.add.open"
      >
        {t('devices.add.open')}
      </button>
      {platform === true && (
        <button
          type="button"
          className={BUTTON}
          onClick={() => setOpen({ kind: 'assign' })}
          data-testid="devices.assign.open"
        >
          {t('devices.assign.open')}
        </button>
      )}
    </>
  ) : undefined;
  // the retired devices are the admins' matter: nobody else sees them, nor that they could not be read
  const code = newest.code ?? (admin ? (gone.code ?? leaving.code) : null);
  return (
    <Page head={<PageHead title={t('devices.title')} tools={tools} />} testId="devices.screen">
      {platform === false && <PlatformDenied />}
      <HubFailure code={code} />
      {all.length === 0 && !newest.more && (
        <p className="text-gray-600" data-testid="devices.empty">
          {t('devices.empty')}
        </p>
      )}
      <PagedNotes list={newest} note="devices.truncated" testId="devices" />
      <Overview total={newest.total} more={newest.more} allTo={allDevicesPath(org)} testId="devices.newest">
        {rows.length > 0 && <DeviceTable rows={rows} context={context} onDetail={onDetail} />}
      </Overview>
      {detailRow !== null && (
        <Dialog
          title={deviceName(t, detailRow)}
          testId="devices.detail"
          onClose={() => setDetail(null)}
          dismiss={t('devices.close')}
        >
          {beyond && <HubFailure code={further.code} />}
          <DeviceDetail key={detailRow.id} org={org} row={detailRow} context={context} />
        </Dialog>
      )}
      {admin && <DeviceInvites org={org} state={state} directory={view.directory} />}
      {/* the prototype's card "Retired devices" below the invitations */}
      <RetiredNotices
        items={retired}
        total={gone.total}
        more={gone.more}
        allTo={retiredDevicesPath(org)}
        onRemove={onRemove}
      />
      <DeviceDialogs view={view} />
    </Page>
  );
}
