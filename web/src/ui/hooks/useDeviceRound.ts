// When a view that shows devices reads them again at once (KONZEPT E-105): on every live frame `device_retired`
// (`core/store/slices/deviceRetired.ts`) and after every (re)connect or resync of the live channel, whose missed frames
// are not sent again. The number belongs into the key or the dependencies of the view's read; the intervals of the views
// stay beside it as the net for a lost frame.
import type { Store } from '../../core/store/store';
import { useStore } from './useStore';

/** Counts up with each frame `device_retired` alone: for a view that reads again after a reconnect by itself
 *  (`useFreshReload`). */
export const useRetirements = (store: Store): number => useStore((state) => state.deviceRetired.pulse, store);

/** Counts up with each frame `device_retired` and each new round of the live channel. */
export const useDeviceRound = (store: Store): number =>
  useStore((state) => state.connection.round + state.deviceRetired.pulse, store);
