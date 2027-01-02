// Slice `deviceRefusal`: the newest VM start each device refused, as the live frame `device_refusal` brought it
// (03-api.md section 5). The hub sends it when it stores a refusal and when the refusal ends, to the organizations that
// list the device; the badge shows the newer of it and of the list the page read (`core/org/vm-refusal.ts`). After a
// reconnect the pages read their lists again.
import { type DeviceVmRefusal, isDeviceVmRefusal } from '../../org/vm-refusal';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export type DeviceRefusalState = Readonly<Record<string, DeviceVmRefusal>>;

declare module '../store' {
  interface StoreState {
    deviceRefusal: DeviceRefusalState;
  }
}

export const slice: Slice<'deviceRefusal'> = { name: 'deviceRefusal', initial: () => ({}) };

/** The frames this slice applies (`core/net/frames.ts`): `device_refusal`; a malformed one changes nothing. */
export const frames = {
  device_refusal: (store: Store, data: unknown) => {
    if (!isRecord(data)) return;
    const { device_id: device, vm_refusal: refusal } = data;
    if (typeof device !== 'string' || !isDeviceVmRefusal(refusal)) return;
    store.update('deviceRefusal', (state) => ({ ...state, [device]: refusal }));
  },
};
