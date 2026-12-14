// U-WEB-work-types (ADR-906 section 2; WM-06): the own issue types of an organization as the hub answers them - level,
// icon code and colour, read once per organization and sign-in, archived ones included - for the type icon.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { typesFailed } from '../../../src/core/store/slices/work';
import { loadTypes, ownTypes, selectOwnType, TYPES_MAX } from '../../../src/core/work/types';
import issueTypes from '../../../../contracts/fixtures/api/org-issue-types.response/valid/basic.json';
import { taskWorld } from '../tasks/world';
import { OWN_TYPE } from './fixtures';

const own = (overrides: Record<string, unknown> = {}) => ({
  type_id: OWN_TYPE,
  level: 'standard',
  icon: 'research',
  color: 'purple',
  created_by: 'u',
  created_at: '2026-12-01T00:00:00.000Z',
  archived_at: null,
  ...overrides,
});

describe('the own types of an answer', () => {
  it('takes the fixture of the contract and each type in its form', () => {
    expect(ownTypes(issueTypes)).not.toBeNull();
    expect(ownTypes({ types: [own()] })).toEqual({
      [OWN_TYPE]: { level: 'standard', icon: 'research', color: 'purple' },
    });
    expect(ownTypes({ types: [own({ color: null })] })![OWN_TYPE]!.color).toBeNull();
  });

  it('refuses an answer out of form as a whole', () => {
    for (const body of [
      null,
      {},
      { types: 'x' },
      { types: Array.from({ length: TYPES_MAX + 1 }, () => own()) },
      { types: [5] },
      { types: [own({ type_id: 3 })] },
      { types: [own({ level: 'huge' })] },
      { types: [own({ icon: 'zap' })] },
      { types: [own({ color: 'teal' })] },
    ]) {
      expect(ownTypes(body)).toBeNull();
    }
  });
});

describe('the read of the own types', () => {
  it('reads once per sign-in and keeps a type for its icon', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ built_in: [], types: [own()], icons: [], colors: [] }));
    expect(selectOwnType(t.org, OWN_TYPE)(t.store.getState())).toBeNull();
    await Promise.all([loadTypes(t.context, t.org), loadTypes(t.context, t.org)]);
    await loadTypes(t.context, t.org);
    expect(t.client.of(`GET /v1/orgs/${t.org}/issue-types`)).toHaveLength(1);
    expect(t.client.calls[0]!.target).toContain('archived=true');
    expect(selectOwnType(t.org, OWN_TYPE)(t.store.getState())).toEqual({
      level: 'standard',
      icon: 'research',
      color: 'purple',
    });
    expect(selectOwnType(t.org, 'other')(t.store.getState())).toBeNull();
  });

  it('reads again after a failure, and keeps the types read before', async () => {
    const t = await taskWorld();
    let answer: unknown = { types: [own()] };
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => {
      if (answer instanceof Error) throw answer;
      return answer;
    });
    answer = new HubError('unavailable', 503);
    await loadTypes(t.context, t.org);
    expect(t.store.getState().work.types[t.org]?.status).toBe('error');
    answer = { types: 'broken' };
    await loadTypes(t.context, t.org);
    expect(t.store.getState().work.types[t.org]?.status).toBe('error');
    answer = { types: [own()] };
    await loadTypes(t.context, t.org);
    expect(t.store.getState().work.types[t.org]).toMatchObject({ status: 'ready' });
    expect(t.client.of(`GET /v1/orgs/${t.org}/issue-types`)).toHaveLength(3);
  });

  it('marks a failure also of an organization it never read', async () => {
    const t = await taskWorld();
    typesFailed(t.store, 'other');
    expect(t.store.getState().work.types.other).toEqual({ status: 'error', types: {} });
  });

  it('writes nothing into the store of the next sign-in', async () => {
    const t = await taskWorld();
    let release: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => new Promise((resolve) => (release = resolve)));
    const read = loadTypes(t.context, t.org);
    t.store.reset();
    release({ types: [own()] });
    await read;
    expect(t.store.getState().work.types[t.org]).toBeUndefined();
    // a failure after the sign-out marks nothing either
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => new Promise((_, reject) => (release = reject)));
    const failing = loadTypes(t.context, t.org);
    t.store.reset();
    release(new HubError('unavailable', 503));
    await failing;
    expect(t.store.getState().work.types[t.org]).toBeUndefined();
  });
});
