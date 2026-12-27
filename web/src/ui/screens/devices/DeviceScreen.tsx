// One device of an organization with every VM of the user's workgroups on it, the page `/o/:org/devices/:device` below
// the page "Devices" (06-web.md section 7.3): its card (`DeviceDetail.tsx`, the one place of its values) above the list
// of its VMs, each opening its sessions and their work VMs (`monitoring/tree.ts`). `?vm=` shows one VM with its
// sessions open: there the link "Show all" below the sessions of a VM leads. The device is the verified log's; the hub's
// list, which has no read of one device, is read on until it names it.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/monitoring';
import { useEffect, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { DeviceNode } from '../../../core/monitoring/overview';
import { type DeviceQuery, deviceRows, type HubDevice } from '../../../core/org/devices';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import { TreeContext, TreeRowView, treeRowAttributes } from '../monitoring/rows';
import {
  deviceChildren,
  rowKey,
  sameRow,
  sessionsKey,
  treeBuilder,
  type TreeInput,
  type TreeRow,
} from '../monitoring/tree';
import { OverviewNotes, useMonitoringData } from '../monitoring/view';
import { DeviceDialogs, DevicesClosed, useDeviceOrg, useHubDevices } from './device-org';
import { cardOf, DeviceHead } from './DeviceDetail';
import { deviceName } from './parts';
import { devicesPath, VM_KEY } from './paths';

const EVERY: DeviceQuery = {};
const NO_HUB: readonly HubDevice[] = [];
const NO_FILTERS: readonly FilterDef[] = [];

/** The rows of the VMs of `node`, or of the one VM `vm` with its sessions open; none for a device without a VM. */
export function vmRows(input: TreeInput, node: DeviceNode, vm: string): TreeRow[] {
  const vms = vm === '' ? node.vms : node.vms.filter((found) => found.vm.vm_id === vm);
  if (vms.length === 0) return [];
  const build = treeBuilder(vm === '' ? input : { ...input, opened: new Set([...input.opened, sessionsKey(vm)]) });
  deviceChildren(build, { ...node, vms });
  return build.rows;
}

export function DeviceScreen() {
  const { org, device } = useParams() as { readonly org: string; readonly device: string };
  const { t, error } = useI18n();
  const view = useDeviceOrg(org);
  const { state, verified, labels, context } = view;
  const monitoring = useMonitoringData();
  const { input } = monitoring;
  const [vm] = useQueryParam(VM_KEY);
  const hub = useHubDevices(org, view.head, EVERY, true);
  const hubRows = hub.rows ?? NO_HUB;
  const rows = useMemo(
    () => (state === null ? [] : deviceRows(state, verified, hubRows, labels)),
    [state, verified, hubRows, labels],
  );
  const row = rows.find((found) => found.id === device) ?? null;
  // the hub has no read of one device: a device enrolled long ago stands on a further page of its list
  const { hasMore, loading, failed, loadMore } = hub.paging;
  const missing = row !== null && row.hub === null;
  useEffect(() => {
    if (missing && hasMore && !loading && !failed) loadMore();
  }, [missing, hasMore, loading, failed, loadMore]);
  const node = useMemo(
    () => input?.tree.devices.find((found) => found.device.device_id === device) ?? null,
    [input, device],
  );
  const items = useMemo(() => (input === null || node === null ? [] : vmRows(input, node, vm)), [input, node, vm]);
  const filters = useMemo(
    (): readonly FilterDef[] =>
      node === null || node.vms.length < 2
        ? NO_FILTERS
        : [
            {
              key: VM_KEY,
              label: t('devices.vms.filter'),
              options: node.vms.map((found) => ({ value: found.vm.vm_id, label: found.vm.vm_id })),
            },
          ],
    [t, node],
  );
  const card = useMemo(
    () => (row === null ? null : cardOf(row, { ...context, detail: true, whole: true }, input)),
    [row, context, input],
  );
  if (state === null || !view.member) return <DevicesClosed view={view} />;
  if (row === null || card === null)
    return (
      <p className="p-4" data-testid="devices.device.not-found">
        {t('devices.device.not-found')}
      </p>
    );
  return (
    <TreeContext.Provider value={monitoring.actions}>
      <FullListPage<TreeRow>
        listId="devices.vms"
        title={t('devices.vms.title', { name: deviceName(t, row) })}
        back={{ to: devicesPath(org), label: t('devices.title') }}
        intro={
          <>
            {hub.code !== null && (
              <p role="alert" className="text-red-800" data-testid="devices.error" data-code={hub.code}>
                {error(hub.code).title}
              </p>
            )}
            <DeviceHead card={card} />
            {/* the measured values' state (not loaded, stale), as in the dialog of the page "Devices" */}
            <OverviewNotes view={monitoring} />
          </>
        }
        filters={filters}
        items={items}
        getKey={rowKey}
        Row={TreeRowView}
        same={sameRow}
        rowAttributes={treeRowAttributes}
        ready={input !== null}
        empty={
          input === null ? (
            monitoring.entry.status === 'loading' && (
              <p className="text-gray-600" role="status" data-testid="monitoring.loading">
                {t('monitoring.loading')}
              </p>
            )
          ) : (
            <p className="text-gray-600" data-testid="monitoring.device.no-vms" data-device={device}>
              {t('monitoring.vms.none')}
            </p>
          )
        }
        testId="devices.vms"
      />
      <DeviceDialogs view={view} />
    </TreeContext.Provider>
  );
}
