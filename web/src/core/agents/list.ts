// The user's connected agents (06-web.md section 8.3, 11-agent-access.md sections 4 and 5.3):
//
// - `loadAgents`: `GET /v1/me/agents` (newest first, as the hub sends them) into the `agents` slice; each label is
//   opened with the user's identity key (`crypto/agent.ts`), one that does not open is an unknown agent (label null).
//   Malformed rows are left out. `replaces` names the agent a row replaced at its confirmation (only rows from before ADR-432, else null);
//   `remote` marks an agent paired from another computer (ADR-067; a row without it, from a hub of before KOR-42, is
//   not remote). `loadAgentPage`: one page of the live or the ended agents with the hub's total, as the settings list
//   them (`state`, `before`, `limit`); it leaves the slice alone.
//   `own_identity`, `held_identity`, `gen`, `revoked_reason` and `session_id` (ADR-082; the orchestrator
//   session on DFX hardware) are false/null in a row of a hub that does not send them; `pub` and `cert` (when the hub sends them) only for the job. `fetchAgentRows` is the checked list without labels (the background job `agents`).
// - `revokeAgent` (`revoke.ts`, loaded when somebody disconnects): `DELETE /v1/me/agents/{id}`; `revokeAllAgents`: `DELETE /v1/me/agents` (→ the number revoked).
//   Both take effect at once at the hub; the list is loaded again afterwards, then the log clean-up runs at once
//   (`cleanUp`: the log job of every org of the user, which runs the job `agents` – the revoked agent is removed from
//   every log with its rotations – and the credential-key rotation after it, ADR-082 section 4).
// - `agentChanges`: how many notifications say that the user's agents changed elsewhere (`agent_paired_remote`, a
//   remote pairing confirmed in another client; `agent_revoked`); a new one makes the shell load the list again, so
//   the banner of a remote orchestrator (ADR-067 section 4.4) appears in every open client, not only after the
//   next sign-in.
import { openLabel } from '../crypto/agent';
import { isUuid7 } from '../encoding/ids';
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { LIMIT, type ListPage, pageTotal } from '../org/pages';
import { RequestError, requestErrorCode } from '../requests/client';
import { ACCOUNT_KIND, detailText, type NotificationRow } from '../store/slices/notifications';
import {
  type AgentEntry,
  AGENT_STATES,
  type AgentState,
  setAgents,
  setAgentsError,
  setAgentsLoading,
} from '../store/slices/agents';
import type { TasksContext } from '../tasks/pull';

type Context = Pick<TasksContext, 'store' | 'client'>;

/** The `agent.account_change` actions after which the agent list is loaded again. */
export const LIST_CHANGES: readonly string[] = ['agent_paired_remote', 'agent_revoked'];

/** The number of notification rows that report a change of the user's agents (module comment). */
export function agentChanges(rows: Readonly<Record<string, NotificationRow>>): number {
  return Object.values(rows).filter(
    (row) => row.kind === ACCOUNT_KIND && LIST_CHANGES.includes(detailText(row, 'action')),
  ).length;
}

const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));
const isTimeOrNull = (value: unknown): value is string | null => value === null || isTime(value);

export interface Row {
  readonly agent_id: string;
  readonly state: AgentState;
  readonly label_ct: string;
  readonly created_at: string;
  readonly confirmed_at: string;
  readonly claimed_at: string | null;
  readonly last_used_at: string | null;
  readonly revoked_at: string | null;
  readonly replaces: string | null;
  readonly remote?: boolean;
  readonly own_identity?: boolean;
  readonly held_identity?: boolean;
  readonly gen?: number | null;
  readonly revoked_reason?: string | null;
  /** The agent's public keys and certificate (hubs since KOR-57 stage b; checked by the job `agents`). */
  readonly pub?: { readonly kem: string; readonly sig: string } | null;
  readonly cert?: string | null;
  /** The orchestrator session of an agent on DFX hardware (ADR-082 section 6), else null. */
  readonly session_id?: string | null;
  /** Whether the agent is active and has full access (ADR-4749); only offers the dialog, and only `true` counts. */
  readonly full_access?: unknown;
  /** The agent's own passkeys (ADR-5003). */
  readonly passkeys?: readonly unknown[];
}

const isPub = (value: unknown): boolean =>
  value === undefined ||
  value === null ||
  (isRecord(value) && typeof value.kem === 'string' && typeof value.sig === 'string');

function isRow(value: unknown): value is Row {
  return (
    isRecord(value) &&
    isUuid7(value.agent_id) &&
    (AGENT_STATES as readonly unknown[]).includes(value.state) &&
    typeof value.label_ct === 'string' &&
    isTime(value.created_at) &&
    isTime(value.confirmed_at) &&
    isTimeOrNull(value.claimed_at) &&
    isTimeOrNull(value.last_used_at) &&
    isTimeOrNull(value.revoked_at) &&
    (value.replaces === null || isUuid7(value.replaces)) &&
    (value.remote === undefined || typeof value.remote === 'boolean') &&
    (value.own_identity === undefined || typeof value.own_identity === 'boolean') &&
    (value.held_identity === undefined || typeof value.held_identity === 'boolean') &&
    (value.gen === undefined ||
      value.gen === null ||
      (Number.isSafeInteger(value.gen) && (value.gen as number) >= 1)) &&
    (value.revoked_reason === undefined || value.revoked_reason === null || typeof value.revoked_reason === 'string') &&
    isPub(value.pub) &&
    (value.passkeys === undefined || Array.isArray(value.passkeys)) &&
    (value.cert === undefined || value.cert === null || typeof value.cert === 'string') &&
    (value.session_id === undefined || value.session_id === null || isUuid7(value.session_id))
  );
}

/** The checked rows of `GET /v1/me/agents` (malformed rows left out; a malformed answer is `unavailable`). */
export async function fetchAgentRows(client: Context['client']): Promise<Row[]> {
  const body = await client.request('GET', '/v1/me/agents');
  if (!isRecord(body) || !Array.isArray(body.agents)) throw new HubError('unavailable', 200);
  return body.agents.filter(isRow);
}

/** The entries of `rows`, their labels opened with the identity key of the signed-in user. */
async function openRows(context: Context, rows: () => Promise<readonly Row[]>): Promise<AgentEntry[]> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const entries: AgentEntry[] = [];
  for (const row of await rows()) {
    const label = await openLabel(identity.kem, row.agent_id, userId, row.label_ct).catch(() => null);
    entries.push({
      agentId: row.agent_id,
      state: row.state,
      label,
      createdAt: row.created_at,
      confirmedAt: row.confirmed_at,
      claimedAt: row.claimed_at,
      lastUsedAt: row.last_used_at,
      revokedAt: row.revoked_at,
      replaces: row.replaces,
      remote: row.remote === true,
      ownIdentity: row.own_identity === true,
      heldIdentity: row.held_identity === true,
      gen: row.gen ?? null,
      revokedReason: row.revoked_reason ?? null,
      passkeys: row.passkeys?.length ?? 0,
      sessionId: row.session_id ?? null,
      ...(row.full_access === true && { fullAccess: true }),
    });
  }
  return entries;
}

/** The halves of the list the hub pages: the agents with access (or about to get it), and the ended ones. */
export const AGENT_HALVES = ['live', 'ended'] as const;
export type AgentHalf = (typeof AGENT_HALVES)[number];

/** One page of the agents of `half` (null: all of them) newest first or in the order of the view asked for, below
 *  `before` (null: the first page). */
export interface AgentPage extends ListPage<AgentEntry> {
  /** Whether any live agent of the user holds a copy of the account key, whatever the page holds. */
  readonly liveHeld: boolean;
}

const AGENTS = '/v1/me/agents';

export async function loadAgentPage(
  context: Context,
  half: AgentHalf | null,
  before: string | null,
  limit = LIMIT,
  view?: HubView,
): Promise<AgentPage> {
  const { client } = context;
  return readViewed(client, AGENTS, view, before, async (asked) => {
    let body: Readonly<Record<string, unknown>> = {};
    const rows = await openRows(context, async () => {
      const query = new URLSearchParams({
        limit: String(limit),
        ...(half !== null && { state: half }),
        ...(asked !== null && { sort: asked.sort }),
        ...(before !== null && { before }),
      });
      const answer = await client.request('GET', `${AGENTS}?${query.toString()}`);
      if (!isRecord(answer) || !Array.isArray(answer.agents)) throw new HubError('unavailable', 200);
      body = answer;
      return answer.agents.filter(isRow);
    });
    return {
      rows,
      nextBefore: typeof body.next_before === 'string' ? body.next_before : null,
      truncated: false,
      ...pageTotal(body),
      liveHeld: body.live_held === true,
    };
  });
}

/** Loads and opens the list (module comment); failures land in the slice with their code. */
export async function loadAgents(context: Context): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  setAgentsLoading(store);
  try {
    const entries = await openRows(context, () => fetchAgentRows(context.client));
    if (store.generation === generation) setAgents(store, entries);
  } catch (error) {
    if (store.generation === generation) setAgentsError(store, requestErrorCode(error));
  }
}
