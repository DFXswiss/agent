// Slice `platformFleet`: the live signal of the platform overview (contracts/changes/VM-STAND.md). The frame
// `platform_fleet` names nothing: it tells the open clients of the platform admins that a device reported another state
// of a VM or other golden images and that the hub's stored answer holds it. The slice counts the frames and keeps
// nothing else; the pages of the overview read again when the count moves (`ui/screens/platform-fleet/useFleet.ts`).
import type { Slice, Store } from '../store';

export interface PlatformFleetState {
  readonly pulses: number;
}

declare module '../store' {
  interface StoreState {
    platformFleet: PlatformFleetState;
  }
}

export const slice: Slice<'platformFleet'> = { name: 'platformFleet', initial: () => ({ pulses: 0 }) };

/** The frames this slice applies (`core/net/frames.ts`): `platform_fleet`. */
export const frames = {
  platform_fleet: (store: Store) => {
    store.update('platformFleet', (state) => ({ pulses: state.pulses + 1 }));
  },
};
