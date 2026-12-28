// Every VM of the user's workgroups on one device, the list page `/o/:org/devices/:device/vms` of the page of the device
// (06-web.md section 7.3): each opens its sessions and their work VMs (`monitoring/tree.ts`). `?vm=` shows one VM with
// its sessions open: there the link "Show all" below the sessions of a VM leads.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/monitoring';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { DeviceNode } from '../../../core/monitoring/overview';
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
import { DeviceGone, DevicesClosed, HubFailure, useDeviceOrg, useOneDevice } from './device-org';
import { deviceName } from './parts';
import { devicePath, VM_KEY } from './paths';

const NO_FILTERS: readonly FilterDef[] = [];

/** The rows of the VMs of `node`, or of the one VM `vm` with its sessions open; none for a device without a VM. */
export function vmRows(input: TreeInput, node: DeviceNode, vm: string): TreeRow[] {
  const vms = vm === '' ? node.vms : node.vms.filter((found) => found.vm.vm_id === vm);
  if (vms.length === 0) return [];
  const build = treeBuilder(vm === '' ? input : { ...input, opened: new Set([...input.opened, sessionsKey(vm)]) });
  deviceChildren(build, { ...node, vms });
  return build.rows;
}

export function DeviceVmsScreen() {
  const { org, device } = useParams() as { readonly org: string; readonly device: string };
  const { t } = useI18n();
  const view = useDeviceOrg(org);
  const { row, code } = useOneDevice(view, device);
  const monitoring = useMonitoringData();
  const { input } = monitoring;
  const [vm] = useQueryParam(VM_KEY);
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
  if (view.state === null || !view.member) return <DevicesClosed view={view} />;
  if (row === null) return <DeviceGone />;
  const name = deviceName(t, row);
  return (
    <TreeContext.Provider value={monitoring.actions}>
      <FullListPage<TreeRow>
        listId="devices.vms"
        title={t('devices.vms.title', { name })}
        back={{ to: devicePath(org, device), label: name }}
        intro={
          <>
            <HubFailure code={code} />
            {/* the measured values' state (not loaded, cut) */}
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
    </TreeContext.Provider>
  );
}
