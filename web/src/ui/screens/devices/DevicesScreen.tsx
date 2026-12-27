// Devices of an organization (06-web.md section 7.3, route `/o/:org/devices`, right org:member, edit: admin): the one
// place of a device (ADR-760, ADR-642). The list is the verified log's (labels from `device.profile`, kind, assigned
// workgroups) with what the hub reports and what the monitoring overview measured. In the DFX Work design the devices
// are a card table (`DeviceTable.tsx`: name, the ring Online / Limited / Offline, the capacity meter, CPU, memory, VMs,
// sessions, last seen, the row menu); a device's name opens its detail, the dialog with its one card
// (`DeviceCard.tsx`): online, last seen, agent version, the memory, CPU and disk bars, the Limited ring's reason and its
// (i) (`Capacity.tsx`, 03-api.md section 4.6.2), network, uptime, the prepared VMs, the drill-down to the
// VMs of the user's workgroups with their sessions and work VMs, and the charts. The hub list is read again whenever the
// verified log changes (a device enrolled live, an assignment) and every `POLL_MS` for presence – only while the tab is
// visible (a hidden tab spends no requests of the rate limit); it reads again when it is shown. The overview is read and
// kept live as on the monitoring pages (`monitoring/view.tsx`).
//
// A card shows its workgroups or "Whole organization" (ADR-075 section 5, from the verified log) and the capacity details
// the runner reports (CPUs, free disk, running VMs, active sessions and the limits), each only where no bar names it.
//
// Admins get the controls: add an org device (the page head's one primary action, a dialog), assign a platform device
// (the secondary action beside it, only with platform access, ADR-026 – else the reason from the error catalog,
// `platform_access_denied`, above the list), the open device invitations below the list, and in each card's row menu:
// assign an org device to a further
// workgroup, assign a device to the whole organization and remove it from there (rotation batch), unassign (rotation
// batch), unpair (rotation batch) and rename. Controls the user's verified rights do not
// allow are not rendered (section 1.2).
//
// A device a platform operator retired (ADR-1006) is in no card and no count; for an admin a notice above the list
// names each retired org device that is still a member, with "Remove from the organization" - the unpair dialog.
//
// The table renders at most `MAX_ROWS` rows (ADR-086 section 1); the detail's card and the rows of its open VMs are one
// `WindowedList` (at most `DEVICE_MAX_ROWS`), memoized on their content. The hub's list is read page by page (pages of 200, newest enrolment first): while older pages exist
// the rows end with the last device the loaded pages name and reading on brings the next page (`listedRows`); the log
// change and the presence poll read the whole loaded range again (one request per loaded page), so every shown row has
// current presence. A capped answer of an old hub says so.
import '../../../core/i18n/lazy/devices';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import type { ListPaging } from '../../../core/lists/window';
import type { MonitoredDevice } from '../../../core/monitoring/overview';
import { submitBatch } from '../../../core/org/batch';
import {
  canAssignToOrg,
  canManageDevices,
  DEVICE_PROFILE,
  deviceRows,
  type DeviceRow,
  hasPlatformAccess,
  type HubDevice,
  listedRows,
  loadOrgDevices,
  type RetiredDevice,
  retiredOrgDevices,
  selectDeviceLabels,
  unassignOrgPlan,
  unassignPlan,
  unpairPlan,
} from '../../../core/org/devices';
import { keyRing } from '../../../core/org/batch';
import { labelUnnamedDevicesOnce } from '../../../core/org/device-names';
import { pullOnce } from '../../../core/tasks/pull';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { type RowAttributes, type RowProps, WindowedList } from '../../lists/WindowedList';
import { ActionDialog, BUTTON } from '../members/ActionDialog';
import { PAGE, sameValue } from '../members/lists';
import { PagedNotes } from '../members/PagedNotes';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { type TreeActions, TreeContext, TreeRowView, treeRowAttributes } from '../monitoring/rows';
import {
  chartsKey,
  deviceChildren,
  sameRow,
  staleAt,
  treeBuilder,
  type TreeInput,
  type TreeRow,
  vmsKey,
} from '../monitoring/tree';
import { useUnits } from '../monitoring/units';
import { OverviewNotes, useMonitoringData } from '../monitoring/view';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { Dialog } from '../members/Dialog';
import { AddDeviceDialog, DeviceInvites } from './AddDevice';
import { DeviceTable } from './DeviceTable';
import { cardAttributes, type CardContext, type CardRow, DeviceCard, type Open } from './DeviceCard';
import { AssignOrgDialog, AssignPlatformDialog, AssignToWorkgroupDialog, RenameDialog } from './dialogs';
import { deviceName } from './parts';
import { Page, PageHead } from '../../calm/Page';

export type { Open } from './DeviceCard';

/** Presence is re-read this often (the hub's online window is 30 s). */
export const POLL_MS = 15_000;

const hubKey = (row: HubDevice) => row.device_id;

/**
 * The hub's device list page by page (`usePagedList`, pages of 200), read again on every log change and every
 * `POLL_MS` while visible (module comment): a re-read covers the pages loaded so far, so reading on keeps the presence
 * of the older devices current as well.
 */
function useHubDevices(org: string, head: string | null): PagedList<HubDevice> {
  const { app } = useAppEnv();
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const visible = () => document.visibilityState === 'visible';
    const timer = setInterval(() => {
      if (visible()) setTick((n) => n + 1);
    }, POLL_MS);
    const shown = () => {
      if (visible()) setTick((n) => n + 1);
    };
    document.addEventListener('visibilitychange', shown);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', shown);
    };
  }, []);
  const read = useCallback((before: string | null) => loadOrgDevices(app.tasks, org, before), [app, org]);
  return usePagedList(read, hubKey, `${head}/${tick}`, head !== null);
}

const NO_HUB: readonly HubDevice[] = [];

/** A row of the device list: a device card, or a row of the VMs below an open card. */
export type DeviceListRow = CardRow | TreeRow;

/**
 * The rows of the list: per device its card (with what the overview measured of it; `input` null while the overview is
 * not loaded) and, while the card is open, the rows of the VMs of the user's workgroups on it (`deviceChildren`) – "No
 * VMs" for a device the overview does not list.
 */
export function deviceListRows(
  rows: readonly DeviceRow[],
  context: CardContext,
  input: TreeInput | null,
): DeviceListRow[] {
  const nodes = new Map((input?.tree.devices ?? []).map((node) => [node.device.device_id, node]));
  const build = input === null ? null : treeBuilder(input);
  const list: DeviceListRow[] = [];
  for (const row of rows) {
    const node = nodes.get(row.id);
    const monitored = node?.device ?? null;
    const open = input !== null && input.opened.has(vmsKey(row.id));
    list.push({
      kind: 'card',
      key: `d ${row.id}`,
      level: 0,
      row,
      context,
      monitored,
      count: input === null ? null : (node?.vms.length ?? 0),
      open,
      charts: input !== null && input.opened.has(chartsKey('device', row.id)),
      stale: monitored !== null && input !== null && staleAt(monitored, input.now),
    });
    if (!open || build === null) continue;
    deviceChildren(build, node ?? { device: { device_id: row.id, session_limit: null } as MonitoredDevice, vms: [] });
    list.push(...build.rows.splice(0));
  }
  return list;
}

function DeviceListRowView({ item }: RowProps<DeviceListRow>) {
  return item.kind === 'card' ? <DeviceCard card={item} /> : <TreeRowView item={item} />;
}

const listRowAttributes = (item: DeviceListRow): RowAttributes =>
  item.kind === 'card' ? cardAttributes(item) : treeRowAttributes(item);

/** Whether two builds of a row render the same: a card by the content of its device (a presence poll reads every hub
 *  row anew, so only a card whose content changed re-renders, `sameValue`), a VM row by its fields (`sameRow`). */
export const sameListRow = (a: DeviceListRow, b: DeviceListRow): boolean =>
  a.kind === 'card' || b.kind === 'card' ? sameValue(a, b) : sameRow(a, b);

const listRowKey = (item: DeviceListRow): string => item.key;

/** The most rows the device list renders: one page. A device card is a heavy row (its name line, presence and version,
 *  the section of measured values with its lock, the workgroups, the drill-downs and an admin's controls: about 50
 *  elements while closed), so the list sets its window from that weight, far below the 200 of a table (ADR-086 section
 *  1, "Weight, not only rows"; 06-web.md: heavy rows fewer): the devices of the volume data set measured 6 103 elements
 *  with 100 cards shown and up to 9 069 in the table window of 200, over the page budget of 6 000 (KOR-35). */
export const DEVICE_MAX_ROWS = PAGE;

/** The entries of the whole list while only the devices of the loaded pages are shown: every device of the log and the
 *  rows of the open cards (the list counts entries, a card and each row below it). */
export const listTotal = (devices: number, shown: number, items: number): number => devices + (items - shown);

/** The device cards with the rows of the open ones, newest device first, windowed; a poll re-renders only rows whose
 *  content changed. */
export function DeviceList(props: {
  readonly items: readonly DeviceListRow[];
  readonly actions: TreeActions;
  /** The hub's next page, and the number of all devices while only some are shown. */
  readonly paging?: ListPaging;
  readonly total?: number;
  /** Something stands below the list (a dialog's button): rows come on request only (`WindowedList`, an open place). */
  readonly byHand?: boolean;
}) {
  const { items, actions, paging, total, byHand = false } = props;
  return (
    <TreeContext.Provider value={actions}>
      <WindowedList
        listId="devices"
        items={items}
        getKey={listRowKey}
        Row={DeviceListRowView}
        same={sameListRow}
        newest="start"
        page={PAGE}
        maxRows={DEVICE_MAX_ROWS}
        byHand={byHand}
        testId="devices.list"
        newestLabel="devices.list.top"
        rowAttributes={listRowAttributes}
        rowHeight="lg"
        {...(paging !== undefined && {
          hasMore: paging.hasMore,
          loading: paging.loading,
          failed: paging.failed,
          onLoadMore: paging.loadMore,
        })}
        {...(total !== undefined && { total })}
      />
    </TreeContext.Provider>
  );
}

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

/** The retired devices the notice names at most at a time; the rest is counted and follows once these are removed. */
export const RETIRED_SHOWN = 5;

/** For an admin: each retired org device that is still a member (ADR-1006 section 4) with its name, who retired it,
 *  when and why, and the one action that removes it - the "Unpair" of its card with its confirmation. At most
 *  `RETIRED_SHOWN` at a time, so the notice stays small above the list. */
export function RetiredNotices(props: {
  readonly items: readonly RetiredDevice[];
  readonly onRemove: (row: DeviceRow) => void;
}) {
  const { t } = useI18n();
  const units = useUnits();
  const { onRemove } = props;
  const columns = useMemo(
    (): readonly Column<RetiredDevice>[] => [
      // the prototype's columns: the device (its retirement's reason as the name's tooltip), when it was retired, menu
      {
        id: 'name',
        header: t('devices.retired.column.device'),
        kind: 'title',
        sortable: true,
        sortValue: ({ row }) => deviceName(t, row),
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
        sortable: true,
        numeric: true,
        sortValue: ({ retired }) => Date.parse(retired.at),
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
  const shown = props.items.slice(0, RETIRED_SHOWN);
  const rest = props.items.length - shown.length;
  return (
    <Card
      title={t('devices.retired.title')}
      // no number beside the title: the retired devices are those of the loaded pages of the device list (rule E-58)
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
        rows={shown}
        getKey={(item) => item.row.id}
        rowAttributes={(item) => ({ 'data-testid': 'devices.retired.item', 'data-device': item.row.id })}
        testId="devices.retired.rows"
      />
      {rest > 0 && (
        <p className="px-4 pb-4 text-sm text-gray-600" data-testid="devices.retired.more">
          {t('devices.retired.more', { count: units.number(rest) })}
        </p>
      )}
    </Card>
  );
}

const NO_RETIRED: readonly RetiredDevice[] = [];

export function DevicesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const labels = useStore(selectDeviceLabels(org), app.store);
  // the verified platform log (grants and certifications re-render the screen)
  const verified = useStore((s) => s.orgs.platform?.state ?? null, app.store);
  const monitoring = useMonitoringData();
  const ready = state !== null;
  useEffect(() => {
    if (!ready) return;
    pullOnce(app.tasks, org, org, { kinds: [DEVICE_PROFILE] }).catch(() => 0);
    // an admin's client labels the devices without a label here, once per org and sign-in
    void labelUnnamedDevicesOnce(app.tasks, org);
  }, [app, org, ready]);
  // the platform log is verified by the log job of an org; a fresh session may not have run it yet
  const platformMissing = ready && verified === null;
  useEffect(() => {
    if (platformMissing) app.tasks.refreshLog(org).catch(() => false);
  }, [app, org, platformMissing]);
  const hub = useHubDevices(org, state === null ? null : state.head);
  const [open, setOpen] = useState<Open | null>(null);
  // rebuilt when the log, the platform log, the hub's list or the labels change, not on every render
  const hubRows = hub.rows ?? NO_HUB;
  const all = useMemo(
    () => (state === null ? [] : deviceRows(state, verified, hubRows, labels)),
    [state, verified, hubRows, labels],
  );
  const rows = useMemo(() => listedRows(all, hub.more), [all, hub.more]);
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const admin = member && canManageDevices(state, userId!);
  // the removals the admins owe for retired org devices (members who are no admins see nothing of it)
  const retired = useMemo(
    () => (admin ? retiredOrgDevices(state!, verified, hubRows, labels) : NO_RETIRED),
    [admin, state, verified, hubRows, labels],
  );
  const toOrg = admin && canAssignToOrg(state!, keyRing(app.store, org));
  const names = directory.workgroups;
  const context = useMemo((): CardContext => ({ admin, toOrg, names, onOpen: setOpen }), [admin, toOrg, names]);
  const input = monitoring.input;
  // the device whose detail is open (the dialog the table's name opens): its card and the rows of its open VMs
  const [detail, setDetail] = useState<string | null>(null);
  const detailRow = detail === null ? null : (rows.find((row) => row.id === detail) ?? null);
  const items = useMemo(
    () => (detailRow === null ? [] : deviceListRows([detailRow], { ...context, detail: true }, input)),
    [detailRow, context, input],
  );
  const onDetail = useCallback((row: DeviceRow) => setDetail(row.id), []);
  if (state === null)
    return (
      <p className="p-4" data-testid="devices.loading">
        {t('devices.loading')}
      </p>
    );
  if (!member)
    return (
      <p className="p-4" data-testid="devices.not-found">
        {t('devices.not-found')}
      </p>
    );
  const close = () => setOpen(null);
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
  return (
    <Page head={<PageHead title={t('devices.title')} tools={tools} />} testId="devices.screen">
      {platform === false && <PlatformDenied />}
      {hub.code !== null && (
        <p role="alert" className="text-red-800" data-testid="devices.error" data-code={hub.code}>
          {error(hub.code).title}
        </p>
      )}
      {all.length === 0 && (
        <p className="text-gray-600" data-testid="devices.empty">
          {t('devices.empty')}
        </p>
      )}
      <PagedNotes list={hub} note="devices.truncated" testId="devices" />
      {(rows.length > 0 || hub.more) && (
        <DeviceTable rows={rows} context={context} onDetail={onDetail} paging={hub.paging} />
      )}
      {detailRow !== null && (
        <Dialog
          title={deviceName(t, detailRow)}
          testId="devices.detail"
          onClose={() => setDetail(null)}
          dismiss={t('devices.close')}
        >
          {/* the measured values' state (not loaded, stale) belongs to them: in the detail, not above the table */}
          <OverviewNotes view={monitoring} />
          <DeviceList items={items} actions={monitoring.actions} byHand />
        </Dialog>
      )}
      {admin && <DeviceInvites org={org} state={state} directory={directory} />}
      {/* the prototype's card "Retired devices" below the invitations */}
      <RetiredNotices items={retired} onRemove={(row) => setOpen({ kind: 'unpair', row })} />
      {open?.kind === 'add' && <AddDeviceDialog org={org} state={state} directory={directory} onClose={close} />}
      {open?.kind === 'assign' && (
        <AssignPlatformDialog org={org} state={state} directory={directory} onClose={close} />
      )}
      {open?.kind === 'to-wg' && (
        <AssignToWorkgroupDialog org={org} row={open.row} state={state} directory={directory} onClose={close} />
      )}
      {open?.kind === 'rename' && <RenameDialog org={org} row={open.row} onClose={close} />}
      {open?.kind === 'assign-org' && <AssignOrgDialog org={org} row={open.row} onClose={close} />}
      {open?.kind === 'unassign-org' && (
        <ActionDialog
          title={t('devices.unassign-org.title', { name: deviceName(t, open.row) })}
          testId="devices.unassign-org"
          confirmLabel={t('devices.unassign-org.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, unassignOrgPlan(open.row.id), progress)}
          onDone={close}
          onClose={close}
        >
          <p>{t('devices.unassign-org.body')}</p>
        </ActionDialog>
      )}
      {open?.kind === 'unassign' && (
        <ActionDialog
          title={t('devices.unassign.title', {
            name: deviceName(t, open.row),
            wg: directory.workgroups.get(open.wg) ?? t('devices.wg.unnamed'),
          })}
          testId="devices.unassign"
          confirmLabel={t('devices.unassign.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, unassignPlan(open.row.id, open.wg), progress)}
          onDone={close}
          onClose={close}
        >
          <p>{t('devices.unassign.body')}</p>
        </ActionDialog>
      )}
      {open?.kind === 'unpair' && (
        <ActionDialog
          title={t('devices.unpair.title', { name: deviceName(t, open.row) })}
          testId="devices.unpair"
          confirmLabel={t('devices.unpair.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, unpairPlan(open.row.id), progress)}
          onDone={close}
          onClose={close}
        >
          <p>{t('devices.unpair.body')}</p>
        </ActionDialog>
      )}
    </Page>
  );
}
