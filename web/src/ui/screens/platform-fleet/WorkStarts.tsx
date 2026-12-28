// The central work starts that wait for the devices (WORK-DISK, `core/platform/work-starts.ts`; 06-web.md section 7.6,
// 08-monitoring.md section 4.3): scheduling, shown in a section of their own on the platform overview, on its sub-page
// and on the page of one device, apart from every host value (08-monitoring.md section 1.2). Nothing here sets a
// device's notice, badge, bar, state, "needs attention", order or filter, and no tone marks a wait: the page has no
// threshold of its own.
//
// - The landing page (`WorkStartsSection`): a collapsible section, closed by default with its summary in sight - on
//   how many devices central work starts wait - and, opened, at most `WORK_STARTS_MAX` devices with waits, the oldest
//   wait first, each with the hub's figures of that device: its central waits, the oldest wait, the reasons in words
//   and, in a column of its own, the device's own queue (`capacity.vms_queued`), never added to the central waits.
//   The hub names these devices and how many there are (`FirstDevices`); the page reads no other one.
//   With more devices "Show all {n}" leads to the sub-page `/platform/fleet/work-starts` (ADR-796), whose rows are
//   `WorkStartsLine`.
// - The page of one device (`DeviceWorkStarts`): the same figures of that device in a block of its own.
//
// Every figure is the hub's of one device (CONTRIBUTING, "The frontend shows what the database holds"): the page makes
// up no total or oldest over devices or reasons; it only counts the rows the hub sent. A hub that does not report the
// waits (before WORK-DISK, or a malformed report) reads "not reported", never "0"; a report without waits reads "none
// waits". The figures are those of the newest read (every `POLL_MS`), so a wait that ended is gone with the next
// read; the summary is no live region, so a refresh is not read out. No task, session or text is shown: the hub sends
// none.
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/platform-fleet';
import { useId } from 'react';
import { Link } from 'react-router-dom';
import type { FleetDevice } from '../../../core/platform/fleet';
import {
  type DeviceWorkStarts as DeviceStarts,
  localQueued,
  type WorkStartReasonCount,
  type WorkStarts,
  type WorkStartsView,
  workStartsView,
} from '../../../core/platform/work-starts';
import { Disclosure } from '../../calm/Disclosure';
import { Info, InfoRow } from '../../calm/Info';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useUnits } from '../monitoring/units';

/** The devices with waits shown on the landing page at most (ADR-796); the sub-page lists them all. */
export const WORK_STARTS_MAX = 10;

/** The sub-page of every device with central waits. */
export const WORK_STARTS_PATH = '/platform/fleet/work-starts';

const LINK = 'inline-flex min-h-11 min-w-0 items-center font-medium text-blue-800 underline [overflow-wrap:anywhere]';
const MORE = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline';

/** A listed device with the name and the address the page gives it. */
export interface NamedDevice {
  readonly device: FleetDevice;
  readonly name: string;
  readonly path: string;
}

/** A device with central waits as a row of the section and of the sub-page. */
export type WorkStartsRow = DeviceStarts<FleetDevice> & { readonly named: NamedDevice };

/** The rows and counts of the section over the listed devices, each row with its name. */
export function workStartsRows(devices: readonly NamedDevice[]): {
  readonly view: WorkStartsView<FleetDevice>;
  readonly rows: readonly WorkStartsRow[];
} {
  const byDevice = new Map(devices.map((item) => [item.device, item]));
  const view = workStartsView(devices.map((item) => item.device));
  return { view, rows: view.devices.map((item) => ({ ...item, named: byDevice.get(item.device)! })) };
}

/** The reasons of a wait in words, the most first, in one line that wraps ("2 wait until the disk fits · 1 waits for
 *  its turn"): every reason the hub gives stays in sight without a line of its own, so a device with all of them keeps
 *  its page calm (ADR-796); the dot is drawn by the style with an empty alternative text (`content: '·' / ''`), so it
 *  is no part of an item's accessible name and a screen reader never reads it. */
function Reasons({ reasons }: { readonly reasons: readonly WorkStartReasonCount[] }) {
  const { t } = useI18n();
  const units = useUnits();
  return (
    <ul className="flex min-w-0 flex-wrap gap-x-1 text-sm" data-testid="platform-fleet.work-starts.reasons">
      {reasons.map((item, index) => (
        <li
          key={item.code}
          className={index > 0 ? "before:mr-1 before:text-gray-600 before:content-['·'_/_'']" : undefined}
          data-reason={item.reason}
          data-code={item.code}
          data-count={item.count}
        >
          {t(`platform-fleet.work-starts.reason.${item.reason}.${item.count === 1 ? 'one' : 'many'}`, {
            count: units.number(item.count),
            code: item.code,
          })}
        </li>
      ))}
    </ul>
  );
}

/** The device's own queue: its count where its runner reports one, else a dash - never a zero it did not report. */
function Local({ value }: { readonly value: number | null }) {
  const units = useUnits();
  return (
    <span data-testid="platform-fleet.work-starts.own-queue" data-own-queue={value ?? 'unreported'}>
      {value === null ? '–' : units.number(value)}
    </span>
  );
}

/** The hub's count of the central waits of one device. */
function Waits({ starts }: { readonly starts: WorkStarts }) {
  const units = useUnits();
  return (
    <span data-testid="platform-fleet.work-starts.waiting" data-waiting={starts.waiting}>
      {units.number(starts.waiting)}
    </span>
  );
}

/** The hub's age of the oldest central wait of one device. */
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

const stateOf = (total: number | null): string => (total === null ? 'unreported' : total === 0 ? 'none' : 'waiting');

/** What the section says in one line, open or closed: on how many devices starts wait, as the hub counts them. */
function useSummary(total: number | null): string {
  const { t } = useI18n();
  const units = useUnits();
  if (total === null) return t('platform-fleet.work-starts.unreported');
  if (total === 0) return t('platform-fleet.work-starts.none');
  return total === 1
    ? t('platform-fleet.work-starts.summary.one')
    : t('platform-fleet.work-starts.summary.many', { count: units.number(total) });
}

/** Says how many listed devices sent no report of their central waits, while others did. */
export function Unreported({ view }: { readonly view: WorkStartsView<FleetDevice> }) {
  const { t } = useI18n();
  const units = useUnits();
  if (view.unreported === 0 || view.reported === 0) return null;
  return (
    <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.partial">
      {view.unreported === 1
        ? t('platform-fleet.work-starts.partial.one')
        : t('platform-fleet.work-starts.partial.many', { count: units.number(view.unreported) })}
    </p>
  );
}

/** The (i) of the heading: where the figures come from and that they are no value of the host. */
export function WorkStartsSource() {
  const { t } = useI18n();
  return (
    <Info topic={t('platform-fleet.work-starts.title')} testId="platform-fleet.work-starts.info">
      {t('platform-fleet.work-starts.source')}
    </Info>
  );
}

/** The section of the landing page (module comment): the first `devices` that starts wait for and the number of all. */
export function WorkStartsSection(props: { readonly devices: readonly NamedDevice[]; readonly total: number | null }) {
  const { total } = props;
  const { t } = useI18n();
  const units = useUnits();
  const summary = useSummary(total);
  const shown = workStartsRows(props.devices).rows.slice(0, WORK_STARTS_MAX);
  const columns: Column<WorkStartsRow>[] = [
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
      id: 'own-queue',
      header: t('platform-fleet.work-starts.col.own-queue'),
      cell: (row) => <Local value={row.ownQueue} />,
      align: 'end',
    },
  ];
  return (
    <div data-testid="platform-fleet.work-starts" data-state={stateOf(total)}>
      <Disclosure
        summary={t('platform-fleet.work-starts.title')}
        hint={total === null ? '–' : units.number(total)}
        heading={2}
        lockId="platform.fleet.work-starts"
        aside={<WorkStartsSource />}
        testId="platform-fleet.work-starts.section"
        lead={
          <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.summary">
            {summary}
          </p>
        }
      >
        {shown.length > 0 && (
          <ResponsiveTable
            label={t('platform-fleet.work-starts.title')}
            columns={columns}
            rows={shown}
            getKey={(row) => row.device.device_id}
            rowAttributes={(row) => ({
              'data-testid': 'platform-fleet.work-starts.row',
              'data-device': row.device.device_id,
            })}
            testId="platform-fleet.work-starts.table"
          />
        )}
        {total !== null && total > shown.length && (
          <Link
            className={MORE}
            to={WORK_STARTS_PATH}
            data-testid="platform-fleet.work-starts.show-all"
            data-total={total}
          >
            {t('calm.overview.show-all', { count: units.number(total) })}
          </Link>
        )}
      </Disclosure>
    </div>
  );
}

/** One device with central waits as a row of the sub-page: what a row of the section's table shows. */
export function WorkStartsLine({ item }: RowProps<WorkStartsRow>) {
  const { t } = useI18n();
  return (
    <div className="grid min-w-0 grid-cols-1 items-start gap-x-4 gap-y-1 md:grid-cols-[minmax(0,3fr)_minmax(0,2fr)_minmax(0,2fr)_minmax(0,5fr)_minmax(0,2fr)]">
      <Link className={LINK} to={item.named.path} data-testid="platform-fleet.work-starts.device.link">
        {item.named.name}
      </Link>
      <span className="flex min-w-0 gap-1 text-sm text-gray-700">
        {t('platform-fleet.work-starts.col.waiting')}: <Waits starts={item.starts} />
      </span>
      <span className="flex min-w-0 gap-1 text-sm text-gray-700">
        {t('platform-fleet.work-starts.col.oldest')}: <Oldest starts={item.starts} />
      </span>
      <Reasons reasons={item.starts.reasons} />
      <span className="flex min-w-0 gap-1 text-sm text-gray-700">
        {t('platform-fleet.work-starts.col.own-queue')}: <Local value={item.ownQueue} />
      </span>
    </div>
  );
}

/** The block of the page of one device (module comment): apart from the values of its host. */
export function DeviceWorkStarts({ device }: { readonly device: FleetDevice }) {
  const { t } = useI18n();
  const units = useUnits();
  const headingId = useId();
  const starts = device.work_starts;
  const local = localQueued(device.capacity);
  const state = starts === null ? 'unreported' : starts === 'none' ? 'none' : 'waiting';
  return (
    <section
      className="flex min-w-0 flex-col gap-2 rounded-lg border border-gray-200 bg-white p-3"
      aria-labelledby={headingId}
      data-testid="platform-fleet.device.work-starts"
      data-state={state}
    >
      <InfoRow info={<WorkStartsSource />}>
        <h2 id={headingId} className="font-semibold">
          {t('platform-fleet.work-starts.title')}
        </h2>
      </InfoRow>
      {starts === null || starts === 'none' ? (
        <p className="text-sm text-gray-700" data-testid="platform-fleet.work-starts.summary">
          {t(starts === null ? 'platform-fleet.work-starts.unreported' : 'platform-fleet.work-starts.device.none')}
        </p>
      ) : (
        // the figures in one line that wraps, each label beside its value: a device with every reason of the hub keeps
        // its page as calm as one without waits (ADR-796)
        <dl className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1">
          <div className="flex min-w-0 items-baseline gap-1">
            <dt className="text-sm text-gray-700">{t('platform-fleet.work-starts.col.waiting')}:</dt>
            <dd>
              <Waits starts={starts} />
            </dd>
          </div>
          <div className="flex min-w-0 items-baseline gap-1">
            <dt className="text-sm text-gray-700">{t('platform-fleet.work-starts.col.oldest')}:</dt>
            <dd>
              <Oldest starts={starts} />
            </dd>
          </div>
          <div className="flex min-w-0 items-baseline gap-1">
            <dt className="text-sm text-gray-700">{t('platform-fleet.work-starts.col.reasons')}:</dt>
            <dd className="min-w-0">
              <Reasons reasons={starts.reasons} />
            </dd>
          </div>
        </dl>
      )}
      <p className="text-sm text-gray-700" data-testid="platform-fleet.device.work-starts.own-queue">
        {local === null
          ? t('platform-fleet.work-starts.device.own-queue-unreported')
          : t('platform-fleet.work-starts.device.own-queue', { count: units.number(local) })}
      </p>
    </section>
  );
}
