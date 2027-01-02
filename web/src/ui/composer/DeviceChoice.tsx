// The devices of a workgroup (`GET /v1/workgroups/{wg}`, ADR-075 section 6): display data for the workgroup page (the
// test workgroup switch, ADR-112, and the VMs a device reports outdated). There is no device choice in the web client:
// a customer orders compute, never a device (rules E-78 and E-79); only a platform operator places a single task by
// hand, with the agent tool.
import { useEffect, useState } from 'react';
import { PREVIEW } from '../../core/org/pages';
import { loadWorkgroupDevices, type WorkgroupDevices } from '../../core/tasks/placement';
import { useDeviceRound } from '../hooks/useDeviceRound';
import { useAppEnv } from '../shell/context';

/** What a row of the workgroups and its placement dialog show of `wg` (null while loading or after a failure): the
 *  placement, and of the devices the first ten outdated VMs alone. Read again with `refresh`, when a device was retired
 *  and after a reconnect of the live channel. */
export function useWorkgroupDevices(wg: string, refresh = 0): WorkgroupDevices | null {
  const { app } = useAppEnv();
  const round = useDeviceRound(app.store);
  const [loaded, setLoaded] = useState<{ wg: string; devices: WorkgroupDevices | null } | null>(null);
  useEffect(() => {
    let current = true;
    loadWorkgroupDevices(app.tasks, wg, PREVIEW).then(
      (found) => current && setLoaded({ wg, devices: found }),
      () => current && setLoaded({ wg, devices: null }),
    );
    return () => {
      current = false;
    };
  }, [app, wg, refresh, round]);
  return loaded?.wg === wg ? loaded.devices : null;
}
