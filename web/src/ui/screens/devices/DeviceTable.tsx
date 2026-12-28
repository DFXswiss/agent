// The newest devices of an organization as the DFX Work design's card table (06-web.md section 7.3; the prototype's
// Organization -> Devices): per device its name, its kind, its presence as the ring with its word (online, limited,
// offline), the memory the hub reports as the capacity meter, when it was last seen, its workgroups, and the admin's
// row menu; the CPU, the VMs and the sessions stand in its detail. The name opens the device's detail
// (`DeviceDetail`): the card with the measured values, the VM drill-down and the charts. Every figure is the hub's. The
// page shows the ten newest devices, the caller's link leads to the list page; no column orders these ten, because an
// order of ten devices is none of the list.
import '../../../core/i18n/lazy/devices';
import { useMemo } from 'react';
import type { DeviceRow } from '../../../core/org/devices';
import { Card } from '../../calm/Card';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { useI18n } from '../../i18n';
import { CapacityCell, PresenceCell, SeenCell, workgroupNames } from './cells';
import { type CardContext, deviceActions } from './DeviceCard';
import { deviceName } from './parts';

/** The classes of the name that opens a device's detail: the title of the row, its whole row the target. */
const NAME =
  'text-left font-semibold text-gray-900 hover:underline focus-visible:outline focus-visible:outline-2 ' +
  'focus-visible:outline-blue-700 after:absolute after:inset-0';

const rowKey = (row: DeviceRow) => row.id;
/** The test hooks of a device's row, on the page and on the list page alike. */
export const deviceAttributes = (row: DeviceRow) => ({
  'data-testid': 'devices.item',
  'data-device': row.id,
  'data-assigned-org': String(row.org),
});

export function DeviceTable(props: {
  readonly rows: readonly DeviceRow[];
  readonly context: CardContext;
  readonly onDetail: (row: DeviceRow) => void;
}) {
  const { rows, context, onDetail } = props;
  const { t } = useI18n();
  const columns = useMemo(
    (): readonly Column<DeviceRow>[] => [
      {
        id: 'name',
        header: t('devices.column.name'),
        kind: 'title',
        cell: (row) => (
          <button type="button" className={NAME} onClick={() => onDetail(row)} data-testid="devices.item.name">
            {deviceName(t, row)}
          </button>
        ),
      },
      {
        id: 'kind',
        header: t('devices.column.kind'),
        kind: 'extra',
        cell: (row) => <span data-testid="devices.item.kind-word">{t(`devices.kind.${row.kind}`)}</span>,
      },
      {
        id: 'state',
        header: t('devices.column.state'),
        kind: 'status',
        cell: (row) => <PresenceCell row={row} />,
      },
      {
        id: 'capacity',
        header: t('devices.column.capacity'),
        kind: 'extra',
        numeric: true,
        cell: (row) => <CapacityCell row={row} />,
      },
      {
        id: 'seen',
        header: t('devices.column.seen'),
        kind: 'time',
        numeric: true,
        cell: (row) => <SeenCell row={row} />,
      },
      {
        id: 'workgroups',
        header: t('devices.workgroups'),
        kind: 'extra',
        cell: (row) => (
          <span className="text-sm" data-testid="devices.item.workgroups">
            {workgroupNames(t, row, context.names)}
          </span>
        ),
      },
      {
        id: 'menu',
        header: t('devices.column.actions'),
        kind: 'menu',
        cell: (row) => (
          <RowMenu name={deviceName(t, row)} items={deviceActions(t, row, context)} testId="devices.item.menu" />
        ),
      },
    ],
    [t, context, onDetail],
  );
  return (
    // no number beside the title: the link below the card names the hub's total (rule E-58)
    <Card title={t('devices.title')} testId="devices.card">
      <ResponsiveTable
        label={t('devices.title')}
        columns={columns}
        rows={rows}
        getKey={rowKey}
        rowAttributes={deviceAttributes}
        testId="devices.table"
      />
    </Card>
  );
}
