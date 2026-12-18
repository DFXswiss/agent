// The devices of an organization as the DFX Work design's card table (06-web.md section 7.3; the prototype's
// Organization -> Devices): per device its name, its presence as the ring with its word (online, limited, offline),
// the memory the hub reports as the capacity meter, the CPU and RAM use of the whole device (`load`), the running VMs
// and active sessions the runner reports, when it was last seen, and the admin's row menu. The name opens the device's
// detail (`DeviceDetail`): the card with the measured values, the VM drill-down and the charts. Every figure is the
// hub's; the table orders the rows by a column (`useTableSort`) and renders at most `MAX_ROWS` (`useRowWindow`); "Load
// more" reads the hub's next page.
import '../../../core/i18n/lazy/devices';
import { useMemo } from 'react';
import { formatEventTime, localTimeZone } from '../../../core/i18n';
import type { ListPaging } from '../../../core/lists/window';
import type { DeviceRow } from '../../../core/org/devices';
import { Card } from '../../calm/Card';
import { Meter } from '../../calm/Meter';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import { useTableSort } from '../../calm/useTableSort';
import { useNow } from '../../countdown/useNow';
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

/** A count of the hub's device row in the quiet monospace, with its word on a phone; nothing while it reports none. */
function Count({
  value,
  word,
  testId,
}: {
  readonly value: number | null;
  readonly word: string;
  readonly testId: string;
}) {
  if (value === null) return null;
  return (
    <span data-testid={testId}>
      {value}
      <span className="md:hidden">{` ${word}`}</span>
    </span>
  );
}

export function DeviceTable(props: {
  readonly rows: readonly DeviceRow[];
  readonly context: CardContext;
  readonly onDetail: (row: DeviceRow) => void;
  readonly paging?: ListPaging;
}) {
  const { rows, context, onDetail, paging } = props;
  const { t, locale } = useI18n();
  const now = useNow(false);
  const columns = useMemo((): readonly Column<DeviceRow>[] => {
    const percent = (value: number | null | undefined) => (value == null ? null : Math.round(value));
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
        id: 'cpu',
        header: t('devices.column.cpu'),
        kind: 'num',
        sortable: true,
        sortValue: (row) => percent(row.hub?.load?.cpu_pct),
        cell: (row) => {
          const value = percent(row.hub?.load?.cpu_pct);
          return value === null ? null : <span data-testid="devices.item.cpu-pct">{`${value} %`}</span>;
        },
      },
      {
        id: 'memory',
        header: t('devices.column.memory'),
        kind: 'extra',
        numeric: true,
        sortable: true,
        sortValue: (row) => percent(row.hub?.load?.memory_pct),
        cell: (row) => {
          const value = percent(row.hub?.load?.memory_pct);
          return value === null ? null : (
            <span
              className="font-mono text-xs text-gray-500"
              data-testid="devices.item.memory-pct"
            >{`${value} %`}</span>
          );
        },
      },
      {
        id: 'vms',
        header: t('devices.column.vms'),
        kind: 'num',
        sortable: true,
        sortValue: (row) => row.hub?.capacity.vms_running ?? null,
        cell: (row) => (
          <Count
            value={row.hub?.capacity.vms_running ?? null}
            word={t('devices.column.vms')}
            testId="devices.item.vms"
          />
        ),
      },
      {
        id: 'sessions',
        header: t('devices.column.sessions'),
        kind: 'extra',
        numeric: true,
        sortable: true,
        sortValue: (row) => row.hub?.capacity.sessions_active ?? null,
        cell: (row) =>
          row.hub?.capacity.sessions_active === undefined ? null : (
            <span className="font-mono text-xs text-gray-500" data-testid="devices.item.sessions">
              {row.hub.capacity.sessions_active}
            </span>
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
            <time dateTime={row.hub.last_seen_at} data-testid="devices.item.seen">
              {formatEventTime(Date.parse(row.hub.last_seen_at), { locale, timeZone: localTimeZone(), now })}
            </time>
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
  }, [t, locale, now, context, onDetail]);
  const sorted = useTableSort(columns, rows, { locale });
  const window = useRowWindow(sorted.rows);
  return (
    <>
      <Card testId="devices.card">
        <ResponsiveTable
          label={t('devices.title')}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={rowKey}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={rowAttributes}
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
