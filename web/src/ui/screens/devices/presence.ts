// Device reachability outside the device screen (concept section 7: reachability visible; KOR-40): the hub's
// presence of the org's devices (`GET /v1/orgs/{org}/devices`, `online`), read when mounted, when a device was retired,
// after a reconnect of the live channel (`useDeviceRound`) and every `refreshMs`.
//
// A view asks for the devices it shows and for no other: each by its ID (`?device=&limit=1`), `AT_ONCE` reads at a
// time, whatever the number and the age of the organization's devices. A device the hub does not name has no presence
// (the view shows none).
import { useEffect, useState } from 'react';
import { loadOrgDevices } from '../../../core/org/devices';
import type { TasksContext } from '../../../core/tasks/pull';
import { useNow } from '../../countdown/useNow';
import { useDeviceRound } from '../../hooks/useDeviceRound';
import { useAppEnv } from '../../shell/context';

export const PRESENCE_REFRESH_MS = 30_000;
/** How many devices are read at the same time. */
export const AT_ONCE = 10;

/** Device ID -> reachable for those of `devices` the hub lists in `org`. */
export async function readPresence(
  context: Pick<TasksContext, 'client'>,
  org: string,
  devices: readonly string[],
): Promise<ReadonlyMap<string, boolean>> {
  const wanted = [...new Set(devices)];
  const found = new Map<string, boolean>();
  for (let from = 0; from < wanted.length; from += AT_ONCE) {
    const some = wanted.slice(from, from + AT_ONCE);
    const pages = await Promise.all(some.map((device) => loadOrgDevices(context, org, null, { device, limit: 1 })));
    for (const device of pages.flatMap((page) => page.rows)) found.set(device.device_id, device.online);
  }
  return found;
}

/**
 * Device ID -> reachable for `devices` of `org` (the devices a view shows); null until read, when the read failed or
 * when no device is asked for (nothing is read then).
 */
export function useDevicePresence(
  org: string,
  devices: readonly string[],
  refreshMs: number = PRESENCE_REFRESH_MS,
): ReadonlyMap<string, boolean> | null {
  const { app } = useAppEnv();
  // one value for the same set of devices, whatever the order (device IDs carry no spaces)
  const wanted = [...new Set(devices)].sort().join(' ');
  const tick = useNow(wanted !== '', refreshMs);
  const round = useDeviceRound(app.store);
  const [presence, setPresence] = useState<ReadonlyMap<string, boolean> | null>(null);
  useEffect(() => {
    if (wanted === '') return;
    let current = true;
    readPresence(app.tasks, org, wanted.split(' ')).then(
      (found) => current && setPresence(found),
      () => current && setPresence(null),
    );
    return () => {
      current = false;
    };
  }, [app, org, wanted, tick, round]);
  return wanted === '' ? null : presence;
}
