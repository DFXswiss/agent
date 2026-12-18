// The card "Devices" of the monitoring page in the layout of the prototype's page "Monitoring" (the DFX Work design,
// `pages/ops.js`): tiles of the hub's figures - the devices short of capacity, the VMs with a memory alarm, the
// sessions and the tasks without a device -, then the card table of the devices. Every figure is the hub's overview
// the page already reads (`useOverview`): the tiles show the counts of its `summary` and its `sessions_total` (a tile
// whose figure the hub does not send is left out; the client counts nothing of its own, KONZEPT E-58), the tile of the
// tasks without a device leads to their sub-page. Each row shows its device's presence from the hub's `online` and
// `capacity_low`, the hub's memory share of the VM budget as the capacity meter, the busy CPU of the newest sample,
// its memory in use and the time of that sample. The rows are the devices the overview lists, the first ten (calm
// pages, ADR-796), with the way to the page "Devices" for all of them.
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/calm';
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { MonitoredDevice, Overview } from '../../../core/monitoring/overview';
import { Card } from '../../calm/Card';
import { Meter } from '../../calm/Meter';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RingMark, TONE_RING } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useTableSort } from '../../calm/useTableSort';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { useDeviceNames } from '../devices/labels';

/** The presence of a device in the design's words. */
export type Presence = 'online' | 'limited' | 'offline';

const PRESENCES: readonly Presence[] = ['online', 'limited', 'offline'];

/** Online while the hub finds its capacity fine, limited while it finds it low, offline while it is not online. */
export const presenceOf = (device: MonitoredDevice): Presence =>
  !device.online ? 'offline' : device.capacity_low ? 'limited' : 'online';

const PRESENCE_TONE: Readonly<Record<Presence, Tone>> = { online: 'good', limited: 'warn', offline: 'bad' };

/** A row of the table: the device with its name and presence. */
interface DeviceItem {
  readonly device: MonitoredDevice;
  readonly name: string;
  readonly presence: Presence;
}

const TILE =
  'grid min-h-11 min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg border border-gray-200 ' +
  'bg-white px-4 py-2 text-left md:min-h-24 md:grid-cols-1 md:grid-rows-[auto_1fr] md:items-stretch md:p-4';
const PRESSABLE =
  'hover:border-gray-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ' +
  'aria-pressed:border-blue-700 aria-pressed:bg-blue-50';

/** The label and the number of a tile, as the tiles of the start page show them. */
function TileText({ ring, label, value }: { readonly ring: Tone; readonly label: string; readonly value: number }) {
  const { locale } = useI18n();
  return (
    <>
      <span className="flex min-w-0 items-start gap-2 text-xs leading-4 text-gray-600 md:min-h-8">
        <RingMark kind={TONE_RING[ring]} />
        <span className="min-w-0">{label}</span>
      </span>
      <span
        className={`text-xl font-bold tabular-nums tracking-tight md:self-end md:text-[32px] md:leading-none ${
          value === 0 ? 'text-gray-500' : 'text-gray-900'
        }`}
      >
        {formatNumber(value, locale)}
      </span>
    </>
  );
}

function useColumns(): Column<DeviceItem>[] {
  const { t, locale } = useI18n();
  const now = useNow(false);
  return useMemo(
    () => [
      {
        id: 'name',
        header: t('monitoring.devices.col.device'),
        kind: 'title',
        sortable: true,
        cell: (item) => item.name,
        sortValue: (item) => item.name,
      },
      {
        id: 'state',
        header: t('monitoring.devices.col.state'),
        kind: 'status',
        sortable: true,
        cell: (item) => (
          <StateLabel
            label={t(`devices.presence.${item.presence}`)}
            tone={PRESENCE_TONE[item.presence]}
            code={item.presence}
            testId="monitoring.devices.state"
          />
        ),
        sortValue: (item) => PRESENCES.indexOf(item.presence),
      },
      {
        id: 'capacity',
        header: t('monitoring.devices.col.capacity'),
        kind: 'num',
        numeric: true,
        sortable: true,
        // the hub's memory in use of the VM budget as "used / total" in GiB (the prototype's "18 / 64"); the order is
        // the hub's share
        cell: (item) => (
          <Meter
            value={gib(item.device.memory_use.used_mib)}
            max={gib(item.device.memory_use.budget_mib)}
            unit={t('monitoring.devices.gib.unit')}
            label={t('monitoring.devices.capacity', { name: item.name })}
            testId="monitoring.devices.capacity"
          />
        ),
        sortValue: (item) => item.device.memory_use.share,
      },
      {
        id: 'cpu',
        header: t('monitoring.devices.col.cpu'),
        kind: 'extra',
        numeric: true,
        sortable: true,
        cell: (item) => {
          const busy = item.device.latest?.cpu_busy_ratio;
          return typeof busy === 'number' ? (
            <Meter
              value={Math.round(busy * 100)}
              max={100}
              label={t('monitoring.devices.cpu', { name: item.name })}
              testId="monitoring.devices.cpu"
            />
          ) : null;
        },
        sortValue: (item) => item.device.latest?.cpu_busy_ratio ?? null,
      },
      {
        id: 'memory',
        header: t('monitoring.devices.col.memory'),
        kind: 'extra',
        numeric: true,
        sortable: true,
        cell: (item) => {
          const used = item.device.latest?.mem_used_bytes;
          return typeof used === 'number' ? (
            <span className="font-mono text-xs text-gray-500">
              {t('monitoring.devices.gib', {
                value: formatNumber(Math.round((used / 2 ** 30) * 10) / 10, locale),
              })}
            </span>
          ) : null;
        },
        sortValue: (item) => item.device.latest?.mem_used_bytes ?? null,
      },
      {
        id: 'seen',
        header: t('monitoring.devices.col.seen'),
        kind: 'time',
        numeric: true,
        sortable: true,
        cell: (item) =>
          item.device.latest === null ? null : (
            <TimeLabel at={Date.parse(item.device.latest.ts)} now={now} testId="monitoring.devices.seen" />
          ),
        sortValue: (item) => (item.device.latest === null ? null : Date.parse(item.device.latest.ts)),
      },
    ],
    [t, locale, now],
  );
}

/** MiB of the hub in GiB with one decimal (a unit, no sum). */
const gib = (mib: number): number => Math.round((mib / 1024) * 10) / 10;

export function DeviceTiles({ org, overview }: { readonly org: string; readonly overview: Overview }) {
  const { t, locale } = useI18n();
  const name = useDeviceNames([org]);
  const rows = useMemo(
    () =>
      overview.devices.map((device): DeviceItem => ({
        device,
        name: name(device.device_id),
        presence: presenceOf(device),
      })),
    [overview, name],
  );
  const columns = useColumns();
  const sorted = useTableSort(columns, rows, { locale });
  const devices = `/o/${encodeURIComponent(org)}/devices`;
  const { summary, sessions_total: sessions } = overview;
  return (
    <Card title={t('monitoring.devices.title')} count={rows.length} testId="monitoring.devices">
      <div
        role="group"
        aria-label={t('monitoring.devices.tiles')}
        className="grid min-w-0 auto-rows-fr grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 px-4 pb-4 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] md:gap-4"
        data-testid="monitoring.devices.tiles"
      >
        <div className={TILE} data-testid="monitoring.devices.tile.capacity-low">
          <TileText ring="warn" label={t('monitoring.devices.capacity-low')} value={summary.capacity_low} />
        </div>
        <div className={TILE} data-testid="monitoring.devices.tile.memory-alarms">
          <TileText ring="bad" label={t('monitoring.devices.memory-alarms')} value={summary.memory_alarms} />
        </div>
        {sessions !== undefined && (
          <div className={TILE} data-testid="monitoring.devices.tile.sessions">
            <TileText ring="busy" label={t('monitoring.devices.sessions')} value={sessions} />
          </div>
        )}
        <Link
          className={`${TILE} ${PRESSABLE}`}
          to={`/o/${encodeURIComponent(org)}/monitoring/unassigned`}
          data-testid="monitoring.devices.tile.unassigned"
        >
          <TileText ring="neutral" label={t('monitoring.devices.unassigned')} value={summary.unassigned} />
        </Link>
      </div>
      <div className="border-t border-gray-200">
        <ResponsiveTable
          label={t('monitoring.devices.title')}
          columns={columns}
          rows={sorted.rows}
          getKey={(item) => item.device.device_id}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={(item) => ({ 'data-device': item.device.device_id, 'data-presence': item.presence })}
          empty={t('monitoring.devices.none')}
          testId="monitoring.devices.table"
        />
      </div>
      {rows.length > 10 && (
        <div className="border-t border-gray-200 px-4 py-2">
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
            to={devices}
            data-testid="monitoring.devices.show-all"
          >
            {t('calm.overview.show-all', { count: formatNumber(rows.length, locale) })}
          </Link>
        </div>
      )}
    </Card>
  );
}
