// The signing keys that may have written a self-wrap of the user's `CK` (ADR-082 section 9.5): the user, the user's
// active, not revoked agent, and - only to open what it wrapped before - a former agent of the user. A module of its
// own so the background jobs of the first load (`jobs/catch-up.ts`) check a wrap without loading the GitHub connect
// code (`github/connection.ts`, which re-exports these functions) into the first load (06-web.md section 12.2).
import { b64uDecode } from '../encoding/b64u';
import type { Identity } from '../crypto/keys';
import { AGENT, type OrgState, type Principal } from '../log/state';
import { revokedAgents } from '../log/wraps';
import type { Store, StoreState } from '../store/store';

const statesOf = (state: StoreState): OrgState[] =>
  Object.values(state.orgs.byId).flatMap((entry) =>
    entry.log === null || entry.blocked !== null ? [] : [entry.log.state],
  );

/** The states of the verified, unblocked logs of the user's organizations. */
export function verifiedStates(store: Store): OrgState[] {
  return statesOf(store.getState());
}

/** `author` if it is an active, not revoked agent of the user (`activeAgentKey`), else null. */
function activeAgent(state: StoreState, userId: string, author: unknown): Principal | null {
  const states = statesOf(state);
  const agent = states.flatMap((org) => org.activeAgents(userId)).find((found) => found.id === author);
  return agent === undefined || revokedAgents(states).has(agent.id) ? null : agent;
}

/**
 * The signing key of `author` if it is any active agent of the user that no verified log revokes (ADR-082 section
 * 9.5, ADR-432: the user may have several; revoked means superseded by a higher generation added without `alongside`
 * or removed other than with its user in any verified, unblocked log), else null.
 */
export function activeAgentKey(store: Store, userId: string, author: unknown): Uint8Array | null {
  const agent = activeAgent(store.getState(), userId, author);
  return agent === null ? null : b64uDecode(agent.sig);
}

/** Whether what `author` wrote counts as written by the user (ADR-4749): the user, or an active, not revoked agent of
 *  the user with full access. `fullAccess` are the IDs of those agents as the hub names them (`org/orgname.ts`
 *  `loadFullAccess`): the logs do not say whether an agent belongs to an ordinary session, which speaks for nobody. */
export function writesFor(
  state: StoreState,
  userId: string,
  author: unknown,
  fullAccess: ReadonlySet<unknown>,
): boolean {
  return author === userId || (fullAccess.has(author) && activeAgent(state, userId, author) !== null);
}

/**
 * The signing key of a former agent `author` of the user: an agent principal of the user in a verified, unblocked log
 * (its certificate verified there under the user's key), whether active, removed or superseded; else null. Only for
 * opening what it wrapped or wrote before (ADR-082 section 9.5), never to take its epoch as the current one.
 */
export function formerAgentKey(store: Store, userId: string, author: unknown): Uint8Array | null {
  for (const entry of Object.values(store.getState().orgs.byId)) {
    const found = entry.blocked === null ? entry.log?.state.principals.get(author as string) : undefined;
    if (found?.kind === AGENT && found.parent === userId) return b64uDecode(found.sig);
  }
  return null;
}

/**
 * The signing key of the creator of a self-wrap of the user's `CK` (`wrapped_by`): the user, or the user's active, not
 * revoked agent (it rotates `CK` as the user's client, ADR-082 section 9.5); null for anyone else.
 */
export function selfWrapperKey(store: Store, userId: string, identity: Identity, wrapper: unknown): Uint8Array | null {
  return wrapper === userId ? identity.sigPublic() : activeAgentKey(store, userId, wrapper);
}
