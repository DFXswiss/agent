// The person confirms the full access of an agent (ADR-4749 group C, ADR-4880): the entry `agent_access {subject,
// access: full}` in the verified log of every organization that names the agent and no kind of access for it, signed by
// the person's own key. Receivers that do not trust the hub (the executor of acts on GitHub with the person's own
// account) take an act of the agent's own key only with it; once given, nothing of the person is needed again.
//
// - `grantable(store, agentId)`: whether a log still names no kind for this active agent of the person. A log that says
//   `session` is never changed here, and neither is an agent the person disconnected in this browser or that any log
//   calls revoked, whatever the hub lists.
// - `grantFullAccess(context, agents)`: one agent or several of the person's with one confirmation. It appends the entry
//   agent by agent and log by log and then runs the log job of each. An agent that is disconnected or revoked is left
//   out; `key_revoked` when that leaves none. An organization that refuses (a device that does not know the entry yet:
//   `peer_outdated`) does not keep the others from it; the first refusal is thrown at the end, and asking again goes on
//   where it stopped.
//
// Only a page calls it, after the person confirmed there: `/connect` with the confirmation of the pairing itself, and
// the dialog under "Connected agents", once for every agent connected before or started by the platform. No job writes
// this entry: what the hub alone says about an agent (that it is the hosted orchestrator, not one of a session) never
// makes the browser sign it.
import type { Prefs } from '../account/prefs';
import { verifiedLogs } from '../jobs/credential-rewrap';
import type { OrgState } from '../log/state';
import { revokedAgents } from '../log/wraps';
import { actionErrorCode, type OrgContext, refuse, submitBatch } from '../org/batch';
import type { Store } from '../store/store';

type GrantContext = OrgContext & { readonly prefs: Pick<Prefs, 'revokedAgents'> };

const unnamed = (state: OrgState, user: string, agentId: string): boolean =>
  state.activeAgents(user).some((agent) => agent.id === agentId && (agent.access ?? null) === null);

const revokedInLogs = (store: Store): Set<string> => revokedAgents(verifiedLogs(store).map((log) => log.state));

/** The organizations whose log names no kind of access for the agent (module comment), ordered by org ID. */
function waiting(store: Store, agentId: string): string[] {
  const user = store.getState().me.userId;
  if (user === null || revokedInLogs(store).has(agentId)) return [];
  return verifiedLogs(store)
    .filter((log) => unnamed(log.state, user, agentId))
    .map((log) => log.state.org);
}

export const grantable = (store: Store, agentId: string): boolean => waiting(store, agentId).length > 0;

export async function grantFullAccess(context: GrantContext, agents: string | readonly string[]): Promise<void> {
  const { store, prefs } = context;
  const user = store.getState().me.userId;
  if (user === null) refuse('unauthorized');
  const given = typeof agents === 'string' ? [agents] : [...new Set(agents)];
  const ended = new Set([...prefs.revokedAgents(user), ...revokedInLogs(store)]);
  const asked = given.filter((agentId) => !ended.has(agentId));
  if (given.length > 0 && asked.length === 0) refuse('key_revoked');
  const refused: string[] = [];
  for (const agentId of asked) {
    for (const org of waiting(store, agentId)) {
      try {
        // planned again from the log of each attempt: an agent removed meanwhile is left alone
        await submitBatch(context, org, (log, me) =>
          unnamed(log.state, me, agentId)
            ? { entries: [{ type: 'agent_access', subject: agentId, access: 'full' }] }
            : null,
        );
        await context.refreshLog(org);
      } catch (error) {
        refused.push(actionErrorCode(error));
      }
    }
  }
  const [code] = refused;
  if (code !== undefined) refuse(code);
}
