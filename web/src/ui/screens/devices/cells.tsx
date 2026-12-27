// What a row says of a device, on the page of the devices (`DeviceTable.tsx`) and on their list page
// (`AllDevicesScreen.tsx`) alike: its presence as the ring with its word, the memory the hub reports as the capacity
// meter, when it was last seen and its workgroups. Every figure is the hub's.
import '../../../core/i18n/lazy/devices';
import type { DeviceRow } from '../../../core/org/devices';
import { Meter } from '../../calm/Meter';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { wholeGib } from './Capacity';
import { devicePresence, PRESENCE_TONE } from './DeviceCard';

type T = (key: string, params?: Record<string, string>) => string;

/** The workgroups of a device in words: the whole organization, then the ones it is assigned to on their own. */
export function workgroupNames(t: T, row: DeviceRow, names: ReadonlyMap<string, string>): string {
  const found = [
    ...(row.org ? [t('devices.whole-org')] : []),
    ...row.explicit.map((wg) => names.get(wg) ?? t('devices.wg.unnamed')),
  ];
  return found.length === 0 ? t('devices.no-workgroups') : found.join(', ');
}

export function PresenceCell({ row }: { readonly row: DeviceRow }) {
  const { t } = useI18n();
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
}

export function CapacityCell({ row }: { readonly row: DeviceRow }) {
  const { t } = useI18n();
  if (row.hub === null) return null;
  return (
    <Meter
      value={wholeGib(row.hub.memory_use.used_mib)}
      max={wholeGib(row.hub.memory_use.budget_mib)}
      unit={t('devices.column.capacity.unit')}
      testId="devices.item.meter"
    />
  );
}

export function SeenCell({ row }: { readonly row: DeviceRow }) {
  const { t } = useI18n();
  if (row.hub === null) return null;
  return row.hub.last_seen_at === null ? (
    <span data-testid="devices.item.seen">{t('devices.never-seen')}</span>
  ) : (
    // the kit's relative time (the prototype's), the exact one on demand
    <TimeLabel at={Date.parse(row.hub.last_seen_at)} testId="devices.item.seen" />
  );
}
