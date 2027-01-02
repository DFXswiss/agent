// The retired devices of an org (ADR-1006 C6) for screens that build device choices or counts from
// the verified log (the workgroups): the IDs the hub's device list marks (`retiredDeviceIds`), read when the screen
// opens and again whenever the verified log changes (`head`), a device was retired or the live channel reconnected
// (`useDeviceRound`). Display only: until the list is read, and after a failed
// read, the set is empty (nothing is hidden on a guess); a failed read keeps the set read before.
import { useEffect, useState } from 'react';
import { retiredDeviceIds } from '../../../core/org/devices';
import { useDeviceRound } from '../../hooks/useDeviceRound';
import { useAppEnv } from '../../shell/context';

const NONE: ReadonlySet<string> = new Set();

/** The retired devices of `org` (empty while unknown), read again as the module comment says; nothing is read while
 *  `head` is null. */
export function useRetiredDevices(org: string, head: string | null): ReadonlySet<string> {
  const { app } = useAppEnv();
  const round = useDeviceRound(app.store);
  const [found, setFound] = useState<{ readonly org: string; readonly ids: ReadonlySet<string> } | null>(null);
  useEffect(() => {
    if (head === null) return;
    let current = true;
    retiredDeviceIds(app.tasks, org).then(
      (ids) => current && setFound({ org, ids }),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [app, org, head, round]);
  return found?.org === org ? found.ids : NONE;
}
