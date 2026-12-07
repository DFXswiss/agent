// KOR-52 (ADR-095 section 4): the agent actors of the audit – the page's `actors` as sent (keyed by session IDs), each
// entry checked against `audit_agent` when a row names it, and the actor's kind, the hub's handles (rule E-58: shown as
// sent, never built here), its task and person.
import { describe, expect, it } from 'vitest';
import { agentActor, isAuditAgent } from '../../../src/core/monitoring/actors';
import { parseAuditPage } from '../../../src/core/monitoring/audit';
import { auditRow, DEV, ORG, S1, S2, T0, TASK, WG } from './fixtures';

describe('agent actors (ADR-095 section 4)', () => {
  const agent = (extra: Record<string, unknown> = {}) => ({
    task_id: TASK,
    number: 42,
    agent_path: null,
    parent_session_id: null,
    handle: '#42',
    main_handle: '#42',
    ...extra,
  });
  const sub = agent({ agent_path: '1.2', parent_session_id: S1, handle: '#42.1.2' });

  it('keeps the well-formed agents of a page keyed by session', () => {
    const actors = { [S1]: agent(), [S2]: sub, 'not-a-session': agent(), [WG]: agent({ handle: '42' }) };
    // as sent, keyed by session IDs only (the entries are checked where a row names them)
    expect(parseAuditPage({ rows: [], next_before: null, actors }).actors).toEqual({
      [S1]: agent(),
      [S2]: sub,
      [WG]: agent({ handle: '42' }),
    });
    expect(parseAuditPage({ rows: [], next_before: null, actors: 'x' }).actors).toEqual({});
    expect(isAuditAgent(agent())).toBe(true);
    expect(isAuditAgent(sub)).toBe(true);
    for (const bad of [
      null,
      agent({ task_id: 'x' }),
      agent({ task_id: 7 }),
      agent({ handle: undefined }),
      agent({ handle: 42 }),
      agent({ handle: '#0' }),
      agent({ handle: '#42.0' }),
      agent({ main_handle: undefined }),
      agent({ main_handle: '#42.1' }),
    ]) {
      expect(isAuditAgent(bad)).toBe(false);
    }
  });

  it('names the main agent or the subagent by the hub handles, its main agent and the person it acted for', () => {
    // a handle the hub sends is shown as it is, even where its number and path would say otherwise
    const actors = { [S1]: agent(), [S2]: sub, [DEV]: agent({ handle: '#7.3', main_handle: '#7' }) };
    const row = (extra: Record<string, unknown>) => parseAuditPage({ rows: [auditRow(1, T0, extra)] }).rows[0]!;
    expect(agentActor(row({ actor_kind: 'main_agent', actor_id: S1, on_behalf_of: ORG }), actors)).toEqual({
      kind: 'main_agent',
      handle: '#42',
      main: '#42',
      task: TASK,
      onBehalfOf: ORG,
    });
    expect(agentActor(row({ actor_kind: 'subagent', actor_id: S2 }), actors)).toEqual({
      kind: 'subagent',
      handle: '#42.1.2',
      main: '#42',
      task: TASK,
      onBehalfOf: null,
    });
    expect(agentActor(row({ actor_kind: 'subagent', actor_id: DEV }), actors)).toMatchObject({
      handle: '#7.3',
      main: '#7',
    });
    // an entry that breaks `audit_agent` names no agent
    expect(agentActor(row({ actor_kind: 'main_agent', actor_id: WG }), { [WG]: agent({ handle: '42' }) })).toBeNull();
    expect(agentActor(row({ actor_kind: 'main_agent', actor_id: ORG }), actors)).toBeNull();
    expect(agentActor(row({ actor_kind: 'main_agent', actor_id: 'toString' }), actors)).toBeNull();
    expect(agentActor(row({ actor_kind: 'main_agent', actor_id: null }), actors)).toBeNull();
    expect(agentActor(row({ actor_kind: 'user' }), actors)).toBeNull();
  });
});
