// Every VM of the user's workgroups on one device, the list page `/o/:org/devices/:device/vms` of the page of the device
// (06-web.md section 7.3): each opens its first ten sessions and their work VMs (`monitoring/tree.ts`), and "Show all"
// below them leads to `?vm=`, every session of that VM, or to `?session=`, every work VM of that session. Each list is
// read from the hub page by page (`core/monitoring/device.ts`): the overview of the organization names its most
// recently active sessions alone, so an older session and its work VMs would be on no page. The hub gives the VMs and
// the sessions the newest or the oldest first (`useHubView`); it stores no time of creation of a work VM, so those of a
// session keep the one order by ID.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  loadDeviceVms,
  loadSessionsOfVm,
  loadWorkvmsOfSession,
  type VmSession,
  withSessions,
} from '../../../core/monitoring/device';
import type {
  Entities,
  MonitoredDevice,
  MonitoredSession,
  MonitoredVm,
  MonitoredWorkvm,
} from '../../../core/monitoring/overview';
import { LIMIT } from '../../../core/org/pages';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useHubView } from '../../calm/useHubView';
import { useQueryParam } from '../../calm/useQuery';
import { useRetirements } from '../../hooks/useDeviceRound';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { TreeContext, TreeRowView, treeRowAttributes } from '../monitoring/rows';
import { type Cut, entryTexts, rowKey, sameRow, treeBuilder, type TreeInput, type TreeRow } from '../monitoring/tree';
import { POLL_MS, type TreeData } from '../monitoring/view';
import { DeviceGone, type DeviceOrg, DevicesClosed, HubFailure, useDeviceOrg, useOneDevice } from './device-org';
import { deviceName } from './parts';
import { devicePath, deviceVmsPath, SESSION_KEY, VM_KEY } from './paths';
import { openCode, OpenVm, type OpenVmReads, useOpenSessions, useShownTree } from './useDeviceDetail';

/** The rows of the VMs of the page, each with at most ten entries per opened level and the link to all (`cut`). */
export function vmRows(input: TreeInput, cut: Cut): TreeRow[] {
  const build = treeBuilder(input, cut);
  for (const node of [...input.tree.devices.flatMap((device) => device.vms), ...input.tree.vms]) build.vm(node, 1);
  return build.rows;
}

/** The rows of the sessions of one VM, each with its work VMs: those its page holds, and with `cut` the link to all of
 *  a session that has more. */
export function sessionRows(input: TreeInput, cut: Cut | null = null): TreeRow[] {
  const build = treeBuilder(input, cut);
  for (const item of input.tree.sessions) build.session(item, 1);
  return build.rows;
}

const vmId = (vm: MonitoredVm): string => vm.vm_id;
const sessionId = (row: VmSession): string => row.session.session_id;
const workvmId = (item: MonitoredWorkvm): string => item.workvm_id;

/** What every list shows of its pages. */
interface Shown {
  readonly title: string;
  readonly back: { readonly to: string; readonly label: string };
  readonly pages: Pick<PagedList<unknown>, 'rows' | 'code' | 'paging'>;
  readonly data: TreeData;
  readonly items: readonly TreeRow[];
  /** Why the sessions of an opened VM could not be read. */
  readonly openFailed: string | null;
  /** Why the hub's list of the devices could not be read. */
  readonly deviceFailed: string | null;
  readonly none: string;
  /** The orders the hub makes of the list; none of an older hub and of a list with one order. */
  readonly sorts?: readonly SortDef<TreeRow>[] | undefined;
  readonly reload: () => void;
}

const READ = { failed: 'devices.vms.failed', loading: 'monitoring.loading', testId: 'devices.vms' } as const;

function TreePage(props: Shown) {
  const { pages, data, items, openFailed } = props;
  const { t } = useI18n();
  const read = { answer: pages.rows, error: pages.code, reload: props.reload };
  const texts = useMemo(() => entryTexts(items), [items]);
  return (
    <TreeContext.Provider value={data.actions}>
      <FullListPage<TreeRow>
        listId="devices.vms"
        title={props.title}
        back={props.back}
        intro={
          <>
            <HubFailure code={props.deviceFailed} />
            <StaleFailure read={read} {...READ} />
            {openFailed !== null && (
              <p className="text-red-800" role="alert" data-testid="monitoring.error">
                {t('monitoring.failed', { code: openFailed })}
              </p>
            )}
          </>
        }
        items={items}
        getKey={rowKey}
        Row={TreeRowView}
        same={sameRow}
        rowAttributes={treeRowAttributes}
        text={(row) => texts.get(row.key)!}
        // a VM stands with the rows of its opened sessions, so the rows are no number of either
        uncounted
        {...(props.sorts !== undefined && { sorts: props.sorts })}
        sortStays
        ready={pages.rows !== null && data.input !== null}
        empty={
          pages.rows === null ? (
            <ReadState read={read} {...READ} />
          ) : (
            <p className="text-gray-600" data-testid="devices.vms.none">
              {props.none}
            </p>
          )
        }
        hasMore={pages.paging.hasMore}
        loading={pages.paging.loading}
        failed={pages.paging.failed}
        onLoadMore={pages.paging.loadMore}
        testId="devices.vms"
      />
    </TreeContext.Provider>
  );
}

interface PageProps {
  readonly org: string;
  readonly device: string;
  readonly name: string;
  readonly deviceFailed: string | null;
}

/** Raised for every further read of a page, when a device was retired, and by hand. */
function useTurn(): readonly [number, () => void] {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const again = useCallback(() => setTurn((value) => value + 1), []);
  useFreshReload(app.store, again, POLL_MS);
  return [turn + useRetirements(app.store), again];
}

function VmsOfDevice({ org, device, name, deviceFailed }: PageProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [turn, again] = useTurn();
  const { view, took, controls } = useHubView<TreeRow>();
  const read = useCallback(
    (before: string | null) => loadDeviceVms(app.tasks, org, device, before, view).then(took),
    [app, org, device, view, took],
  );
  const pages = usePagedList<MonitoredVm, MonitoredDevice>(read, vmId, turn);
  const { rows, meta } = pages;
  const { sessions, codes, onSessions, onFailed } = useOpenSessions();
  const entities = useMemo(
    (): Entities | null =>
      rows === null
        ? null
        : withSessions({ devices: meta === null ? [] : [meta], vms: rows, sessions: [], workvms: [] }, sessions),
    [rows, meta, sessions],
  );
  const data = useShownTree(org, entities);
  const { input, openVms } = data;
  const items = useMemo(
    () =>
      input === null
        ? []
        : vmRows(input, { most: OVERVIEW_LIMIT, to: (vm, session) => deviceVmsPath(org, device, vm, session) }),
    [input, org, device],
  );
  const reads: OpenVmReads = { openVms, turn, onSessions, onFailed };
  return (
    <>
      {openVms.map((vm) => (
        <OpenVm key={vm} org={org} vm={vm} data={reads} />
      ))}
      <TreePage
        title={t('devices.vms.title', { name })}
        back={{ to: devicePath(org, device), label: name }}
        pages={pages}
        data={data}
        items={items}
        openFailed={openCode(openVms, codes)}
        deviceFailed={deviceFailed}
        none={t('monitoring.vms.none')}
        sorts={controls.sorts}
        reload={again}
      />
    </>
  );
}

function SessionsOfVm({ org, device, vm, name, deviceFailed }: PageProps & { readonly vm: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [turn, again] = useTurn();
  const { view, took, controls } = useHubView<TreeRow>();
  const read = useCallback(
    (before: string | null) => loadSessionsOfVm(app.tasks, org, vm, before, view).then(took),
    [app, org, vm, view, took],
  );
  const pages = usePagedList(read, sessionId, turn);
  const { rows } = pages;
  const entities = useMemo(
    (): Entities | null =>
      rows === null
        ? null
        : {
            devices: [],
            vms: [],
            sessions: rows.map((row) => row.session),
            workvms: rows.flatMap((row) => row.workvms),
          },
    [rows],
  );
  const data = useShownTree(org, entities);
  const { input } = data;
  const items = useMemo(
    () =>
      input === null
        ? []
        : sessionRows(input, { most: LIMIT, to: (on, session) => deviceVmsPath(org, device, on, session) }),
    [input, org, device],
  );
  return (
    <TreePage
      title={t('devices.vms.sessions', { vm })}
      back={{ to: deviceVmsPath(org, device, null), label: t('devices.vms.title', { name }) }}
      sorts={controls.sorts}
      pages={pages}
      data={data}
      items={items}
      openFailed={null}
      deviceFailed={deviceFailed}
      none={t('devices.vms.sessions.none')}
      reload={again}
    />
  );
}

/** Every work VM of one session below the session itself; `vm` is the VM whose list led here, null without one. */
function WorkvmsOfSession(props: PageProps & { readonly vm: string | null; readonly session: string }) {
  const { org, device, name, vm, session, deviceFailed } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [turn, again] = useTurn();
  const read = useCallback(
    (before: string | null) => loadWorkvmsOfSession(app.tasks, org, session, before),
    [app, org, session],
  );
  const pages = usePagedList<MonitoredWorkvm, MonitoredSession>(read, workvmId, turn);
  const { rows, meta } = pages;
  const entities = useMemo(
    // the hub names the session with every page of its work VMs
    (): Entities | null =>
      rows === null || meta === null ? null : { devices: [], vms: [], sessions: [meta], workvms: rows },
    [rows, meta],
  );
  const data = useShownTree(org, entities);
  const { input } = data;
  const items = useMemo(() => (input === null ? [] : sessionRows(input)), [input]);
  return (
    <TreePage
      title={t('devices.vms.workvms')}
      back={{
        to: deviceVmsPath(org, device, vm),
        label: vm === null ? t('devices.vms.title', { name }) : t('devices.vms.sessions', { vm }),
      }}
      pages={pages}
      data={data}
      items={items}
      openFailed={null}
      deviceFailed={deviceFailed}
      none={t('devices.vms.sessions.none')}
      reload={again}
    />
  );
}

export function DeviceVmsScreen() {
  const { org, device } = useParams() as { readonly org: string; readonly device: string };
  const view: DeviceOrg = useDeviceOrg(org);
  const { t } = useI18n();
  const { row, retired, code } = useOneDevice(view, device);
  const [vm] = useQueryParam(VM_KEY);
  const [session] = useQueryParam(SESSION_KEY);
  if (view.state === null || !view.member) return <DevicesClosed view={view} />;
  if (row === null) return <DeviceGone retired={retired} />;
  const page: PageProps = { org, device, name: deviceName(t, row), deviceFailed: code };
  if (session !== '') return <WorkvmsOfSession key={session} {...page} vm={vm === '' ? null : vm} session={session} />;
  return vm === '' ? <VmsOfDevice key={device} {...page} /> : <SessionsOfVm key={vm} {...page} vm={vm} />;
}
