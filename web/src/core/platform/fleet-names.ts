// The names a platform admin's own client knows for the platform overview (06-web.md section 7.6): for every org the
// admin is a member of, the decrypted org name (`org.profile`), the workgroup names (`wg.profile`), the names of its
// members (`member.profile`, `member.name`) and the device labels (`device.profile`), all from verified events of the
// org scope (`selectDirectory`, `selectDeviceLabels`). The hub never sends a name; an org the admin is not a member of
// stays its ID unless it is the private org of a member the admin knows ("Private – <name>", `orgName`).
import { selectDeviceLabels } from '../org/devices';
import type { StoreState } from '../store/store';
import { selectDirectory } from '../tasks/directory';
import { type KnownNames, mergeNames, NO_NAMES } from './fleet';

/**
 * One selector over the orgs `orgs` (the admin's own orgs, in the order of `GET /v1/me`): stable while the directories
 * and labels it reads are unchanged, so the screen re-renders only when a name changes.
 */
export function selectKnownNames(orgs: readonly string[]): (state: StoreState) => KnownNames {
  let inputs: readonly unknown[] = [];
  let last: KnownNames = NO_NAMES;
  return (state) => {
    const parts = orgs.map((org) => ({
      org,
      directory: selectDirectory(org)(state),
      labels: selectDeviceLabels(org)(state),
    }));
    const now = parts.flatMap((part) => [part.directory, part.labels]);
    if (now.length === inputs.length && now.every((value, index) => value === inputs[index])) return last;
    inputs = now;
    last = mergeNames(
      parts.map(({ org, directory, labels }) => ({
        orgs: directory.orgName === null ? new Map() : new Map([[org, directory.orgName]]),
        workgroups: directory.workgroups,
        members: directory.members,
        devices: labels,
      })),
    );
    return last;
  };
}
