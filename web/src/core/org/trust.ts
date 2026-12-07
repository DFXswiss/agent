// The person's explicit confirmation of an organization (ADR-082 section 9.1 as amended), the browser's side of
// `agent-platform org catch-up --org <org_id> --trust "<org name>"`.
//
// An organization that an agent of the user joined for it (the agent signed the user's `genesis`/`accept`) gives the
// user's credential key to its devices only while that agent is not revoked. Once the agent is replaced by a
// re-pairing or disconnected, the organization's devices get the key again only after the person confirmed that
// organization by name: `trust {subject: user}`, signed by the user. Nothing confirms by itself - neither an agent's
// own `agent_add`, nor the re-pair batch, nor the clean-up of a revoked agent.
//
// - `unconfirmedOrgs(store)`: the organizations of the user that wait for this confirmation (`unconfirmed` over the
//   verified logs of all its organizations); Settings → Connected agents lists them with the organization's name.
// - `trustOrg(context, org)`: the `trust` entry in that organization's log when it still waits (nothing otherwise).
//   The catch-up job that runs after the log change then wraps the user's current `CK` to the organization's devices.
import type { OrgState } from '../log/state';
import { unconfirmed } from '../log/wraps';
import type { Store } from '../store/store';
import { verifiedLogs } from '../jobs/credential-rewrap';
import { type OrgContext, submitBatch, type Submitted } from './batch';

/** The verified states of the user's orgs (blocked orgs left out). */
function states(store: Store): OrgState[] {
  return verifiedLogs(store).map((log) => log.state);
}

/** The orgs that wait for the person's confirmation (module comment), ordered by org ID. */
export function unconfirmedOrgs(store: Store): string[] {
  const userId = store.getState().me.userId;
  return userId === null ? [] : unconfirmed(states(store), userId);
}

/** The `trust` entry of the signed-in user in `org` (module comment); `built` is null when it no longer waits. */
export async function trustOrg(context: OrgContext, org: string): Promise<Submitted> {
  const others = states(context.store).filter((state) => state.org !== org);
  return submitBatch(context, org, (log, userId) =>
    unconfirmed([log.state, ...others], userId).includes(org)
      ? { entries: [{ type: 'trust', subject: userId }] }
      : null,
  );
}
