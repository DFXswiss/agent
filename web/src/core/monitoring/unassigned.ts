// The entries of an organization assigned to no listed device or VM, page by page (`GET /v1/monitoring/overview` with
// `part=unassigned`, 03-api.md section 4.11): the VMs of an unlisted device with their sessions, then the sessions
// without a listed VM, each with its work VMs, in the hub's order. Two pages are joined entry by entry, so an entry
// that moved between them while they were read stands once (`appendRows` of `core/org/pages.ts`). With a view the hub
// gives each of the two kinds the newest or the oldest first (contracts/changes/LISTS-VIEWS-DEVICES.md).
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { type ListPage, pageTotal } from '../org/pages';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import {
  buildTree,
  type Entities,
  entitiesOf,
  type MonitoredSession,
  type MonitoredVm,
  type MonitoredWorkvm,
} from './overview';

/** One entry of the list: a VM with its sessions, or one session without a listed VM. */
export interface UnassignedEntry {
  readonly key: string;
  /** Null for a session without a listed VM. */
  readonly vm: MonitoredVm | null;
  readonly sessions: readonly MonitoredSession[];
  /** The work VMs of the sessions. */
  readonly workvms: readonly MonitoredWorkvm[];
}

export const entryKey = (entry: UnassignedEntry): string => entry.key;

function entriesOf(page: Entities): UnassignedEntry[] {
  const tree = buildTree(page);
  const entry = (key: string, vm: MonitoredVm | null, sessions: readonly MonitoredSession[]): UnassignedEntry => {
    const ids = new Set(sessions.map((item) => item.session_id));
    return { key, vm, sessions, workvms: page.workvms.filter((item) => ids.has(item.session_id)) };
  };
  return [
    ...tree.vms.map((node) => entry(`vm ${node.vm.vm_id}`, node.vm, node.sessions)),
    ...tree.sessions.map((item) => entry(`session ${item.session_id}`, null, [item])),
  ];
}

/** The entities of the loaded entries: what the rows are built from and the live samples are applied to. */
export const loadedEntities = (entries: readonly UnassignedEntry[]): Entities => ({
  devices: [],
  vms: entries.flatMap((entry) => (entry.vm === null ? [] : [entry.vm])),
  sessions: entries.flatMap((entry) => entry.sessions),
  workvms: entries.flatMap((entry) => entry.workvms),
});

/** One page: at most `limit` entries after `before` (null: from the first one). `truncated`: the hub cut the sessions
 *  of the page's VMs. A malformed body is `unavailable`. `view`: the order the page asks for (`readViewed`). */
export async function loadUnassigned(
  context: RequestsContext,
  org: string,
  before: string | null,
  limit: number,
  view?: HubView,
): Promise<ListPage<UnassignedEntry>> {
  return readViewed(context.client, '/v1/monitoring/overview?part=unassigned', view, before, async (asked) => {
    const query = new URLSearchParams({
      org,
      part: 'unassigned',
      ...(asked !== null && { sort: asked.sort }),
      ...(before !== null && { before }),
      limit: String(limit),
    });
    const body = await context.client.request('GET', `/v1/monitoring/overview?${query.toString()}`);
    if (!isRecord(body)) throw new HubError('unavailable', 200);
    const next = body.next_before;
    if (!(next === null || typeof next === 'string')) throw new HubError('unavailable', 200);
    return {
      rows: entriesOf(entitiesOf(body)),
      nextBefore: next,
      truncated: body.truncated === true,
      ...pageTotal(body),
    };
  });
}
