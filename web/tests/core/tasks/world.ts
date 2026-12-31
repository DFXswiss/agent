// Test world of the task flows (U-WEB-ui-tasks core part): an org with a verified log built through `buildBatch`
// (tests/core/log/world.ts), the user's keys, a verified platform log with two certified devices, the user's own CK
// self-wrap, a store holding all of it, and a scriptable signed client (`METHOD path` → handler).
import { vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { Secret } from '../../../src/core/crypto/secret';
import { signWrap, wrapKey } from '../../../src/core/crypto/wrap';
import { verifyPlatformLog } from '../../../src/core/log/platform';
import { HubError } from '../../../src/core/net/signedFetch';
import type { StoredEvent } from '../../../src/core/net/sse';
import { createStore, type Store } from '../../../src/core/store';
import { setIdentity, setSession } from '../../../src/core/store/slices/me';
import { addKeys, ensureOrg, setLog, setPlatform } from '../../../src/core/store/slices/orgs';
import { SUBSCRIPTIONS } from '../../../src/core/subscriptions/kinds';
import type { TasksContext } from '../../../src/core/tasks/pull';
import { type Actor, actors, platformWith, T0, World } from '../log/world';
import { hubDevices } from '../requests/devices-hub';

export type Handler = (body: unknown, target: string) => unknown;

export interface Call {
  readonly method: string;
  readonly target: string;
  readonly body: unknown;
}

/** The summary as the hub answers a read of one variant (SUB-VARIANT): with `variant` the other one is null. */
function oneVariant(answer: unknown, target: string): unknown {
  const only = new URLSearchParams(target.split('?')[1] ?? '').get('variant');
  if (only === null || typeof answer !== 'object' || answer === null) return answer;
  return { ...answer, [only === 'fable' ? 'general' : 'fable']: null };
}

/** A signed client double: answers from `routes`, records every call; unknown routes are `404 not_found`. The rows a
 *  test gives `GET /v1/me/devices` are answered as the hub answers them (`can`, the order and `preferred` of a purpose;
 *  `requests/devices-hub.ts`), the device of a task's main session from `taskDevices`. */
export class FakeClient {
  readonly routes = new Map<string, Handler>();
  readonly calls: Call[] = [];
  readonly taskDevices: Record<string, string> = {};

  on(route: string, handler: Handler): this {
    this.routes.set(route, handler);
    return this;
  }

  async request(method: string, target: string, options: { body?: unknown } = {}): Promise<unknown> {
    this.calls.push({ method, target, body: options.body });
    const route = `${method} ${target.split('?')[0]}`;
    const handler = this.routes.get(route);
    if (handler === undefined) throw new HubError('not_found', 404);
    const answer = await handler(options.body, target);
    if (route === 'GET /v1/me/subscriptions/summary') return oneVariant(answer, target);
    return route === 'GET /v1/me/devices' ? hubDevices(answer, target, this.taskDevices) : answer;
  }

  /** The calls of one route. */
  of(route: string): Call[] {
    return this.calls.filter((call) => `${call.method} ${call.target.split('?')[0]}` === route);
  }
}

export interface TaskWorld {
  readonly world: World;
  readonly me: Actor;
  readonly ada: Actor;
  readonly devices: readonly Actor[];
  readonly platform: Awaited<ReturnType<typeof platformWith>>;
  readonly store: Store;
  readonly client: FakeClient;
  readonly context: TasksContext & { refreshLog: ReturnType<typeof vi.fn>; ingest: ReturnType<typeof vi.fn> };
  readonly ingested: { org: string; scope: string; items: readonly StoredEvent[] }[];
  readonly clock: { now: number };
  /** The user's own CK self-wrap (as `GET /v1/wraps` lists it). */
  readonly credWrap: Record<string, unknown>;
  readonly credKey: Secret;
  readonly org: string;
  readonly wg: string;
}

export interface WorldOptions {
  readonly private?: boolean;
  /** Act as a plain member (not admin) of the org. */
  readonly member?: boolean;
  /** Leave the platform log out of the store. */
  readonly noPlatform?: boolean;
}

export async function taskWorld(options: WorldOptions = {}): Promise<TaskWorld> {
  const [ada, bob, dev1, dev2] = await actors('ada', 'bob', 'dev1', 'dev2');
  const platform = await platformWith([dev1, dev2]);
  const world = await World.create(ada, { private: options.private ?? true });
  world.platform = platform.state;
  if (options.member) await world.admitUser(ada, bob, 'member');
  const me = options.member ? bob : ada;
  const store = createStore();
  setSession(store, me.id, { keyId: 'session.x', expiresAt: T0 + 3600_000 });
  setIdentity(store, me.identity);
  ensureOrg(store, world.org);
  setLog(store, world.org, world.log!);
  addKeys(store, world.org, world.held.get(me.id)!);
  if (!options.noPlatform) setPlatform(store, await verifyPlatformLog(platform.entries, platform.root));
  const credKey = Secret.of(new Uint8Array(32).fill(7));
  const slot = { scope: 'cred', scope_id: me.id, epoch: 1, recipient: me.id };
  const wrap = await wrapKey(b64uDecode(me.identity.public().kem), slot, credKey);
  const credWrap = {
    scope: 'cred',
    scope_id: me.id,
    epoch: 1,
    recipient_id: me.id,
    wrap,
    sig: await signWrap(me.identity.sig.privateKey, slot, wrap),
    wrapped_by: me.id,
  };
  const client = new FakeClient();
  const ingested: TaskWorld['ingested'] = [];
  const clock = { now: T0 };
  const context = {
    store,
    client,
    now: () => clock.now,
    refreshLog: vi.fn(async () => true),
    ingest: vi.fn(async (org: string, scope: string, items: readonly StoredEvent[]) => {
      ingested.push({ org, scope, items });
    }),
  };
  return {
    world,
    me,
    ada,
    devices: [dev1, dev2],
    platform,
    store,
    client,
    context,
    ingested,
    clock,
    credWrap,
    credKey,
    org: world.org,
    wg: world.defaultWg,
  };
}

/** The hub's figures of a 1 MiB, one-slot capacity with its slot free (`Capacity.fields`): nothing short. */
export const SMALL_FIGURES = {
  capacity_reasons: [],
  memory_use: { used_mib: 0, budget_mib: 1, share: 0, short: false, low_below_mib: 0.1 },
  load: null,
};

/** A candidate as `GET /v1/workgroups/{wg}/device-candidates` lists it. */
export function candidate(
  t: TaskWorld,
  index: number,
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  const device = t.devices[index]!;
  return {
    device_id: device.id,
    platform_seq: t.platform.seqs.get(device.id),
    pub: device.identity.public(),
    online: true,
    capacity: { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 0 },
    capacity_low: false,
    ...SMALL_FIGURES,
    ...overrides,
  };
}

/**
 * The facts the hub serves on a task row by its state (`agent_hub.sessions.rows.task_actions`,
 * contracts/changes/TASK-SESSION-FACTS.md); the shared fixture `task-get.response/valid/facts.json` holds the hub's
 * own values for both clients (`tests/ui/session-facts.test.tsx`).
 */
export function taskFacts(row: Record<string, unknown>): Record<string, unknown> {
  const times = [row.state_at, row.last_activity_at].filter((value): value is string => typeof value === 'string');
  const facts = {
    last_change_at: times.sort().at(-1),
    ...runtime(row.created_at, row.closed_at, row.state !== 'closed'),
  };
  if (row.state === 'closed') return { ...facts, actions: [] };
  // an analysis task and a task with the built-in orchestrator never change their profile (ADR-097, ADR-320)
  const orchestrator = (row.agent_profile as { name?: unknown } | null | undefined)?.name === 'orchestrator';
  const profile = row.analysis == null && !orchestrator ? ['set_profile'] : [];
  const start = row.main_session_id === null ? ['start_agent'] : [];
  return { ...facts, actions: ['close', 'rename_agent', 'set_identity', ...profile, 'set_modes', ...start] };
}

/** The facts the hub serves on a session row by its state (`agent_hub.sessions.rows.session_facts`). */
export function sessionFacts(row: Record<string, unknown>): Record<string, unknown> {
  const ended = row.state === 'stopped' || row.state === 'failed';
  const ending = ended || row.state === 'stopping';
  const controls = [...(row.state === 'working' ? ['interrupt'] : []), ...(ending ? [] : ['stop'])];
  const clock = !ended && row.state !== 'suspended';
  return { running: !ended, controls, ...runtime(row.first_working_at ?? row.created_at, row.ended_at, clock) };
}

/** `runtime_ms` and `runtime_since` as the hub serves them (`agent_hub.sessions.rows.runtime`). */
function runtime(start: unknown, end: unknown, running: boolean): Record<string, unknown> {
  const from = typeof start === 'string' ? Date.parse(start) : Number.NaN;
  if (Number.isNaN(from)) return {};
  if (typeof end === 'string') return { runtime_ms: Math.max(0, Date.parse(end) - from), runtime_since: null };
  return { runtime_ms: null, runtime_since: running ? start : null };
}

/** A task row (with the hub's facts by its state unless the test names them). */
export function taskRow(t: { org: string; wg: string; me: Actor }, overrides: Record<string, unknown> = {}) {
  const row = taskFields(t, overrides);
  return { ...taskFacts(row), ...row };
}

/** The program the hub runs a task without a combination with (`agent_hub.scheduler.sessionvms.program_sql`). */
const HUB_PROGRAM = SUBSCRIPTIONS[0].program;

function taskFields(t: { org: string; wg: string; me: Actor }, overrides: Record<string, unknown>) {
  return {
    task_id: '0190f000-0000-7000-8000-000000000001',
    org_id: t.org,
    wg_id: t.wg,
    owner_id: t.me.id,
    state: 'starting',
    state_reason: null,
    created_at: '2026-11-21T12:00:00.000Z',
    state_at: '2026-11-21T12:00:00.000Z',
    // the activity follows the creation time unless a test sets it (lists are ordered by activity, KOR-32)
    last_activity_at: (overrides.created_at as string | undefined) ?? '2026-11-21T12:00:00.000Z',
    closed_at: null,
    main_session_id: '0190f000-0000-7000-8000-0000000000a1',
    title_event_id: null,
    // the program as the hub names it for every task (`agent_hub.sessions.rows`, contracts/changes/
    // TASK-AGENT-PROGRAM.md): the one of the task's combination, else the one the hub runs a task without one with
    agent_program: (overrides.combination as { agent_program?: string } | undefined)?.agent_program ?? HUB_PROGRAM,
    ...overrides,
  };
}

/** A session row (with the hub's facts by its state unless the test names them). */
export function sessionRow(t: { org: string; wg: string; me: Actor }, overrides: Record<string, unknown> = {}) {
  const row = sessionFields(t, overrides);
  return { ...sessionFacts(row), ...row };
}

function sessionFields(t: { org: string; wg: string; me: Actor }, overrides: Record<string, unknown>) {
  return {
    session_id: '0190f000-0000-7000-8000-0000000000a1',
    task_id: '0190f000-0000-7000-8000-000000000001',
    org_id: t.org,
    wg_id: t.wg,
    owner_id: t.me.id,
    device_id: '0190f000-0000-7000-8000-0000000000d1',
    vm_id: null,
    parent_session_id: null,
    origin_operation_id: null,
    depth: 0,
    state: 'requested',
    state_reason: null,
    model_access: null,
    model_id: null,
    agent_kind: 'claude-code',
    agent_version: null,
    estimate_ms: 3000,
    created_at: '2026-11-21T12:00:00.000Z',
    ready_at: null,
    first_working_at: null,
    ended_at: null,
    ...overrides,
  };
}
