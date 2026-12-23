// U-WEB-work-config (ADR-906 sections 1 and 2; WM-19a): the reads and writes of the organization's configuration - the
// answers of the issue types and the resolutions checked against their contracts, the names of `type.profile` and
// `resolution.profile` as the reader sees them, a name written after the hub's row, and the writes of a move.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  archiveConfig,
  checkedName,
  CONFIG_KIND,
  configName,
  configNames,
  moveWrites,
  nextPosition,
  parseIssueTypes,
  parseResolutionRows,
  putIssueType,
  putResolution,
  readConfigNames,
  readIssueTypes,
  readResolutions,
  writeConfigName,
} from '../../../src/core/work/config';
import { RESOLUTION_KIND, TYPE_KIND } from '../../../src/core/work/names';
import { taskWorld } from '../tasks/world';
import { putSealed, sealed } from './fixtures';
import typesFixture from '../../../../contracts/fixtures/api/org-issue-types.response/valid/basic.json';
import resolutionsFixture from '../../../../contracts/fixtures/api/org-resolutions.response/valid/basic.json';

const A = '0190f000-0000-7000-8000-0000000a0001';
const B = '0190f000-0000-7000-8000-0000000a0002';
const C = '0190f000-0000-7000-8000-0000000a0003';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const AT = '2026-12-23T08:00:00.000Z';

const resolution = (id: string, position: number, archived: string | null = null) => ({
  resolution_id: id,
  position,
  created_by: USER,
  created_at: AT,
  archived_at: archived,
});
const ownType = (id: string, extra: Record<string, unknown> = {}) => ({
  type_id: id,
  level: 'standard',
  icon: 'feature',
  color: 'blue',
  created_by: USER,
  created_at: AT,
  archived_at: null,
  ...extra,
});
const BUILT_IN = [
  { issue_type: 'epic', level: 'epic', icon: 'epic' },
  { issue_type: 'task', level: 'standard', icon: 'task' },
];
const row = (id: string, position: number, archived = false) => ({ id, position, archived });

describe('the answers of the configuration', () => {
  it('reads the resolutions in the hub order, archived ones marked, and refuses an answer out of form', () => {
    expect(parseResolutionRows({ resolutions: [resolution(A, 0), resolution(B, 3, AT)] })).toEqual([
      row(A, 0),
      row(B, 3, true),
    ]);
    expect(parseResolutionRows(resolutionsFixture)).not.toBeNull();
    for (const body of [
      null,
      { resolutions: 'no' },
      { resolutions: Array.from({ length: 101 }, (_, index) => resolution(A, index)) },
      { resolutions: [{ ...resolution(A, 0), resolution_id: 7 }] },
      { resolutions: [{ ...resolution(A, 0), position: 1.5 }] },
      { resolutions: [{ ...resolution(A, 0), archived_at: 3 }] },
      { resolutions: ['no'] },
    ]) {
      expect(parseResolutionRows(body)).toBeNull();
    }
  });

  it('reads the built-in and the own types and refuses an answer out of form', () => {
    expect(
      parseIssueTypes({ built_in: BUILT_IN, types: [ownType(A), ownType(B, { color: null, archived_at: AT })] }),
    ).toEqual({
      builtIn: [
        { type: 'epic', level: 'epic', icon: 'epic' },
        { type: 'task', level: 'standard', icon: 'task' },
      ],
      types: [
        { id: A, level: 'standard', icon: 'feature', color: 'blue', archived: false },
        { id: B, level: 'standard', icon: 'feature', color: null, archived: true },
      ],
    });
    expect(parseIssueTypes(typesFixture)).not.toBeNull();
    for (const body of [
      null,
      { built_in: BUILT_IN },
      { built_in: 'no', types: [] },
      { built_in: BUILT_IN, types: Array.from({ length: 101 }, () => ownType(A)) },
      { built_in: [{ issue_type: 'custom', level: 'standard', icon: 'task' }], types: [] },
      { built_in: [{ issue_type: 'task', level: 'top', icon: 'task' }], types: [] },
      { built_in: ['no'], types: [] },
      { built_in: [], types: [{ ...ownType(A), type_id: 1 }] },
      { built_in: [], types: [ownType(A, { level: 'top' })] },
      { built_in: [], types: [ownType(A, { icon: 'rocket' })] },
      { built_in: [], types: [ownType(A, { color: 'teal' })] },
      { built_in: [], types: [ownType(A, { archived_at: 4 })] },
      { built_in: [], types: ['no'] },
    ]) {
      expect(parseIssueTypes(body)).toBeNull();
    }
  });
});

describe('the reads of the configuration', () => {
  it('reads every resolution with the archived ones, and an answer out of form is no answer', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({ resolutions: [resolution(A, 0)] }));
    expect(await readResolutions(t.context, t.org)).toEqual([row(A, 0)]);
    expect(t.client.of(`GET /v1/orgs/${t.org}/resolutions`)[0]!.target).toContain('?archived=true');
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({ resolutions: 'no' }));
    await expect(readResolutions(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('reads the issue types and puts the own ones into the slice every type icon reads', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ built_in: BUILT_IN, types: [ownType(A)] }));
    const found = await readIssueTypes(t.context, t.org);
    expect(found.types.map((type) => type.id)).toEqual([A]);
    expect(t.store.getState().work.types[t.org]).toEqual({
      status: 'ready',
      types: { [A]: { level: 'standard', icon: 'feature', color: 'blue' } },
    });
    expect(t.client.of(`GET /v1/orgs/${t.org}/issue-types`)[0]!.target).toContain('?archived=true');
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ built_in: BUILT_IN }));
    await expect(readIssueTypes(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('writes nothing into the store of the next person when the answer comes after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => {
      t.store.reset();
      return { built_in: BUILT_IN, types: [ownType(A)] };
    });
    await readIssueTypes(t.context, t.org);
    expect(t.store.getState().work.types[t.org]).toBeUndefined();
  });

  it('reads the names of a kind to the start', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    expect(await readConfigNames(t.context, t.org, TYPE_KIND)).toBe(0);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=type.profile');
  });
});

describe('the names of the configuration', () => {
  it('says a name, a locked name and a row without one', async () => {
    const t = await taskWorld();
    expect(configName(undefined, TYPE_KIND, A)).toEqual({ kind: 'none' });
    putSealed(t.store, t.org, [
      sealed(t.org, 1, TYPE_KIND, A, { name: 'Spike' }),
      sealed(t.org, 2, TYPE_KIND, A, { name: 'Research spike' }),
      sealed(t.org, 3, TYPE_KIND, B, { name: 'Old' }),
      sealed(t.org, 4, TYPE_KIND, B, null, 'locked'),
      sealed(t.org, 5, TYPE_KIND, C, { name: 'x'.repeat(61) }),
    ]);
    // the locked entry carries its ref in its raw header only
    const scope = t.store.getState().events[t.org]!;
    const locked = scope.entries.get(4)!;
    (locked.event as { header: Record<string, unknown> }).header.ref = B;
    expect(configName(scope, TYPE_KIND, A)).toEqual({ kind: 'named', name: 'Research spike' });
    expect(configName(scope, TYPE_KIND, B)).toEqual({ kind: 'locked' });
    expect(configName(scope, TYPE_KIND, C)).toEqual({ kind: 'none' });
    expect(configName(scope, RESOLUTION_KIND, A)).toEqual({ kind: 'none' });
    expect([...configNames(scope, TYPE_KIND, [A, C]).entries()]).toEqual([
      [A, { kind: 'named', name: 'Research spike' }],
      [C, { kind: 'none' }],
    ]);
  });

  it('takes a name of 1 to 60 characters on one line, trimmed', () => {
    expect(checkedName('  Spike  ')).toBe('Spike');
    expect(checkedName('x'.repeat(60))).toBe('x'.repeat(60));
    for (const text of ['', '   ', 'x'.repeat(61), 'two\nlines', 'a\rb']) expect(checkedName(text)).toBeNull();
  });

  it('seals a name after reading the newest one of its ref', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 900 }] }));
    await writeConfigName(t.context, t.org, RESOLUTION_KIND, A, 'Won’t do');
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain(`ref=${A}`);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(t.ingested.at(-1)!.items[0]!.scope_seq).toBe(900);
  });
});

describe('the writes of the configuration', () => {
  it('stores a resolution at a position and refuses an answer of another one', async () => {
    const t = await taskWorld();
    t.client.on(`PUT /v1/orgs/${t.org}/resolutions/${A}`, () => ({ resolution: resolution(A, 4) }));
    expect(await putResolution(t.context, t.org, A, 4)).toEqual(row(A, 4));
    expect(t.client.of(`PUT /v1/orgs/${t.org}/resolutions/${A}`)[0]!.body).toEqual({ position: 4 });
    t.client.on(`PUT /v1/orgs/${t.org}/resolutions/${A}`, () => ({ resolution: resolution(B, 4) }));
    await expect(putResolution(t.context, t.org, A, 4)).rejects.toBeInstanceOf(HubError);
    t.client.on(`PUT /v1/orgs/${t.org}/resolutions/${A}`, () => 'no');
    await expect(putResolution(t.context, t.org, A, 4)).rejects.toBeInstanceOf(HubError);
  });

  it('stores an own type with its level, icon and colour and refuses an answer of another one', async () => {
    const t = await taskWorld();
    const fields = { level: 'subtask', icon: 'chore', color: null } as const;
    t.client.on(`PUT /v1/orgs/${t.org}/issue-types/${A}`, () => ({ type: ownType(A, fields) }));
    expect(await putIssueType(t.context, t.org, A, fields)).toEqual({ id: A, ...fields, archived: false });
    expect(t.client.of(`PUT /v1/orgs/${t.org}/issue-types/${A}`)[0]!.body).toEqual(fields);
    t.client.on(`PUT /v1/orgs/${t.org}/issue-types/${A}`, () => ({ type: ownType(B) }));
    await expect(putIssueType(t.context, t.org, A, fields)).rejects.toBeInstanceOf(HubError);
    t.client.on(`PUT /v1/orgs/${t.org}/issue-types/${A}`, () => null);
    await expect(putIssueType(t.context, t.org, A, fields)).rejects.toBeInstanceOf(HubError);
  });

  it('archives and restores, and takes only the answer of the object in its new state', async () => {
    const t = await taskWorld();
    t.client.on(`POST /v1/orgs/${t.org}/resolutions/${A}/archive`, () => ({ resolution: resolution(A, 0, AT) }));
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${A}/unarchive`, () => ({ type: ownType(A) }));
    await archiveConfig(t.context, t.org, 'resolutions', A, true);
    await archiveConfig(t.context, t.org, 'issue-types', A, false);
    expect(t.client.of(`POST /v1/orgs/${t.org}/resolutions/${A}/archive`)[0]!.body).toEqual({});
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${A}/unarchive`, () => ({ type: ownType(A, { archived_at: AT }) }));
    await expect(archiveConfig(t.context, t.org, 'issue-types', A, false)).rejects.toBeInstanceOf(HubError);
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${A}/unarchive`, () => ({ type: ownType(B) }));
    await expect(archiveConfig(t.context, t.org, 'issue-types', A, false)).rejects.toBeInstanceOf(HubError);
    t.client.on(`POST /v1/orgs/${t.org}/resolutions/${A}/archive`, () => 'no');
    await expect(archiveConfig(t.context, t.org, 'resolutions', A, true)).rejects.toBeInstanceOf(HubError);
  });

  it('places a new resolution after every stored one, at most at the highest position', () => {
    expect(nextPosition([])).toBe(0);
    expect(nextPosition([row(A, 2), row(B, 7, true), row(C, 1)])).toBe(8);
    expect(nextPosition([row(A, 9999)])).toBe(9999);
  });

  it('moves a live resolution one step with the fewest writes, and gives equal positions distinct ones', () => {
    const rows = [row(A, 0), row(B, 1, true), row(C, 2)];
    // B is archived: C is the second live one
    expect(moveWrites(rows, C, -1)).toEqual([
      { id: C, position: 0 },
      { id: A, position: 1 },
    ]);
    expect(moveWrites(rows, A, 1)).toEqual([
      { id: C, position: 0 },
      { id: A, position: 1 },
    ]);
    expect(moveWrites([row(A, 0), row(B, 0), row(C, 0)], A, 1)).toEqual([
      { id: A, position: 1 },
      { id: C, position: 2 },
    ]);
    expect(moveWrites(rows, A, -1)).toEqual([]);
    expect(moveWrites(rows, C, 1)).toEqual([]);
    expect(moveWrites(rows, B, -1)).toEqual([]);
    expect(moveWrites(rows, 'unknown', 1)).toEqual([]);
  });

  it('names the kind of the name of each list', () => {
    expect(CONFIG_KIND).toEqual({ resolutions: RESOLUTION_KIND, 'issue-types': TYPE_KIND });
  });
});
