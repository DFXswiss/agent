// Every device of an organization, the list page `/o/:org/devices/all` of the page "Devices" (06-web.md section 7.3):
// the newest device first, each with its presence, kind, memory, last contact, workgroups and the admin's row menu; its
// name leads to its page. The hub's list comes in pages of 200 while the reader scrolls: until it is whole the rows are
// the devices the loaded pages name, then every device of the verified log is listed, one the hub does not name with
// its presence unknown (`listedRows`). Any other order than the newest first is one of the whole list, which is read to
// its end while such an order is chosen (`useWholeList`). `?state=retired` (an admin's) lists the retired devices the organization still
// has to remove instead (ADR-1006), filtered by the hub.
import '../../../core/i18n/lazy/devices';
import { useCallback, useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  type DeviceQuery,
  type DeviceRow,
  deviceRows,
  type HubDevice,
  listedRows,
  type RetiredDevice,
  retiredOrgDevices,
} from '../../../core/org/devices';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { RowMenu } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { sameValue } from '../members/lists';
import { PagedNotes } from '../members/PagedNotes';
import { CapacityCell, PresenceCell, SeenCell, workgroupNames } from './cells';
import { type CardContext, deviceActions, devicePresence, type Presence } from './DeviceCard';
import { DeviceDialogs, DevicesClosed, useDeviceOrg, useHubDevices } from './device-org';
import { deviceAttributes } from './DeviceTable';
import { deviceName } from './parts';
import { devicePath, devicesPath, RETIRED_STATE, STATE_KEY } from './paths';

const EVERY: DeviceQuery = {};
const RETIRED: DeviceQuery = { retired: 'only', kind: 'org' };

const NO_HUB: readonly HubDevice[] = [];
const NO_FILTERS: readonly FilterDef[] = [];

/** A device of the list: one of the organization, or a retired one its admins still have to remove. */
type Entry =
  | { readonly kind: 'device'; readonly org: string; readonly row: DeviceRow; readonly context: CardContext }
  | {
      readonly kind: 'retired';
      readonly row: DeviceRow;
      readonly retired: RetiredDevice['retired'];
      readonly onRemove: (row: DeviceRow) => void;
    };

const entryKey = (entry: Entry) => entry.row.id;
const attributesOf = (entry: Entry) =>
  entry.kind === 'device'
    ? deviceAttributes(entry.row)
    : { 'data-testid': 'devices.retired.item', 'data-device': entry.row.id };

/** The order of the states: what works first, what is unknown last. */
const PRESENCES: readonly Presence[] = ['online', 'limited', 'offline', 'unknown'];
const byPresence = (a: Entry, b: Entry): number =>
  PRESENCES.indexOf(devicePresence(a.row.hub)) - PRESENCES.indexOf(devicePresence(b.row.hub));
/** The highest memory use first, a device the hub does not name last. */
const byCapacity = (a: Entry, b: Entry): number =>
  (b.row.hub?.memory_use.used_mib ?? -1) - (a.row.hub?.memory_use.used_mib ?? -1);
/** The device seen last first, one never seen last. */
const seenAt = ({ row }: Entry): number => Date.parse(row.hub?.last_seen_at ?? '') || 0;
const bySeen = (a: Entry, b: Entry): number => seenAt(b) - seenAt(a);

const LINE = 'flex min-w-0 items-start gap-2';
const FACTS = 'flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-600';

function DeviceEntry({ entry }: { readonly entry: Extract<Entry, { readonly kind: 'device' }> }) {
  const { t } = useI18n();
  const { org, row, context } = entry;
  const name = deviceName(t, row);
  const actions = deviceActions(t, row, context);
  return (
    <div className={LINE}>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-x-4">
          <Link
            className="inline-flex min-h-11 min-w-0 items-center font-semibold text-gray-900 underline [overflow-wrap:anywhere]"
            to={devicePath(org, row.id)}
            data-testid="devices.item.name"
          >
            {name}
          </Link>
          <PresenceCell row={row} />
        </div>
        <div className={FACTS}>
          <span data-testid="devices.item.kind-word">{t(`devices.kind.${row.kind}`)}</span>
          <CapacityCell row={row} />
          <SeenCell row={row} />
          <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="devices.item.workgroups">
            {workgroupNames(t, row, context.names)}
          </span>
        </div>
      </div>
      {actions.length > 0 && <RowMenu name={name} items={actions} testId="devices.item.menu" />}
    </div>
  );
}

function RetiredEntry({ entry }: { readonly entry: Extract<Entry, { readonly kind: 'retired' }> }) {
  const { t } = useI18n();
  const { row, retired, onRemove } = entry;
  const name = deviceName(t, row);
  return (
    <div className={LINE}>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="font-semibold [overflow-wrap:anywhere]" data-testid="devices.retired.name">
          {name}
        </span>
        <div className={FACTS}>
          <TimeLabel at={Date.parse(retired.at)} testId="devices.retired.time" />
          <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="devices.retired.reason">
            {t('devices.retired.reason', { reason: retired.reason })}
          </span>
        </div>
      </div>
      <RowMenu
        name={name}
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
    </div>
  );
}

function EntryRow({ item }: RowProps<Entry>) {
  return item.kind === 'device' ? <DeviceEntry entry={item} /> : <RetiredEntry entry={item} />;
}

export function AllDevicesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, error, locale } = useI18n();
  const view = useDeviceOrg(org, true);
  const { state, verified, labels, admin, context, setOpen } = view;
  const [chosen] = useQueryParam(STATE_KEY);
  // the removals are the admins' (members who are no admins see nothing of them)
  const retired = admin && chosen === RETIRED_STATE;
  const hub = useHubDevices(org, view.head, retired ? RETIRED : EVERY, !retired);
  const onRemove = useCallback((row: DeviceRow) => setOpen({ kind: 'unpair', row }), [setOpen]);
  const hubRows = hub.rows ?? NO_HUB;
  const items = useMemo((): readonly Entry[] => {
    if (state === null) return [];
    if (retired)
      return retiredOrgDevices(state, verified, hubRows, labels).map((found) => ({
        kind: 'retired',
        ...found,
        onRemove,
      }));
    return listedRows(deviceRows(state, verified, hubRows, labels), hub.more).map((row) => ({
      kind: 'device',
      org,
      row,
      context,
    }));
  }, [state, retired, verified, hubRows, labels, hub.more, org, context, onRemove]);
  const text = useCallback(
    ({ row }: Entry) => `${deviceName(t, row)} ${workgroupNames(t, row, context.names)}`,
    [t, context.names],
  );
  const filters = useMemo(
    (): readonly FilterDef[] =>
      admin
        ? [
            {
              key: STATE_KEY,
              label: t('devices.column.state'),
              emptyLabel: t('devices.filter.in-use'),
              options: [{ value: RETIRED_STATE, label: t('devices.filter.retired') }],
            },
          ]
        : NO_FILTERS,
    [t, admin],
  );
  // the orders of the facts a row shows; a retired device shows its name and its retirement alone
  const sorts = useMemo((): readonly SortDef<Entry>[] => {
    const both: readonly SortDef<Entry>[] = [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      { id: 'name', label: t('devices.column.name'), compare: byText(({ row }) => deviceName(t, row), locale) },
    ];
    if (retired) return both;
    return [
      ...both,
      {
        id: 'kind',
        label: t('devices.column.kind'),
        compare: byText(({ row }) => t(`devices.kind.${row.kind}`), locale),
      },
      { id: 'state', label: t('devices.column.state'), compare: byPresence },
      { id: 'capacity', label: t('devices.column.capacity'), compare: byCapacity },
      { id: 'seen', label: t('devices.column.seen'), compare: bySeen },
      {
        id: 'workgroups',
        label: t('devices.workgroups'),
        compare: byText(({ row }) => workgroupNames(t, row, context.names), locale),
      },
    ];
  }, [t, locale, retired, context.names]);
  useWholeList(sorts, hub.paging);
  if (state === null || !view.member) return <DevicesClosed view={view} />;
  const failure = hub.code !== null && (
    <p role="alert" className="text-red-800" data-testid="devices.error" data-code={hub.code}>
      {error(hub.code).title}
    </p>
  );
  const none = hub.rows === null ? 'devices.loading' : retired ? 'devices.retired.none' : 'devices.empty';
  return (
    <>
      <FullListPage<Entry>
        listId="devices"
        title={t(retired ? 'devices.retired.title' : 'devices.title')}
        back={{ to: devicesPath(org), label: t('devices.title') }}
        {...((failure !== false || hub.truncated) && {
          intro: (
            <>
              {failure}
              <PagedNotes list={hub} note="devices.truncated" testId="devices" />
            </>
          ),
        })}
        filters={filters}
        filteredByHub
        items={items}
        getKey={entryKey}
        Row={EntryRow}
        same={sameValue}
        rowAttributes={attributesOf}
        text={text}
        sorts={sorts}
        ready={hub.rows !== null}
        empty={
          hub.rows === null && hub.code !== null ? null : (
            <p className="text-gray-600" data-testid={none}>
              {t(none)}
            </p>
          )
        }
        hasMore={hub.paging.hasMore}
        loading={hub.paging.loading}
        failed={hub.paging.failed}
        onLoadMore={hub.paging.loadMore}
        testId="devices.all"
      />
      <DeviceDialogs view={view} />
    </>
  );
}
