// The person confirms the full access of an agent (ADR-4749 group C, ADR-4880): the entry `agent_access {subject,
// access: full}` in the verified log of every organization that names the agent and no kind of access for it, signed by
// the person's own key. The executor of acts on GitHub with the person's own account takes the kind of access only from
// its own verified log, so it needs this entry; once given, nothing of the person is needed again.
//
// - `grantable(store, agentId)`: whether a log still names no kind for this active agent of the person. A log that says
//   `session` is never changed here, and neither is an agent that any log calls revoked, whatever the hub lists.
// - `grantFullAccess(context, agents)`: one agent or several of the person's with one confirmation. It appends the entry
//   agent by agent and log by log and then runs the log job of each. An agent a log calls revoked is left
//   out; `key_revoked` when that leaves none. An organization that refuses (a device that does not know the entry yet:
//   `peer_outdated`) does not keep the others from it; the first refusal is thrown at the end, and asking again goes on
//   where it stopped.
//
//
// The person confirms once: on `/connect` with the confirmation of the pairing itself, with the start of the hosted
// orchestrator, or in the dialog under "Connected agents", once for all of the person's agents whose access no log
// names. The browser remembers the confirmed agents (`Prefs.statedFull`), and from then on nothing is asked again:
//
// - `carryFullAccess(context, org, rows, remembered)`: the job `agents` states the full access in a log that names the
//   agent and no kind - an organization the person joined or founded later, one that refused before, an agent that had
//   not claimed its pairing yet -, in one batch per log. It does so only for an agent the hub lists as active with full
//   access and a key of its own, that no log calls revoked, and whose full access the person confirmed: this browser
//   remembers it, or another verified log of the person states it, which only the person's own key writes. The list
//   of agents alone never suffices. `peer_outdated` leaves the log for the next run.
import { verifiedLogs } from '../jobs/credential-rewrap';
import type { LogFields } from '../log/entries';
import type { OrgState } from '../log/state';
import type { VerifiedLog } from '../log/verify';
import { revokedAgents } from '../log/wraps';
import { actionErrorCode, type OrgContext, refuse, submitBatch } from '../org/batch';
import type { Store } from '../store/store';
import type { Row } from './list';

/** The most agents one batch states (the hub's `agents.statement.MAX_SUBJECTS`); the next run states the rest. */
export const MAX_STATED = 16;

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

export async function grantFullAccess(context: OrgContext, agents: string | readonly string[]): Promise<void> {
  const { store } = context;
  if (store.getState().me.userId === null) refuse('unauthorized');
  const given = typeof agents === 'string' ? [agents] : [...new Set(agents)];
  const ended = revokedInLogs(store);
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

/**
 * The agents of `me` whose full access the log of `org` owes (module comment), in the order of their IDs: active there
 * without a kind, in `listed` (the hub: active, full access, a key of its own), revoked in none of `logs`, and
 * confirmed by the person - `remembered`, or stated `full` in another log of `logs`.
 */
export function owedStatements(
  logs: readonly VerifiedLog[],
  org: string,
  me: string,
  listed: ReadonlySet<string>,
  remembered: ReadonlySet<string>,
): string[] {
  const here = logs.find((log) => log.state.org === org);
  if (here === undefined) return [];
  const ended = revokedAgents(logs.map((log) => log.state));
  const elsewhere = logs.filter((log) => log.state.org !== org);
  const stated = (id: string) =>
    elsewhere.some((log) => log.state.activeAgents(me).some((agent) => agent.id === id && agent.access === 'full'));
  return here.state
    .activeAgents(me)
    .filter((agent) => (agent.access ?? null) === null && listed.has(agent.id) && !ended.has(agent.id))
    .filter((agent) => remembered.has(agent.id) || stated(agent.id))
    .map((agent) => agent.id)
    .sort();
}

/** The agents of the hub's list that are active with full access and a key of their own. */
const listedFull = (rows: readonly Row[]): Set<string> =>
  new Set(
    rows
      .filter((row) => row.state === 'active' && row.own_identity === true && row.full_access === true)
      .map((row) => row.agent_id),
  );

/** One run of the job `agents` for `org` (module comment); whether a batch was sent. `live` false sends nothing. */
export async function carryFullAccess(
  context: OrgContext,
  org: string,
  rows: readonly Row[],
  remembered: readonly string[],
  live: () => boolean = () => true,
): Promise<boolean> {
  const listed = listedFull(rows);
  const kept = new Set(remembered);
  if (listed.size === 0) return false;
  try {
    const { built } = await submitBatch(context, org, (log, me) => {
      if (!live()) return null;
      const others = verifiedLogs(context.store).filter((other) => other.state.org !== org);
      const owed = owedStatements([...others, log], org, me, listed, kept).slice(0, MAX_STATED);
      const entries = owed.map((subject): LogFields => ({ type: 'agent_access', subject, access: 'full' }));
      return entries.length === 0 ? null : { entries };
    });
    return built !== null;
  } catch (error) {
    // a device of this organization does not read the entry yet: the next run states it
    if (actionErrorCode(error) === 'peer_outdated') return false;
    throw error;
  }
}
