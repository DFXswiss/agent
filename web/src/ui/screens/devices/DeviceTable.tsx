// The devices of an organization as the DFX Work design's card table (06-web.md section 7.3; the prototype's
// Organization -> Devices): per device its name, its kind, its presence as the ring with its word (online, limited,
// offline), the memory the hub reports as the capacity meter, when it was last seen, its workgroups, and the admin's
// row menu; the CPU, the VMs and the sessions stand in its detail. The name opens the device's
// detail (`DeviceDetail`): the card with the measured values, the VM drill-down and the charts. Every figure is the
// hub's; the table orders the rows by a column (`useTableSort`) and renders at most `MAX_ROWS` (`useRowWindow`); "Load
// more" reads the hub's next page.
import { TimeLabel } from '../../calm/TimeLabel';
import '../../../core/i18n/lazy/devices';
import { useMemo } from 'react';
import type { ListPaging } from '../../../core/lists/window';
import type { DeviceRow } from '../../../core/org/devices';
import { Card } from '../../calm/Card';
import { Meter } from '../../calm/Meter';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import { useRowWindow } from '../members/lists';
import { WindowMoves } from '../members/WindowMoves';
import { wholeGib } from './Capacity';
import { type CardContext, deviceActions, devicePresence, PRESENCE_TONE } from './DeviceCard';
import { deviceName } from './parts';

/** The classes of the name that opens a device's detail: the title of the row, its whole row the target. */
const NAME =
  'text-left font-semibold text-gray-900 hover:underline focus-visible:outline focus-visible:outline-2 ' +
  'focus-visible:outline-blue-700 after:absolute after:inset-0';

const rowKey = (row: DeviceRow) => row.id;
const rowAttributes = (row: DeviceRow) => ({
  'data-testid': 'devices.item',
  'data-device': row.id,
  'data-assigned-org': String(row.org),
});

export function DeviceTable(props: {
  readonly rows: readonly DeviceRow[];
  readonly context: CardContext;
  readonly onDetail: (row: DeviceRow) => void;
  readonly paging?: ListPaging;
}) {
  const { rows, context, onDetail, paging } = props;
  const { t, locale } = useI18n();
  const columns = useMemo((): readonly Column<DeviceRow>[] => {
    const workgroups = (row: DeviceRow) => {
      const names = [
        ...(row.org ? [t('devices.whole-org')] : []),
        ...row.explicit.map((wg) => context.names.get(wg) ?? t('devices.wg.unnamed')),
      ];
      return names.length === 0 ? t('devices.no-workgroups') : names.join(', ');
    };
    return [
      {
        id: 'name',
        header: t('devices.column.name'),
        kind: 'title',
        sortable: true,
        sortValue: (row) => deviceName(t, row),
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
        sortable: true,
        sortValue: (row) => t(`devices.kind.${row.kind}`),
        cell: (row) => <span data-testid="devices.item.kind-word">{t(`devices.kind.${row.kind}`)}</span>,
      },
      {
        id: 'state',
        header: t('devices.column.state'),
        kind: 'status',
        sortable: true,
        sortValue: (row) => ['online', 'limited', 'offline', 'unknown'].indexOf(devicePresence(row.hub)),
        cell: (row) => {
          const presence = devicePresence(row.hub);
          return (
            <StateLabel
              label={t(`devices.presence.${presence}`)}
              tone={PRESENCE_TONE[presence]}
              code={presence}
              testId="devices.item.online"
              data={{ 'data-online': String(row.hub?.online ?? false) }}
            />
          );
        },
      },
      {
        id: 'capacity',
        header: t('devices.column.capacity'),
        kind: 'extra',
        numeric: true,
        sortable: true,
        sortValue: (row) => row.hub?.memory_use.share ?? null,
        cell: (row) =>
          row.hub === null ? null : (
            <Meter
              value={wholeGib(row.hub.memory_use.used_mib)}
              max={wholeGib(row.hub.memory_use.budget_mib)}
              unit={t('devices.column.capacity.unit')}
              testId="devices.item.meter"
            />
          ),
      },
      {
        id: 'seen',
        header: t('devices.column.seen'),
        kind: 'time',
        numeric: true,
        sortable: true,
        sortValue: (row) => (row.hub?.last_seen_at == null ? null : Date.parse(row.hub.last_seen_at)),
        cell: (row) =>
          row.hub === null ? null : row.hub.last_seen_at === null ? (
            <span data-testid="devices.item.seen">{t('devices.never-seen')}</span>
          ) : (
            // the kit's relative time (the prototype's), the exact one on demand
            <TimeLabel at={Date.parse(row.hub.last_seen_at)} testId="devices.item.seen" />
          ),
      },
      {
        id: 'workgroups',
        header: t('devices.workgroups'),
        kind: 'extra',
        sortable: true,
        sortValue: (row) => workgroups(row),
        cell: (row) => (
          <span className="text-sm" data-testid="devices.item.workgroups">
            {workgroups(row)}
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
    ];
  }, [t, context, onDetail]);
  const sorted = useTableSort(columns, rows, { locale });
  const window = useRowWindow(sorted.rows);
  return (
    <>
      {/* no number beside the title: the devices are read in pages (rule E-58) */}
      <Card title={t('devices.title')} testId="devices.card">
        <ResponsiveTable
          label={t('devices.title')}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={rowKey}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={rowAttributes}
          listId="devices"
          testId="devices.table"
        />
      </Card>
      <WindowMoves
        window={window}
        above="devices.list.above"
        below="devices.list.more"
        {...(paging !== undefined && { paging })}
        testId="devices.list"
      />
    </>
  );
}
