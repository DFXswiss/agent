// Slice `deviceWaiting`: the operations of the devices that wait for their start, as the live frame `device_waiting`
// brought them (03-api.md section 5). The hub sends the stored value of a device with every change, to the organizations
// that list the device and to the platform admins; the badge shows the newer of it and of the list the page read
// (`core/org/operations-waiting.ts`). After a reconnect the pages read their lists again.
import { type DeviceOperationsWaiting, isDeviceOperationsWaiting } from '../../org/operations-waiting';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export type DeviceWaitingState = Readonly<Record<string, DeviceOperationsWaiting>>;

declare module '../store' {
  interface StoreState {
    deviceWaiting: DeviceWaitingState;
  }
}

export const slice: Slice<'deviceWaiting'> = { name: 'deviceWaiting', initial: () => ({}) };

/** The frames this slice applies (`core/net/frames.ts`): `device_waiting`; a malformed one changes nothing. */
export const frames = {
  device_waiting: (store: Store, data: unknown) => {
    if (!isRecord(data)) return;
    const { device_id: device, operations_waiting: waiting } = data;
    if (typeof device !== 'string' || !isDeviceOperationsWaiting(waiting)) return;
    store.update('deviceWaiting', (state) => ({ ...state, [device]: waiting }));
  },
};
