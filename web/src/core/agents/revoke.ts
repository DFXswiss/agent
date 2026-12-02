// Disconnecting agents from the settings or the banner (11-agent-access.md section 5.3, ADR-082 section 4): the agent
// is noted as disconnected here (`disconnected.ts`) and removed from every log first (the log job of every org, which
// runs the job `agents` – the agent leaves every log by its owner, with its rotations, so the logs record the
// revocation whatever the hub later says about it, ADR-082 section 9.1 as amended – and the credential-key rotation
// after it), then the hub refuses the key, also when the clean-up failed (that failure is passed on afterwards), and
// the list is loaded again. Loaded only when somebody disconnects (initial JavaScript guard, 06-web.md section 10).
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { noteDisconnected } from './disconnected';
import { loadAgents } from './list';

type RevokeContext = Pick<TasksContext, 'store' | 'client' | 'refreshLog'>;

/** The log clean-up of a revocation (module comment): the log job of every org the store holds, one at a time. */
export async function cleanUp(context: RevokeContext): Promise<void> {
  for (const org of Object.keys(context.store.getState().orgs.byId).sort()) await context.refreshLog(org);
}

/** The log clean-up, then `revoke` also when the clean-up failed (the key is refused in any case), then that failure. */
async function cleanedThen<T>(context: RevokeContext, revoke: () => Promise<T>): Promise<T> {
  let failure: unknown = null;
  try {
    await cleanUp(context);
  } catch (error) {
    failure = error;
  }
  const result = await revoke();
  if (failure !== null) throw failure;
  return result;
}

/** Disconnects one agent: removed from the logs as disconnected here, then revoked at the hub; reloads the list. */
export async function revokeAgent(context: RevokeContext, agentId: string): Promise<void> {
  noteDisconnected(agentId);
  await cleanedThen(context, () => context.client.request('DELETE', `/v1/me/agents/${encodeURIComponent(agentId)}`));
  await loadAgents(context);
}

/** Disconnects every agent of the user the list shows, as above; returns how many the hub revoked. */
export async function revokeAllAgents(context: RevokeContext): Promise<number> {
  for (const entry of context.store.getState().agents.entries ?? []) noteDisconnected(entry.agentId);
  const body = await cleanedThen(context, () => context.client.request('DELETE', '/v1/me/agents'));
  await loadAgents(context);
  return isRecord(body) && Number.isSafeInteger(body.revoked) ? (body.revoked as number) : 0;
}
