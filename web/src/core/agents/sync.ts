// The work of the job "agents" (`jobs/agents.ts`, whose comment describes it), imported when a run needs it so that it
// stays out of the first load (06-web.md section 12.2).
import type { LogFields } from '../log/entries';
import type { OrgState } from '../log/state';
import type { VerifiedLog } from '../log/verify';
import { revokedAgents } from '../log/wraps';
import {
  type AgentAccess,
  certAccess,
  FRESH_SIGN_IN_MS,
  type FreshFields,
  ownFreshEnd,
  signFresh,
} from '../crypto/agent';
import type { Identity } from '../crypto/keys';
import { sessionEnd } from '../crypto/session-proof';
import { b64uDecode } from '../encoding/b64u';
import { fetchAgentRows, type Row } from './list';
import { type OrgContext, type Planner, submitBatch } from '../org/batch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import { current, type JobContext, type JobRun } from '../jobs/index';
import { verifyOrgLog } from '../jobs/log-verify';
import { verifiedLogs } from '../jobs/credential-rewrap';

/** The fields of an `agent_add`. */
export type AgentAdd = Extract<LogFields, { type: 'agent_add' }>;

/** An active own-identity agent of the hub's list: its generation and – with a certificate that verifies – its
 *  `agent_add`. */
export interface HubAgent {
  readonly id: string;
  readonly gen: number;
  readonly add?: AgentAdd | null;
}

/** What the hub's list says about the user's agents. */
export interface HubAgents {
  /** Agents the hub has revoked or let expire. */
  readonly revoked: ReadonlySet<string>;
  /** Every active own-identity agent (ADR-432: any number), by generation. */
  readonly active: readonly HubAgent[];
}

/** The kind of access a certificate names, as an entry states it beside it (ADR-4880): nothing for one that names none.
 *  An entry without it would be refused, so it always goes with the certificate. */
function named(access: unknown): { readonly access?: AgentAccess } {
  return access === null || access === undefined ? {} : { access: access as AgentAccess };
}

/**
 * The `agent_add` of a row whose pairing this browser confirmed with the row's certificate (`confirmed`: agent ID →
 * certificate) and whose keys and certificate the user's signing key `userSig` confirms, else null.
 */
async function certifiedAdd(
  row: Row,
  user: string,
  userSig: Uint8Array,
  confirmed: Readonly<Record<string, string>>,
): Promise<AgentAdd | null> {
  if (!isRecord(row.pub) || typeof row.cert !== 'string' || confirmed[row.agent_id] !== row.cert) return null;
  const fields = { agent: row.agent_id, pub: row.pub, user, gen: row.gen };
  let access: AgentAccess | null;
  try {
    access = await certAccess(userSig, row.cert, fields);
  } catch {
    return null;
  }
  const pub = { kem: row.pub.kem, sig: row.pub.sig };
  return { type: 'agent_add', subject: row.agent_id, user, pub, gen: row.gen!, cert: row.cert, ...named(access) };
}

/**
 * The hub's view (module comment) of the rows of `GET /v1/me/agents` of `user` (signing key `userSig`; `confirmed`:
 * the pairings this browser confirmed).
 */
export async function hubAgents(
  rows: readonly Row[],
  user: string,
  userSig: Uint8Array,
  confirmed: Readonly<Record<string, string>> = {},
): Promise<HubAgents> {
  const revoked = new Set(
    rows.filter((row) => row.state === 'revoked' || row.state === 'expired').map((r) => r.agent_id),
  );
  const found = rows
    .filter((row) => row.state === 'active' && row.own_identity === true && typeof row.gen === 'number')
    .sort((a, b) => a.gen! - b.gen!);
  const active: HubAgent[] = [];
  for (const row of found) {
    active.push({ id: row.agent_id, gen: row.gen!, add: await certifiedAdd(row, user, userSig, confirmed) });
  }
  return { revoked, active };
}

/** The agent an entry adds (`agent_add`, or the `agent` member of `genesis`/`accept`) and its user, or null. */
function addedAgent(body: Readonly<Record<string, unknown>>): Record<string, unknown> | null {
  if (body.type === 'agent_add') return { ...body, id: body.subject };
  return isRecord(body.agent) ? { ...body.agent, user: body.subject } : null;
}

/** The `agent_add` fields of agent `id` with generation `gen` of `user` as a verified log names it, or null. */
export function agentAddOf(logs: readonly VerifiedLog[], user: string, id: string, gen: number): AgentAdd | null {
  for (const log of logs) {
    for (const { body } of log.entries) {
      const added = addedAgent(body);
      if (added?.id !== id || added.user !== user || added.gen !== gen) continue;
      const pub = added.pub as { kem: string; sig: string };
      return { type: 'agent_add', subject: id, user, pub, gen, cert: added.cert as string, ...named(added.access) };
    }
  }
  return null;
}

/**
 * May agent `agent` of generation `gen` be added `alongside` to this state (ADR-432): unknown here or removed only with
 * its user (section 9.2), its generation different from that of every other agent of the user in the log (and of the
 * agents `planned` in the same batch) and above that of every agent of the user added without `alongside`.
 */
function addable(state: OrgState, user: string, agent: string, gen: number, planned: readonly number[]): boolean {
  const known = state.principals.get(agent);
  if (known !== undefined && !known.removedWithUser) return false;
  if (planned.includes(gen)) return false;
  return state
    .agentsOf(user)
    .filter((other) => other.id !== agent)
    .every((other) => other.gen !== gen && (other.alongside || other.gen! < gen));
}

/** The batch of this org (module comment), or null; `logs` are the verified logs of all the user's orgs. */
export function agentsPlanner(hub: HubAgents, logs: readonly VerifiedLog[]): Planner {
  return (log, me) => {
    const state = log.state;
    const others = logs.filter((other) => other.state.org !== state.org);
    const revoked = new Set([...revokedAgents([...others.map((other) => other.state), state]), ...hub.revoked]);
    const active = state.activeAgents(me);
    const gone = active.filter((agent) => revoked.has(agent.id));
    if (gone.length > 0) return { entries: gone.map((agent) => ({ type: 'remove', subject: agent.id })) };
    const present = new Set(active.map((agent) => agent.id));
    const entries: LogFields[] = [];
    const planned: number[] = [];
    for (const wanted of hub.active) {
      if (revoked.has(wanted.id) || present.has(wanted.id)) continue;
      if (!addable(state, me, wanted.id, wanted.gen, planned)) continue;
      const add = agentAddOf([...others, log], me, wanted.id, wanted.gen) ?? wanted.add ?? null;
      // an agent that comes back needs the kind of access its user stated last in this log (ADR-4880)
      const stated = state.principals.get(wanted.id)?.access ?? null;
      if (add === null || (stated !== null && stated !== (add.access ?? null))) continue;
      entries.push({ ...add, alongside: true });
      planned.push(wanted.gen);
    }
    return entries.length === 0 ? null : { entries };
  };
}

/** A renewal is signed again once less than this is left of it: an open client renews about every four hours, and one
 *  opened only once a day still finds the last renewal running. */
export const RENEW_BELOW_MS = 20 * 3600 * 1000;

/** An agent whose renewal is due, and the identity that signs it. */
interface Due {
  readonly fields: FreshFields;
  readonly identity: Identity;
}

/** The agents of the user whose renewal is due, as the store knows the logs now (`renewAgents`). */
async function dueAgents(context: JobContext, run: JobRun, rows: readonly Row[]): Promise<Due[]> {
  const { store, prefs } = context;
  const { userId, identity } = store.getState().me;
  const log = orgEntry(store.getState().orgs, run.org).log;
  if (!current(context, run) || userId === null || identity === null || log === null) return [];
  const gone = new Set([
    ...revokedAgents([log.state, ...verifiedLogs(store).map((other) => other.state)]),
    ...(prefs?.revokedAgents(userId) ?? []),
  ]);
  const due: Due[] = [];
  for (const agent of log.state.activeAgents(userId)) {
    const row = rows.find((item) => item.agent_id === agent.id && item.state === 'active');
    if (row === undefined || agent.access !== 'full' || gone.has(agent.id)) continue;
    const fields = { agentId: agent.id, agentSig: b64uDecode(agent.sig), gen: agent.gen, userId };
    const now = context.now();
    const end = await ownFreshEnd(identity.sigPublic(), row.renewal, fields, now).catch(() => now);
    if (end - now < RENEW_BELOW_MS) due.push({ fields, identity });
  }
  return due;
}

/**
 * Renews the access of the user's agents with full access (ADR-4880): without a question, and only for an agent that
 * all of these call active – the hub's list, this org's verified log, and this browser's own memory of what the user
 * disconnected here – and whose kind of access the user signed as `full` in that log (an agent whose log names no kind
 * is never renewed; no text of the hub states one). Before it signs, it reads the log up to the head the hub serves now
 * and verifies it: a revocation in that chain ends the renewal, and a log that cannot be read or is refused renews
 * nothing (the run fails). Against a hub that serves an old head the passkey sign-in of this browser bounds it: without
 * the certificate of one, or longer than `FRESH_SIGN_IN_MS` after its session, nothing is signed, and a verifier would
 * refuse it. Returns the agents renewed.
 */
export async function renewAgents(context: JobContext, run: JobRun, rows: readonly Row[]): Promise<string[]> {
  const signer = context.signer?.() ?? null;
  if (signer === null || context.now() - (await sessionEnd(signer.certificate.statement)) > FRESH_SIGN_IN_MS) return [];
  if ((await dueAgents(context, run, rows)).length === 0) return [];
  await verifyOrgLog(context, run.org, run.generation);
  const renewed: string[] = [];
  for (const { fields, identity } of await dueAgents(context, run, rows)) {
    const body = await signFresh(identity.sig.privateKey, signer, fields, context.now());
    if (!current(context, run)) return renewed;
    await context.client.request('PUT', `/v1/me/agents/${fields.agentId}/renewal`, { body });
    renewed.push(fields.agentId);
  }
  return renewed;
}

/** One run for `org`; returns whether a batch was sent. */
export async function syncAgents(context: JobContext, run: JobRun): Promise<boolean> {
  const { store } = context;
  if (store.getState().me.identity === null || orgEntry(store.getState().orgs, run.org).log === null) return false;
  const { userId, identity } = store.getState().me;
  const confirmed = context.prefs?.confirmedAgents(userId!) ?? {};
  const rows = await fetchAgentRows(context.client);
  const hub = await hubAgents(rows, userId!, identity!.sigPublic(), confirmed);
  const orgContext: OrgContext = {
    store,
    client: context.client,
    now: context.now,
    refreshLog: (org) => verifyOrgLog(context, org, run.generation),
  };
  const planner = agentsPlanner(hub, verifiedLogs(store));
  const { built } = await submitBatch(orgContext, run.org, (log, me) =>
    current(context, run) ? planner(log, me) : null,
  );
  // after the batch, so that an agent it removed is not renewed
  await renewAgents(context, run, rows);
  return built !== null;
}
