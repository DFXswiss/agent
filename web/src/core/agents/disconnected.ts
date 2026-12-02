// The agents this browser disconnected (`revoke.ts`), for the job `agents` (`sync.ts`): it removes them from the logs
// whatever the hub's `revoked_reason` says, so a hub can only make this client remove an agent, never keep one
// (ADR-082 section 9.1 as amended: a removal by the owner is a revocation, a replacement is not). Kept for the life
// of the page; the clean-up runs right after the disconnection.
const disconnected = new Set<string>();

/** Notes that this browser disconnected `agent`. */
export function noteDisconnected(agent: string): void {
  disconnected.add(agent);
}

/** The agents this browser disconnected. */
export function disconnectedAgents(): ReadonlySet<string> {
  return disconnected;
}
