// Slice `agents` (06-web.md section 8.3, 11-agent-access.md section 4): the user's connected AI agents as
// `core/agents/list.ts` last loaded them from `GET /v1/me/agents` – state, times, and name and computer opened from the
// sealed label (null when the label does not open: an unknown agent). The list is the hub's, never the `?agent=` hint
// of a pairing. A user has any number of orchestrators at once (ADR-432): every confirmed or active agent
// (`activeOrchestrators`); confirming a new one adds it next to the others.
import type { AgentLabel } from '../../crypto/agent';
import type { Slice, Store, StoreState } from '../store';

export const AGENT_STATES = ['confirmed', 'expired', 'active', 'revoked'] as const;
export type AgentState = (typeof AGENT_STATES)[number];
/** The states of an agent that still has (or is about to get) access. */
export const LIVE_STATES: readonly AgentState[] = ['confirmed', 'active'];

export interface AgentEntry {
  readonly agentId: string;
  readonly state: AgentState;
  readonly label: AgentLabel | null;
  readonly createdAt: string;
  readonly confirmedAt: string;
  readonly claimedAt: string | null;
  readonly lastUsedAt: string | null;
  readonly revokedAt: string | null;
  /** The ID of the agent this one replaced at its confirmation (only rows from before ADR-432), or null. */
  readonly replaces: string | null;
  /** Paired from another computer (ADR-067); false when the hub does not say. */
  readonly remote: boolean;
  /** Signs with its own key as a sub-principal of the user (ADR-082); false when the hub does not say. */
  readonly ownIdentity: boolean;
  /** Held a copy of the user's identity at some time (paired before ADR-082): the copy keeps opening what is
   *  encrypted for the user; false when the hub does not say. */
  readonly heldIdentity: boolean;
  /** The certificate generation of an own-identity agent, else null. */
  readonly gen: number | null;
  /** Why a revoked agent was revoked (`revoked`, `replaced`, `unclaimed`, `session_ended`), else null. */
  readonly revokedReason: string | null;
  /** How many passkeys of its own the agent signs in with (ADR-5003; they end with it); 0 when the hub does not say. */
  readonly passkeys: number;
  /** The platform session the agent runs in (the orchestrator on DFX hardware, ADR-082 section 6), else null. */
  readonly sessionId: string | null;
  /** The hub's word that this active agent has full access (a local agent or the hosted orchestrator, never one made
   *  from a session); absent when the hub does not say. */
  readonly fullAccess?: boolean;
}

export interface AgentsState {
  readonly entries: readonly AgentEntry[] | null;
  readonly status: 'idle' | 'loading' | 'ready' | 'error';
  readonly code: string | null;
}

declare module '../store' {
  interface StoreState {
    agents: AgentsState;
  }
}

export const slice: Slice<'agents'> = {
  name: 'agents',
  initial: () => ({ entries: null, status: 'idle', code: null }),
};

export function setAgentsLoading(store: Store): void {
  store.update('agents', (state) => ({ ...state, status: 'loading', code: null }));
}

export function setAgents(store: Store, entries: readonly AgentEntry[]): void {
  store.update('agents', () => ({ entries, status: 'ready', code: null }));
}

export function setAgentsError(store: Store, code: string): void {
  store.update('agents', (state) => ({ ...state, status: 'error', code }));
}

/** The name of one of the user's agents (from its opened label), null when unknown or not loaded. */
export function agentName(state: StoreState, agentId: string): string | null {
  return state.agents.entries?.find((entry) => entry.agentId === agentId)?.label?.name ?? null;
}

/** Every orchestrator of the user (ADR-432: any number): the confirmed or active entries, newest first. */
export function activeOrchestrators(entries: readonly AgentEntry[] | null): AgentEntry[] {
  return (entries ?? []).filter((entry) => LIVE_STATES.includes(entry.state));
}

/** The newest orchestrator that runs on another computer (the shell's banner, ADR-067 section 4.4), else null. */
export function remoteOrchestrator(entries: readonly AgentEntry[] | null): AgentEntry | null {
  return activeOrchestrators(entries).find((entry) => entry.remote) ?? null;
}
