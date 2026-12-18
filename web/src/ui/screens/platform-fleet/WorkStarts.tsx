// The central work starts that wait for the devices (WORK-DISK, `core/platform/work-starts.ts`; 06-web.md section 7.6,
// 08-monitoring.md section 4.3): scheduling, shown in a section of its own on the platform overview and on the page of
// one device, apart from every host value (08-monitoring.md section 1.2). Nothing here sets a device's notice, badge,
// bar, state, "needs attention", order or filter, and no tone marks a wait: the page has no threshold of its own.
//
// - The landing page (`WorkStartsSection`): a collapsible section, closed by default with its summary in sight - the
//   hub's waits summed over the listed devices (each start counted once, for the device that asked), the oldest wait
//   and how many devices it concerns - and, opened, one row per device with waits: the device, the central waits, the
//   oldest, the reasons in words and, in a column of its own, the device's own queue (`capacity.vms_queued`), never
//   added to the central waits.
// - The page of one device (`DeviceWorkStarts`): the same figures of that device in a block of its own.
//
// A hub that does not report the waits (before WORK-DISK, or a malformed report) reads "not reported", never "0"; a
// report without waits reads "none waits". The figures are the hub's of the newest read (every `POLL_MS`), so a wait
// that ended is gone with the next read. No task, session or text is shown: the hub sends none.
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { useId } from 'react';
import { Link } from 'react-router-dom';
import {
  type DeviceWorkStarts as DeviceStarts,
  localQueued,
  type WorkStartReasonCount,
  type WorkStarts,
  workStartsView,
  type WorkStartsView,
} from '../../../core/platform/work-starts';
import type { FleetDevice } from '../../../core/platform/fleet';
import { Disclosure } from '../../calm/Disclosure';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { useUnits } from '../monitoring/units';

/** The devices with waits shown at most (calm page, ADR-796); the rest is named in a sentence. */
export const WORK_STARTS_MAX = 10;

const LINK = 'inline-flex min-h-11 min-w-0 items-center font-medium text-blue-800 underline [overflow-wrap:anywhere]';

/** A listed device with the name and the address the page gives it. */
export interface NamedDevice {
  readonly device: FleetDevice;
  readonly name: string;
  readonly path: string;
}

type Row = DeviceStarts<FleetDevice> & { readonly named: NamedDevice };

/** The reasons of a wait in words, the most first ("2 wait for disk space · 1 waits for its turn"). */
function Reasons({ reasons }: { readonly reasons: readonly WorkStartReasonCount[] }) {
  const { t } = useI18n();
  const units = useUnits();
  return (
    <ul className="flex min-w-0 flex-col text-sm" data-testid="platform-fleet.work-starts.reasons">
      {reasons.map((item) => (
        <li key={item.reason} data-reason={item.reason} data-count={item.count}>
          {item.count === 1
            ? t(`platform-fleet.work-starts.reason.${item.reason}.one`)
            : t(`platform-fleet.work-starts.reason.${item.reason}.many`, { count: units.number(item.count) })}
        </li>
      ))}
    </ul>
  );
}

/** The device's own queue: its count where its runner reports one, else a dash - never a zero it did not report. */
function Local({ value }: { readonly value: number | null }) {
  const units = useUnits();
  return (
    <span data-testid="platform-fleet.work-starts.local" data-local={value === null ? 'unreported' : value}>
      {value === null ? '–' : units.number(value)}
    </span>
  );
}

/** The figures of the central waits of one device (the hub's). */
function Waits({ starts }: { readonly starts: WorkStarts }) {
  const units = useUnits();
  return (
    <span data-testid="platform-fleet.work-starts.waiting" data-waiting={starts.waiting}>
      {units.number(starts.waiting)}
    </span>
  );
}

function Oldest({ starts }: { readonly starts: WorkStarts }) {
  const units = useUnits();
  return (
    <span
      className="whitespace-nowrap"
      data-testid="platform-fleet.work-starts.oldest"
      data-seconds={starts.oldest_seconds}
    >
      {units.duration(starts.oldest_seconds)}
    </span>
  );
}

/** What the section says in one line, open or closed. */
function useSummary(view: WorkStartsView<FleetDevice>): string {
  const { t } = useI18n();
  const units = useUnits();
  if (view.waiting === null) return t('platform-fleet.work-starts.unreported');
  if (view.waiting === 0) return t('platform-fleet.work-starts.none');
  const devices =
    view.devices.length === 1
      ? t('platform-fleet.work-starts.devices.one')
      : t('platform-fleet.work-starts.devices.many', { count: units.number(view.devices.length) });
  return t(view.waiting === 1 ? 'platform-fleet.work-starts.summary.one' : 'platform-fleet.work-starts.summary.many', {
    count: units.number(view.waiting),
    devices,
    oldest: units.duration(view.oldestSeconds ?? 0),
  });
}

/** The section of the landing page (module comment). */
export function WorkStartsSection({ devices }: { readonly devices: readonly NamedDevice[] }) {
  const { t } = useI18n();
  const units = useUnits();
  const byDevice = new Map(devices.map((item) => [item.device, item]));
  const view = workStartsView(devices.map((item) => item.device));
  const summary = useSummary(view);
  const rows: Row[] = view.devices
    .slice(0, WORK_STARTS_MAX)
    .map((item) => ({ ...item, named: byDevice.get(item.device)! }));
  const more = view.devices.length - rows.length;
  const columns: Column<Row>[] = [
    {
      id: 'device',
      header: t('platform-fleet.work-starts.col.device'),
      cell: (row) => (
        <Link className={LINK} to={row.named.path} data-testid="platform-fleet.work-starts.device.link">
          {row.named.name}
        </Link>
      ),
    },
    {
      id: 'waiting',
      header: t('platform-fleet.work-starts.col.waiting'),
      cell: (row) => <Waits starts={row.starts} />,
      align: 'end',
    },
    {
      id: 'oldest',
      header: t('platform-fleet.work-starts.col.oldest'),
      cell: (row) => <Oldest starts={row.starts} />,
      align: 'end',
    },
    {
      id: 'reasons',
      header: t('platform-fleet.work-starts.col.reasons'),
      cell: (row) => <Reasons reasons={row.starts.reasons} />,
    },
    {
      id: 'local',
      header: t('platform-fleet.work-starts.col.local'),
      cell: (row) => <Local value={row.local} />,
      align: 'end',
    },
  ];
  return (
    <div data-testid="platform-fleet.work-starts" data-state={stateOf(view.waiting)}>
      <Disclosure
        summary={t('platform-fleet.work-starts.title')}
        hint={view.waiting === null ? '–' : units.number(view.waiting)}
        heading={2}
        lockId="platform.fleet.work-starts"
        testId="platform-fleet.work-starts.section"
        lead={
          <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.summary" role="status">
            {summary}
          </p>
        }
      >
        <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.source">
          {t('platform-fleet.work-starts.source')}
        </p>
        {view.unreported > 0 && view.reported > 0 && (
          <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.partial">
            {view.unreported === 1
              ? t('platform-fleet.work-starts.partial.one')
              : t('platform-fleet.work-starts.partial.many', { count: units.number(view.unreported) })}
          </p>
        )}
        {rows.length > 0 && (
          <ResponsiveTable
            label={t('platform-fleet.work-starts.title')}
            columns={columns}
            rows={rows}
            getKey={(row) => row.device.device_id}
            rowAttributes={(row) => ({
              'data-testid': 'platform-fleet.work-starts.row',
              'data-device': row.device.device_id,
            })}
            testId="platform-fleet.work-starts.table"
          />
        )}
        {more > 0 && (
          <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.more">
            {more === 1
              ? t('platform-fleet.work-starts.more.one')
              : t('platform-fleet.work-starts.more.many', { count: units.number(more) })}
          </p>
        )}
      </Disclosure>
    </div>
  );
}

const stateOf = (waiting: number | null): string =>
  waiting === null ? 'unreported' : waiting === 0 ? 'none' : 'waiting';

/** The block of the page of one device (module comment): apart from the values of its host. */
export function DeviceWorkStarts({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const units = useUnits();
  const headingId = useId();
  const starts = device.work_starts;
  const local = localQueued(device.capacity);
  const waiting = starts === null ? null : starts === 'none' ? 0 : starts.waiting;
  return (
    <section
      className="flex min-w-0 flex-col gap-2 rounded-lg border border-gray-200 bg-white p-3"
      aria-labelledby={headingId}
      data-testid="platform-fleet.device.work-starts"
      data-state={stateOf(waiting)}
    >
      <h2 id={headingId} className="font-semibold">
        {t('platform-fleet.work-starts.title')}
      </h2>
      <p className="text-sm text-gray-700">{t('platform-fleet.work-starts.source')}</p>
      {starts === null ? (
        <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.summary">
          {t('platform-fleet.work-starts.unreported')}
        </p>
      ) : starts === 'none' ? (
        <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.summary">
          {t('platform-fleet.work-starts.device.none')}
        </p>
      ) : (
        <dl className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-3">
          <div className="flex min-w-0 flex-col">
            <dt className="text-sm text-gray-700">{t('platform-fleet.work-starts.col.waiting')}</dt>
            <dd>
              <Waits starts={starts} />
            </dd>
          </div>
          <div className="flex min-w-0 flex-col">
            <dt className="text-sm text-gray-700">{t('platform-fleet.work-starts.col.oldest')}</dt>
            <dd>
              <Oldest starts={starts} />
            </dd>
          </div>
          <div className="flex min-w-0 flex-col">
            <dt className="text-sm text-gray-700">{t('platform-fleet.work-starts.col.reasons')}</dt>
            <dd>
              <Reasons reasons={starts.reasons} />
            </dd>
          </div>
        </dl>
      )}
      <p className="text-sm text-gray-700" data-testid="platform-fleet.device.work-starts.local">
        {local === null
          ? t('platform-fleet.work-starts.device.local-unreported')
          : t('platform-fleet.work-starts.device.local', { count: units.number(local) })}
      </p>
    </section>
  );
}
