// Slice `deviceRetired`: the live signal that a device was retired (03-api.md section 5, ADR-5845). The hub sends the
// frame `device_retired` to the organizations that list the device and to the people who read the platform overview; the
// slice counts the frames and keeps nothing of what they carry. Every open view that shows devices reads its lists again
// from the hub, with its own rights, when the count moves (push is a hint, pull is the truth;
// `ui/hooks/useDeviceRound.ts`, which covers a reconnect as well).
import type { Slice, Store } from '../store';

export interface DeviceRetiredState {
  /** Frames since the sign-in. */
  readonly pulse: number;
}

declare module '../store' {
  interface StoreState {
    deviceRetired: DeviceRetiredState;
  }
}

export const slice: Slice<'deviceRetired'> = { name: 'deviceRetired', initial: () => ({ pulse: 0 }) };

/** The frames this slice applies (`core/net/frames.ts`): `device_retired`. */
export const frames = {
  device_retired: (store: Store) => store.update('deviceRetired', ({ pulse }) => ({ pulse: pulse + 1 })),
};
