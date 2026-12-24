// Which ranges of the task table the hub evaluates (ADR-906 section 6, work package WM-25a), for the lazy screens of the
// task overview only: a module of its own, so the table's core (`core/tasks/table.ts`) stays out of the initial chunk,
// which the shared hooks of the tasks (`hooks.ts`) are part of.
import { useSyncExternalStore } from 'react';
import { type HubRangeMode, hubRangeMode } from '../../../core/tasks/table';
import { workManagementOn } from '../../../core/work/features';
import { onRefused, ownZone, refusedCount } from '../../../core/work/zone';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** Which ranges of the table the hub evaluates (`hubRangeMode`): read again when the switch changes and when the hub
 *  refuses a zone (`onRefused`), so the day ranges then stay the browser's. */
export function useRangeMode(): HubRangeMode {
  const { app } = useAppEnv();
  useSyncExternalStore(onRefused, refusedCount);
  return hubRangeMode(useStore(workManagementOn, app.store), ownZone());
}
