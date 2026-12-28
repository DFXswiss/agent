// The detail of one device (06-web.md section 7.3): its card (`DeviceCard.tsx`) with the rows of the VMs of the user's
// workgroups below it. In the dialog the device table opens, each opened level - the VMs, the sessions of a VM, the work
// VMs of a session - reads and shows its first ten entries (`useDeviceDetail.ts`) and one link with the hub's number to
// the page of the device, which lists every one (`DeviceScreen.tsx`); that page shows the card alone above its list
// (`DeviceHead`). A poll re-renders only a row whose content changed.
import '../../../core/i18n/lazy/monitoring';
import { memo, useMemo } from 'react';
import type { MonitoredDevice } from '../../../core/monitoring/overview';
import type { DeviceRow } from '../../../core/org/devices';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { sameValue } from '../members/lists';
import { TreeContext, TreeRowView, treeRowAttributes } from '../monitoring/rows';
import {
  chartsKey,
  type Cut,
  deviceChildren,
  sameRow,
  staleAt,
  treeBuilder,
  type TreeInput,
  type TreeRow,
  vmsKey,
} from '../monitoring/tree';
import { cardAttributes, type CardContext, type CardRow, DeviceCard } from './DeviceCard';
import { devicePath } from './paths';
import { type DeviceDetailData, useDeviceDetail, useVmSessions } from './useDeviceDetail';

/** A row of the detail: the device's card, or a row of the VMs below it while it is open. */
export type DetailRow = CardRow | TreeRow;

/** The card of a device with what the overview measured of it (`input` null while the overview is not loaded). */
export function cardOf(row: DeviceRow, context: CardContext, input: TreeInput | null): CardRow {
  const node = input?.tree.devices.find((found) => found.device.device_id === row.id);
  const monitored = node?.device ?? null;
  return {
    kind: 'card',
    key: `d ${row.id}`,
    level: 0,
    row,
    context,
    monitored,
    count: input === null ? null : (monitored?.vms_total ?? node?.vms.length ?? 0),
    open: input !== null && input.opened.has(vmsKey(row.id)),
    charts: input !== null && input.opened.has(chartsKey('device', row.id)),
    stale: monitored !== null && input !== null && staleAt(monitored, input.now),
  };
}

/** The rows of the detail: the card and, while it is open, the VMs of the user's workgroups on the device, at most ten
 *  entries per opened level (`Cut`) - "No VMs" for a device the overview does not list. */
export function detailRows(org: string, row: DeviceRow, context: CardContext, input: TreeInput | null): DetailRow[] {
  const card = cardOf(row, { ...context, detail: true }, input);
  if (input === null || !card.open) return [card];
  const node = input.tree.devices.find((found) => found.device.device_id === row.id);
  const cut: Cut = { most: OVERVIEW_LIMIT, to: (vm) => devicePath(org, row.id, vm) };
  const build = treeBuilder(input, cut);
  deviceChildren(build, node ?? { device: { device_id: row.id } as MonitoredDevice, vms: [] });
  return [card, ...build.rows];
}

/** Whether two builds of a row render the same: a card by the content of its device (a presence poll reads every hub
 *  row anew, so only a card whose content changed re-renders, `sameValue`), a VM row by its fields (`sameRow`). */
export const sameDetailRow = (a: DetailRow, b: DetailRow): boolean =>
  a.kind === 'card' || b.kind === 'card' ? sameValue(a, b) : sameRow(a, b);

const attributesOf = (item: DetailRow): RowAttributes =>
  item.kind === 'card' ? cardAttributes(item) : treeRowAttributes(item);

const DetailLine = memo(
  ({ item }: { readonly item: DetailRow }) => (
    // focusable by the page alone: the focus of a warning that ends moves to its device (`LowBadge`)
    <li tabIndex={-1} {...attributesOf(item)}>
      {item.kind === 'card' ? <DeviceCard card={item} /> : <TreeRowView item={item} />}
    </li>
  ),
  (before, after) => sameDetailRow(before.item, after.item),
);
DetailLine.displayName = 'DetailLine';

/** The read of an opened VM's sessions: nothing to see of its own. */
function OpenVm(props: { readonly org: string; readonly vm: string; readonly data: DeviceDetailData }) {
  useVmSessions(props.org, props.vm, props.data);
  return null;
}

/** The detail in the dialog of the device table (one mount per device). */
export function DeviceDetail(props: { readonly org: string; readonly row: DeviceRow; readonly context: CardContext }) {
  const { org, row, context } = props;
  const { t } = useI18n();
  const data = useDeviceDetail(org, row.id);
  const { input, code, openVms } = data;
  const items = useMemo(() => detailRows(org, row, context, input), [org, row, context, input]);
  return (
    <TreeContext.Provider value={data.actions}>
      {/* the measured values' state belongs to them: in the detail, not above the table */}
      {code !== null && (
        <p className="text-red-800" role="alert" data-testid="monitoring.error">
          {t('monitoring.failed', { code })}
        </p>
      )}
      {openVms.map((vm) => (
        <OpenVm key={vm} org={org} vm={vm} data={data} />
      ))}
      <ul aria-label={t('devices.title')} className="flex min-w-0 flex-col" data-testid="devices.list">
        {items.map((item) => (
          <DetailLine key={item.key} item={item} />
        ))}
      </ul>
    </TreeContext.Provider>
  );
}

/** The card alone, above the list of the device's VMs on its page (inside a `TreeContext`). */
export function DeviceHead({ card }: { readonly card: CardRow }) {
  return (
    <div tabIndex={-1} {...cardAttributes(card)}>
      <DeviceCard card={card} />
    </div>
  );
}
