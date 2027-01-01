// The user's connected agents (11-agent-access.md sections 4 and 5.3): list with opened labels (unknown agent when a
// label does not open), the agent an old row replaced, every orchestrator, malformed rows left out, failures with
// their code, revoking one and all with the log clean-up right after it; the fields of an agent with its own identity
// (ADR-082).
import { describe, expect, it } from 'vitest';
import { Prefs } from '../../../src/core/account/prefs';
import { agentChanges, fetchAgentRows, loadAgentPage, loadAgents } from '../../../src/core/agents/list';
import { revokeAgent, revokeAllAgents } from '../../../src/core/agents/revoke';
import { sealLabel } from '../../../src/core/crypto/agent';
import { Identity } from '../../../src/core/crypto/keys';
import { HubError } from '../../../src/core/net/signedFetch';
import { activeOrchestrators, agentName, remoteOrchestrator } from '../../../src/core/store/slices/agents';
import { setIdentity } from '../../../src/core/store/slices/me';
import { ensureOrg } from '../../../src/core/store/slices/orgs';
import { AGENT, agentWorld, OTHER, USER } from './world';

const T = '2026-11-23T12:00:00.000Z';
const row = (agent_id: string, label_ct: string, extra: Record<string, unknown> = {}) => ({
  agent_id,
  state: 'active',
  label_ct,
  created_at: T,
  confirmed_at: T,
  claimed_at: T,
  last_used_at: null,
  revoked_at: null,
  replaces: null,
  ...extra,
});

describe('loadAgents', () => {
  it('opens the labels and keeps unknown agents', async () => {
    let agents: unknown[] = [];
    const w = await agentWorld(() => ({ agents }));
    const label = await sealLabel(w.identity.kemPublic(), AGENT, USER, { name: 'Claude Code', host: 'Mac' });
    const foreign = await sealLabel((await Identity.generate()).kemPublic(), OTHER, USER, { name: 'x', host: 'y' });
    agents = [
      row(AGENT, label, { replaces: OTHER }),
      row(OTHER, foreign, { state: 'revoked', revoked_at: T }),
      row('junk', label),
      row(OTHER, label, { replaces: 'passkey' }),
    ];
    await loadAgents(w.context);
    const entries = w.store.getState().agents.entries!;
    expect(entries.map((entry) => [entry.agentId, entry.label?.name ?? null, entry.replaces])).toEqual([
      [AGENT, 'Claude Code', OTHER],
      [OTHER, null, null],
    ]);
    expect(activeOrchestrators(entries).map((entry) => entry.agentId)).toEqual([AGENT]);
    expect(activeOrchestrators(null)).toEqual([]);
    expect(w.store.getState().agents.status).toBe('ready');
    expect(agentName(w.store.getState(), AGENT)).toBe('Claude Code');
    expect(agentName(w.store.getState(), OTHER)).toBeNull();
    expect(agentName(w.store.getState(), USER)).toBeNull();
    expect(entries.map((entry) => entry.remote)).toEqual([false, false]);
    expect(remoteOrchestrator(entries)).toBeNull();
  });

  it('marks agents paired from another computer; a row without the field is not remote (ADR-067)', async () => {
    let agents: unknown[] = [];
    const w = await agentWorld(() => ({ agents }));
    const label = await sealLabel(w.identity.kemPublic(), AGENT, USER, { name: 'Claude Code', host: 'server' });
    agents = [
      row(AGENT, label, { remote: true }),
      row(OTHER, label, { remote: false }),
      row(USER, label, { remote: 1 }),
    ];
    await loadAgents(w.context);
    const entries = w.store.getState().agents.entries!;
    expect(entries.map((entry) => [entry.agentId, entry.remote])).toEqual([
      [AGENT, true],
      [OTHER, false],
    ]);
    expect(remoteOrchestrator(entries)?.agentId).toBe(AGENT);
    expect(remoteOrchestrator(entries.slice(1))).toBeNull();
    expect(remoteOrchestrator(null)).toBeNull();
    // several orchestrators (ADR-432): the remote one is named even when a newer local one exists
    expect(remoteOrchestrator([entries[1]!, entries[0]!])?.agentId).toBe(AGENT);
    expect(activeOrchestrators(entries).map((entry) => entry.agentId)).toEqual([AGENT, OTHER]);
  });

  it('reads the fields of an agent with its own identity; a hub without them gives false and null (ADR-082)', async () => {
    let agents: unknown[] = [];
    const w = await agentWorld(() => ({ agents }));
    const label = await sealLabel(w.identity.kemPublic(), AGENT, USER, { name: 'Claude Code', host: 'Mac' });
    agents = [
      row(AGENT, label, { own_identity: true, held_identity: false, gen: 3, revoked_reason: null, passkeys: [{}] }),
      row(OTHER, label, { state: 'revoked', held_identity: true, gen: null, revoked_reason: 'replaced' }),
      row(USER, label),
      row(USER, label, { own_identity: 'yes' }),
      row(USER, label, { held_identity: 1 }),
      row(USER, label, { gen: 0 }),
      row(USER, label, { gen: 1.5 }),
      row(USER, label, { revoked_reason: 7 }),
      row(USER, label, { pub: 'x' }),
      row(USER, label, { pub: { kem: 'k' } }),
      row(USER, label, { cert: 1 }),
      row(USER, label, { passkeys: 1 }),
      row(USER, label, { pub: { kem: 'k', sig: 's' }, cert: 'c' }),
      row(USER, label, { pub: null, cert: null }),
    ];
    await loadAgents(w.context);
    const entries = w.store.getState().agents.entries!;
    expect(entries.map((e) => [e.agentId, e.ownIdentity, e.heldIdentity, e.gen, e.revokedReason])).toEqual([
      [AGENT, true, false, 3, null],
      [OTHER, false, true, null, 'replaced'],
      [USER, false, false, null, null],
      [USER, false, false, null, null],
      [USER, false, false, null, null],
    ]);
    expect(entries.map((e) => e.passkeys)).toEqual([1, 0, 0, 0, 0]);
    expect((await fetchAgentRows(w.client)).map((r) => r.agent_id)).toEqual([AGENT, OTHER, USER, USER, USER]);
  });

  it('records failures with their code and drops answers after a sign-out', async () => {
    const w = await agentWorld(() => {
      throw new HubError('forbidden', 403);
    });
    await loadAgents(w.context);
    expect(w.store.getState().agents).toMatchObject({ status: 'error', code: 'forbidden' });
    const malformed = await agentWorld(() => ({ agents: 'x' }));
    await loadAgents(malformed.context);
    expect(malformed.store.getState().agents.code).toBe('unavailable');
    setIdentity(malformed.store, null);
    await loadAgents(malformed.context);
    expect(malformed.store.getState().agents.code).toBe('unauthorized');
    const gone = await agentWorld(() => {
      gone.store.reset();
      return { agents: [] };
    });
    await loadAgents(gone.context);
    expect(gone.store.getState().agents.entries).toBeNull();
    const failing = await agentWorld(() => {
      failing.store.reset();
      throw new Error('network');
    });
    await loadAgents(failing.context);
    expect(failing.store.getState().agents.status).toBe('idle');
  });
});

describe('loadAgentPage', () => {
  it('reads one page of a half with the total of the hub and leaves the slice alone', async () => {
    const targets: string[] = [];
    let answer: unknown = {};
    const w = await agentWorld((_method, target) => {
      targets.push(target);
      return answer;
    });
    const label = await sealLabel(w.identity.kemPublic(), AGENT, USER, { name: 'Claude Code', host: 'Mac' });
    answer = { agents: [row(AGENT, label), row('junk', label)], next_before: 'c', total: 12, live_held: true };
    const page = await loadAgentPage(w.context, 'live', null, 10);
    expect(page.rows.map((entry) => [entry.agentId, entry.label?.name])).toEqual([[AGENT, 'Claude Code']]);
    expect(page).toMatchObject({ nextBefore: 'c', truncated: false, total: 12, liveHeld: true });
    answer = { agents: [], next_before: null };
    expect(await loadAgentPage(w.context, null, 'c')).toEqual({
      rows: [],
      nextBefore: null,
      truncated: false,
      liveHeld: false,
    });
    expect(targets).toEqual(['/v1/me/agents?limit=10&state=live', '/v1/me/agents?limit=100&before=c']);
    expect(w.store.getState().agents.status).toBe('idle');
    // the order of the hub, also of one half (LISTS-VIEWS-ACCOUNT)
    const oldest = { sort: 'oldest', text: '', filters: {} } as const;
    expect(await loadAgentPage(w.context, 'ended', 'c', 10, oldest)).toMatchObject({ rows: [], viewed: true });
    expect(targets.at(-1)).toBe('/v1/me/agents?limit=10&state=ended&sort=oldest&before=c');
    answer = { agents: 'x' };
    await expect(loadAgentPage(w.context, 'ended', null)).rejects.toMatchObject({ code: 'unavailable' });
    setIdentity(w.store, null);
    await expect(loadAgentPage(w.context, 'ended', null)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe('revoking', () => {
  it('disconnects one or all, reloads and runs the log job of every org right after it', async () => {
    const calls: string[] = [];
    let answer: unknown = { revoked: 2 };
    const w = await agentWorld((method, target) => {
      calls.push(`${method} ${target}`);
      return method === 'GET' ? { agents: [] } : answer;
    });
    ensureOrg(w.store, 'org-b');
    ensureOrg(w.store, 'org-a');
    const refreshLog = async (org: string) => {
      calls.push(`log ${org}`);
      return true;
    };
    const items = new Map<string, string>();
    const prefs = new Prefs({
      getItem: (key) => items.get(key) ?? null,
      setItem: (key, value) => void items.set(key, value),
      removeItem: (key) => void items.delete(key),
    });
    const context = { ...w.context, refreshLog, prefs };
    await revokeAgent(context, AGENT);
    // this browser remembers it, whatever the hub lists later (ADR-4880)
    expect(prefs.revokedAgents(USER)).toEqual([AGENT]);
    expect(await revokeAllAgents(context)).toBe(2);
    answer = {};
    expect(await revokeAllAgents(context)).toBe(0);
    expect(calls.slice(0, 8)).toEqual([
      `DELETE /v1/me/agents/${AGENT}`,
      'GET /v1/me/agents',
      'log org-a',
      'log org-b',
      'DELETE /v1/me/agents',
      'GET /v1/me/agents',
      'log org-a',
      'log org-b',
    ]);
  });
});

describe('agentChanges', () => {
  // the hub's detail of the row (rule E-58); the client reads no reference
  const note = (id: string, kind: string, action: string | null) => ({
    notification_id: id,
    kind,
    org_id: null,
    wg_id: null,
    task_id: null,
    ref: null,
    detail: action === null ? null : { action, agent: OTHER, target: AGENT },
    target: { kind: 'settings' },
    created_at: T,
    read_at: null,
  });

  it('counts the notifications of a remote pairing or a revoked agent (ADR-067 section 4.4)', () => {
    expect(agentChanges({})).toBe(0);
    const rows = {
      a: note('a', 'agent.account_change', 'agent_paired_remote'),
      b: note('b', 'agent.account_change', 'agent_revoked'),
      c: note('c', 'agent.account_change', 'passkey_removed'),
      d: note('d', 'agent.account_change', null),
      e: note('e', 'whiteboard.entry', 'agent_paired_remote'),
    };
    expect(agentChanges(rows)).toBe(2);
  });
});
