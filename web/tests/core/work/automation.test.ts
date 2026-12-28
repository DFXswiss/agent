// U-WEB-automation (ADR-906 section 8; WM-15a): the reads and writes of the automation rules - the answers of the
// rules, the runs and the catalog checked against their contracts, a new rule that never replaces one stored under its
// ID, no write of a stored rule whole (the switch follows with the version of #2277),
// the sealed name and description as the reader sees them, and the condition of a rule as text of the query language.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  archiveRule,
  checkedDescription,
  createRule,
  checkedRuleName,
  parseRule,
  parseRules,
  parseRuns,
  parseTemplates,
  readRule,
  readRuleNames,
  readRulesPage,
  readRuns,
  readTemplates,
  recheckRule,
  RULE_FIGURE_MAX,
  RULE_KIND,
  RUNS_TOTAL_BOUND,
  RUNS_TOTAL_MAX,
  ruleProfile,
  ruleProfiles,
  shownOrder,
  writeRuleProfile,
} from '../../../src/core/work/automation';
import { conditionText } from '../../../src/core/work/rule-text';
import { taskWorld } from '../tasks/world';
import { putSealed, sealed } from './fixtures';
import catalogFixture from '../../../../contracts/fixtures/api/org-rule-catalog.response/valid/basic.json';
import rulesFixture from '../../../../contracts/fixtures/api/org-rules.response/valid/basic.json';
import runsFixture from '../../../../contracts/fixtures/api/org-rule-runs.response/valid/basic.json';

const A = '0190f000-0000-7000-8000-0000000a0001';
const B = '0190f000-0000-7000-8000-0000000a0002';
const C = '0190f000-0000-7000-8000-0000000a0003';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const TOPIC = '0190f000-0000-7000-8000-00000000c001';
const WG = '0190f000-0000-7000-8000-00000000b001';
const AT = '2026-12-23T08:00:00.000Z';

const rule = (id: string, extra: Record<string, unknown> = {}) => ({
  rule_id: id,
  org_id: USER,
  topic_id: null,
  trigger: { kind: 'children_done' },
  condition: {},
  actions: [{ kind: 'status', status: 'completed' }],
  state: 'enabled',
  version: 1,
  saved_by: USER,
  saved_at: AT,
  created_by: USER,
  created_at: AT,
  archived_by: null,
  archived_at: null,
  ...extra,
});
const run = (id: string, extra: Record<string, unknown> = {}) => ({
  run_id: id,
  rule_id: A,
  rule_version: 1,
  task_id: B,
  trigger: 'children_done',
  outcome: 'done',
  depth: 0,
  at: AT,
  ...extra,
});

describe('the answers of the rules', () => {
  it('reads a rule with every kind of action and condition', () => {
    const actions = [
      { kind: 'status', status: 'inProgress' },
      { kind: 'status', status_id: C },
      { kind: 'assign', to: 'actor' },
      { kind: 'field', field: 'points', value: 3 },
      { kind: 'watch', who: USER },
      { kind: 'notify', to: 'watchers' },
      { kind: 'offer' },
    ];
    const found = parseRule(
      rule(A, {
        topic_id: TOPIC,
        trigger: { kind: 'field_changed', field: 'urgency' },
        condition: { where: { field: 'status', op: '=', value: 'todo' }, actor: 'person' },
        actions,
        state: 'disabled',
        version: 4,
        archived_at: null,
      }),
    );
    expect(found).toEqual({
      id: A,
      topic: TOPIC,
      trigger: { kind: 'field_changed', field: 'urgency' },
      condition: { where: { field: 'status', op: '=', value: 'todo' }, actor: 'person' },
      actions,
      state: 'disabled',
      version: 4,
      savedBy: USER,
      savedAt: AT,
      createdBy: USER,
      createdAt: AT,
      archivedAt: null,
    });
    expect(parseRule(rule(A, { condition: { actor: USER } }))?.condition).toEqual({ actor: USER });
    expect(parseRule(rule(A, { state: 'archived', archived_at: AT }))?.archivedAt).toBe(AT);
    expect(parseRule(rule(A, { actions: [{ kind: 'field', field: 'due_date', value: null }] }))).not.toBeNull();
    expect(
      parseRule(rule(A, { actions: [{ kind: 'field', field: 'start_date', value: '2026-12-24' }] })),
    ).not.toBeNull();
    expect(parseRule(rule(A, { actions: [{ kind: 'assign', to: 'nobody' }] }))).not.toBeNull();
    expect(parseRule(rule(A, { actions: [{ kind: 'notify', to: USER }] }))).not.toBeNull();
  });

  it('refuses a rule out of form', () => {
    for (const extra of [
      { rule_id: 'no' },
      { state: 'gone' },
      { topic_id: 'no' },
      { trigger: { kind: 'never' } },
      { trigger: { kind: 'field_changed' } },
      { trigger: { kind: 'task_created', field: 'urgency' } },
      { trigger: { kind: 'field_changed', field: 'Bad' } },
      { trigger: { kind: 'task_created', more: 1 } },
      { trigger: 'no' },
      { condition: { actor: 'someone' } },
      { condition: { where: 'text' } },
      { condition: { other: 1 } },
      { condition: null },
      { actions: [] },
      { actions: Array.from({ length: 11 }, () => ({ kind: 'offer' })) },
      { actions: 'no' },
      { actions: [{ kind: 'status', status: 'gone' }] },
      { actions: [{ kind: 'status', status_id: 'no' }] },
      { actions: [{ kind: 'status' }] },
      { actions: [{ kind: 'assign', to: 'someone' }] },
      { actions: [{ kind: 'field', field: 'title', value: 'x' }] },
      { actions: [{ kind: 'field', field: 'points', value: 1.5 }] },
      { actions: [{ kind: 'field', field: 'points' }] },
      { actions: [{ kind: 'watch', who: 'nobody' }] },
      { actions: [{ kind: 'notify', to: 'everyone' }] },
      { actions: [{ kind: 'offer', to: USER }] },
      { actions: [{ kind: 'start' }] },
      { actions: ['no'] },
      { version: 0 },
      { version: 1.5 },
      { saved_by: 'no' },
      { saved_at: '' },
      { created_by: 7 },
      { created_at: null },
      { archived_at: 5 },
    ]) {
      expect(parseRule(rule(A, extra))).toBeNull();
    }
    expect(parseRule(null)).toBeNull();
  });

  it('reads the figures and the bound of a page of rules as the hub names them, null where it names none', () => {
    const figures = { enabled: 30, disabled: 5, archived: 1800 };
    expect(parseRules({ rules: [rule(A)], next_before: null, figures, full: true })).toMatchObject({
      figures,
      full: true,
    });
    // a hub of before the figures (a rolling deploy) names none: nothing is counted in their place
    expect(parseRules({ rules: [rule(A)], next_before: null })).toMatchObject({ figures: null, full: null });
    for (const extra of [
      { figures: { enabled: 1, disabled: 0 } },
      { figures: { enabled: -1, disabled: 0, archived: 0 } },
      { figures: { enabled: 1.5, disabled: 0, archived: 0 } },
      { figures: 'many' },
      { full: 'yes' },
      { full: true, full_reason: 5 },
    ]) {
      expect(parseRules({ rules: [], next_before: null, ...extra })).toBeNull();
    }
  });

  it('reads the number of live rules of the scope as the hub names it, and none where it names none', () => {
    const page = { rules: [], next_before: null };
    // `figures.live` (#2323): the total of the landing page's list, counted by the hub, never added up here
    expect(parseRules({ ...page, figures: { enabled: 3, disabled: 4, archived: 9, live: 7 } })?.figures).toEqual({
      enabled: 3,
      disabled: 4,
      archived: 9,
      live: 7,
    });
    // a hub of before it: no total, and none computed from enabled and disabled
    expect(parseRules({ ...page, figures: { enabled: 3, disabled: 4, archived: 9 } })?.figures?.live).toBeNull();
    for (const live of [-1, 1.5, '7', null]) {
      expect(parseRules({ ...page, figures: { enabled: 3, disabled: 4, archived: 9, live } })).toBeNull();
    }
  });

  it('reads each figure only as a count the contract allows, from 0 to 2001', () => {
    // `contracts/api/org-rules.response.json` of #2323 bounds each figure by 2001 (the hub's STORED_MAX + 1), as the
    // agent tool's FIGURE_MAX does; this branch holds that contract only once #2323 is merged, hence the literal
    expect(RULE_FIGURE_MAX).toBe(2001);
    const page = { rules: [], next_before: null };
    const given = { enabled: 3, disabled: 4, archived: 9, live: 7 };
    for (const figure of ['enabled', 'disabled', 'archived', 'live'] as const) {
      for (const kept of [0, 2001]) {
        const figures = { ...given, [figure]: kept };
        expect(parseRules({ ...page, figures })?.figures).toEqual(figures);
      }
      for (const refused of [2002, -1, 1.5, '9', true, null]) {
        expect(parseRules({ ...page, figures: { ...given, [figure]: refused } })).toBeNull();
      }
    }
  });

  it('reads which bound of the organization is reached as the hub names it, and none where it names none', () => {
    const page = { rules: [], next_before: null };
    // `full_reason` (#2323): `stored` before `live`, organization-wide also on a topic's answer
    expect(parseRules({ ...page, full: true, full_reason: 'stored' })).toMatchObject({
      full: true,
      fullReason: 'stored',
    });
    expect(parseRules({ ...page, full: true, full_reason: 'live' })).toMatchObject({ full: true, fullReason: 'live' });
    expect(parseRules({ ...page, full: false, full_reason: null })).toMatchObject({ full: false, fullReason: null });
    // a hub of before the reason, or one that names a reason this page does not know: full, without a reason
    expect(parseRules({ ...page, full: true })).toMatchObject({ full: true, fullReason: null });
    expect(parseRules({ ...page, full: true, full_reason: 'archived' })).toMatchObject({
      full: true,
      fullReason: null,
    });
  });

  it('reads the pages of rules and runs and the contract fixtures', () => {
    expect(parseRules(rulesFixture)?.items).toHaveLength(1);
    expect(parseRuns(runsFixture)).toMatchObject({ next: '0193a000-0000-7000-8000-000000001408' });
    expect(parseRuns({ runs: [run(C)], next_before: null })?.items[0]).toEqual({
      id: C,
      rule: A,
      ruleVersion: 1,
      task: B,
      trigger: 'children_done',
      outcome: 'done',
      depth: 0,
      at: AT,
    });
    for (const body of [
      null,
      { rules: 'no', next_before: null },
      { rules: [], next_before: 'no' },
      { rules: Array.from({ length: 201 }, () => rule(A)), next_before: null },
      { rules: [rule('no')], next_before: null },
    ]) {
      expect(parseRules(body)).toBeNull();
    }
    for (const extra of [
      { run_id: 'no' },
      { trigger: 'never' },
      { outcome: 'gone' },
      { at: '' },
      { rule_version: 'one' },
      { depth: 0.5 },
    ]) {
      expect(parseRuns({ runs: [run(C, extra)], next_before: null })).toBeNull();
    }
    expect(parseRuns({ runs: ['no'], next_before: null })).toBeNull();
  });

  it("reads the hub's bounded total of the runs, null from a hub of before it, and refuses one out of its range", () => {
    // the contract's bound: the hub counts up to `RUNS_TOTAL_MAX` runs and one more, which means "more than"
    expect([RUNS_TOTAL_MAX, RUNS_TOTAL_BOUND]).toEqual([10_000, 10_001]);
    expect(parseRuns({ runs: [run(C)], next_before: null })?.total).toBeNull();
    for (const total of [0, 1, 345, 10_000, 10_001]) {
      expect(parseRuns({ runs: [], next_before: null, total })?.total).toBe(total);
    }
    for (const total of [-1, 10_002, 1.5, '3', null, true]) {
      expect(parseRuns({ runs: [], next_before: null, total })).toBeNull();
    }
  });

  it('reads the ready rules of the catalog and refuses one out of form', () => {
    expect(parseTemplates(catalogFixture)).toEqual([
      {
        template: 'pull_merged_task_done',
        rule: {
          topic_id: null,
          trigger: { kind: 'pull_merged' },
          condition: {},
          actions: [{ kind: 'status', status: 'completed' }],
          enabled: true,
        },
      },
    ]);
    const template = catalogFixture.catalog.templates[0]!;
    const catalog = (templates: unknown) => ({ catalog: { ...catalogFixture.catalog, templates } });
    for (const body of [
      null,
      { catalog: null },
      catalog('no'),
      catalog(Array.from({ length: 21 }, () => template)),
      catalog(['no']),
      catalog([{ ...template, template: 'Bad' }]),
      catalog([{ ...template, rule: null }]),
      catalog([{ ...template, rule: { ...template.rule, enabled: 'yes' } }]),
      catalog([{ ...template, rule: { ...template.rule, topic_id: 'no' } }]),
      catalog([{ ...template, rule: { ...template.rule, actions: [] } }]),
      catalog([{ ...template, rule: { ...template.rule, trigger: { kind: 'never' } } }]),
      catalog([{ ...template, rule: { ...template.rule, condition: { actor: 'x' } } }]),
    ]) {
      expect(parseTemplates(body)).toBeNull();
    }
  });
});

describe('the reads of the rules', () => {
  it('reads a page of rules with its query, and the live ones of a topic', async () => {
    const t = await taskWorld();
    const route = `GET /v1/orgs/${t.org}/rules`;
    t.client.on(route, () => ({ rules: [rule(A)], next_before: B }));
    expect(await readRulesPage(t.context, t.org, { topic: TOPIC, archived: true, before: C })).toMatchObject({
      next: B,
    });
    const target = t.client.of(route)[0]!.target;
    expect(target).toContain('limit=200');
    expect(target).toContain(`topic=${TOPIC}`);
    expect(target).toContain('archived=true');
    expect(target).toContain(`before=${C}`);
    expect((await readRulesPage(t.context, t.org, { topic: undefined })).items.map((found) => found.id)).toEqual([A]);
    expect(t.client.of(route)[1]!.target).not.toContain('archived');
    expect(t.client.of(route)[1]!.target).not.toContain('topic=');
    // a landing page asks for no more rules than it shows
    await readRulesPage(t.context, t.org, { limit: 10 });
    expect(new URL(t.client.of(route)[2]!.target, 'https://hub').searchParams.get('limit')).toBe('10');
    expect(t.client.of(route)[1]!.target).not.toContain('before=');
    t.client.on(route, () => ({ rules: 'no' }));
    await expect(readRulesPage(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('reads one rule and takes only the rule it asked for', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/rules/${A}`, () => ({ rule: rule(A) }));
    expect((await readRule(t.context, t.org, A)).id).toBe(A);
    t.client.on(`GET /v1/orgs/${t.org}/rules/${A}`, () => ({ rule: rule(B) }));
    await expect(readRule(t.context, t.org, A)).rejects.toBeInstanceOf(HubError);
    t.client.on(`GET /v1/orgs/${t.org}/rules/${A}`, () => 'no');
    await expect(readRule(t.context, t.org, A)).rejects.toBeInstanceOf(HubError);
  });

  it('reads the ready rules and refuses an answer out of form', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, () => catalogFixture);
    expect(await readTemplates(t.context, t.org)).toHaveLength(1);
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, () => ({}));
    await expect(readTemplates(t.context, t.org)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('reads the runs of a workgroup from a position, and refuses runs of another rule', async () => {
    const t = await taskWorld();
    const route = `GET /v1/orgs/${t.org}/rules/${A}/runs`;
    t.client.on(route, () => ({ runs: [run(C)], next_before: null }));
    expect((await readRuns(t.context, t.org, A, WG, 10)).items).toHaveLength(1);
    await readRuns(t.context, t.org, A, WG, 50, C);
    expect(t.client.of(route)[0]!.target).toContain(`workgroup=${WG}&limit=10`);
    expect(t.client.of(route)[0]!.target).not.toContain('before=');
    expect(t.client.of(route)[1]!.target).toContain(`limit=50&before=${C}`);
    t.client.on(route, () => ({ runs: [run(C, { rule_id: B })], next_before: null }));
    await expect(readRuns(t.context, t.org, A, WG, 10)).rejects.toBeInstanceOf(HubError);
    t.client.on(route, () => ({ runs: 'no', next_before: null }));
    await expect(readRuns(t.context, t.org, A, WG, 10)).rejects.toBeInstanceOf(HubError);
  });

  it('reads the names of the rules to the start', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    expect(await readRuleNames(t.context, t.org)).toBe(0);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=rule.profile');
  });
});

describe('the writes of the rules', () => {
  it('creates a rule under its new ID and takes only its own answer', async () => {
    const t = await taskWorld();
    const route = `PUT /v1/orgs/${t.org}/rules/${A}`;
    const spec = {
      topic_id: null,
      trigger: { kind: 'children_done' },
      condition: {},
      actions: [{ kind: 'status', status: 'completed' }],
      enabled: false,
    } as const;
    // no rule of that ID yet (`404`): the rule is stored whole
    t.client.on(route, () => ({ rule: rule(A, { state: 'disabled' }) }));
    expect(await createRule(t.context, t.org, A, spec)).toMatchObject({
      outcome: 'stored',
      rule: { state: 'disabled' },
    });
    expect(t.client.of(route)[0]!.body).toEqual(spec);
    t.client.on(route, () => ({ rule: rule(B) }));
    await expect(createRule(t.context, t.org, A, spec)).rejects.toBeInstanceOf(HubError);
    t.client.on(route, () => null);
    await expect(createRule(t.context, t.org, A, spec)).rejects.toBeInstanceOf(HubError);
  });

  it('never replaces a rule stored under the new ID: a save repeated after a lost answer keeps it as it is', async () => {
    const t = await taskWorld();
    const route = `PUT /v1/orgs/${t.org}/rules/${A}`;
    const spec = {
      topic_id: null,
      trigger: { kind: 'children_done' },
      condition: {},
      actions: [{ kind: 'status', status: 'completed' }],
      enabled: true,
    } as const;
    const read = `GET /v1/orgs/${t.org}/rules/${A}`;
    // the first save stored the rule as submitted and its answer was lost: the repeat recovers exactly it
    t.client.on(read, () => ({ rule: rule(A) }));
    expect(await createRule(t.context, t.org, A, spec)).toMatchObject({ outcome: 'stored', rule: { version: 1 } });
    // the same rule with its keys in another order is the same rule
    t.client.on(read, () => ({
      rule: { ...rule(A), actions: [{ status: 'completed', kind: 'status' }], condition: {} },
    }));
    expect((await createRule(t.context, t.org, A, spec)).outcome).toBe('stored');
    // the fields of its condition as well, whose order the hub's answer keeps
    t.client.on(read, () => ({ rule: rule(A, { condition: { where: { state: 'open', labels: ['a'], due: null } } }) }));
    const filtered = { ...spec, condition: { where: { due: null, labels: ['a'], state: 'open' } } };
    expect((await createRule(t.context, t.org, A, filtered)).outcome).toBe('stored');
    // another admin changed it since (switched off, another action, another topic) or archived it: nothing is written
    // and the stored rule is told as changed
    for (const changed of [
      { version: 2, state: 'disabled' },
      { version: 2, actions: [{ kind: 'offer' }] },
      { version: 2, topic_id: A },
      { version: 2, state: 'archived', archived_at: AT },
    ]) {
      t.client.on(read, () => ({ rule: rule(A, changed) }));
      expect(await createRule(t.context, t.org, A, spec)).toMatchObject({ outcome: 'changed', rule: { version: 2 } });
    }
    expect(t.client.of(route)).toHaveLength(0);
    // a read that fails tells nothing: nothing is written
    t.client.on(`GET /v1/orgs/${t.org}/rules/${A}`, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(createRule(t.context, t.org, A, spec)).rejects.toBeInstanceOf(HubError);
    expect(t.client.of(route)).toHaveLength(0);
  });

  it('checks a rule its save stored again before more is written for it, and never stores it', async () => {
    const t = await taskWorld();
    const route = `PUT /v1/orgs/${t.org}/rules/${A}`;
    const read = `GET /v1/orgs/${t.org}/rules/${A}`;
    const spec = {
      topic_id: null,
      trigger: { kind: 'children_done' },
      condition: {},
      actions: [{ kind: 'status', status: 'completed' }],
      enabled: true,
    } as const;
    t.client.on(read, () => ({ rule: rule(A) }));
    expect(await recheckRule(t.context, t.org, A, spec)).toMatchObject({ outcome: 'stored', rule: { version: 1 } });
    for (const changed of [
      { version: 2, actions: [{ kind: 'offer' }] },
      { version: 2, state: 'archived', archived_at: AT },
    ]) {
      t.client.on(read, () => ({ rule: rule(A, changed) }));
      expect(await recheckRule(t.context, t.org, A, spec)).toMatchObject({ outcome: 'changed', rule: { version: 2 } });
    }
    // a rule it stored that the hub no longer finds is no rule to store anew
    t.client.on(read, () => {
      throw new HubError('not_found', 404);
    });
    await expect(recheckRule(t.context, t.org, A, spec)).rejects.toBeInstanceOf(HubError);
    expect(t.client.of(route)).toHaveLength(0);
  });

  it('archives a rule and takes only its archived answer', async () => {
    const t = await taskWorld();
    const route = `POST /v1/orgs/${t.org}/rules/${A}/archive`;
    t.client.on(route, () => ({ rule: rule(A, { state: 'archived', archived_at: AT }) }));
    expect((await archiveRule(t.context, t.org, A)).state).toBe('archived');
    expect(t.client.of(route)[0]!.body).toEqual({});
    t.client.on(route, () => ({ rule: rule(A) }));
    await expect(archiveRule(t.context, t.org, A)).rejects.toBeInstanceOf(HubError);
    t.client.on(route, () => 'no');
    await expect(archiveRule(t.context, t.org, A)).rejects.toBeInstanceOf(HubError);
  });

  it('writes no stored rule whole: the page only creates rules and archives them (the versioned switch follows #2277)', async () => {
    const module = await import('../../../src/core/work/automation');
    for (const name of ['putRule', 'switchRule', 'specOf', 'namesFormerMember']) {
      expect(module).not.toHaveProperty(name);
    }
  });

  it('seals a name with its description, and leaves an empty description out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 900 }] }));
    await writeRuleProfile(t.context, t.org, A, 'Done when merged', 'Moves the task.');
    await writeRuleProfile(t.context, t.org, B, 'No description', '');
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain(`ref=${A}`);
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });
});

describe('the names of the rules', () => {
  it('says a name with its description, a locked one and a rule without one', async () => {
    const t = await taskWorld();
    expect(ruleProfile(undefined, A)).toEqual({ kind: 'none' });
    putSealed(t.store, t.org, [
      sealed(t.org, 1, RULE_KIND, A, { name: 'Old' }),
      sealed(t.org, 2, RULE_KIND, A, { name: 'Done when merged', description: 'Moves the task.' }),
      sealed(t.org, 3, RULE_KIND, B, null, 'locked'),
      sealed(t.org, 4, RULE_KIND, C, { name: 'x'.repeat(101) }),
    ]);
    const scope = t.store.getState().events[t.org]!;
    (scope.entries.get(3)!.event as { header: Record<string, unknown> }).header.ref = B;
    expect(ruleProfile(scope, A)).toEqual({ kind: 'named', name: 'Done when merged', description: 'Moves the task.' });
    expect(ruleProfile(scope, B)).toEqual({ kind: 'locked' });
    expect(ruleProfile(scope, C)).toEqual({ kind: 'none' });
    expect([...ruleProfiles(scope, [A, C]).keys()]).toEqual([A, C]);
  });

  it('takes no body out of its contract as a name', async () => {
    const t = await taskWorld();
    putSealed(t.store, t.org, [
      sealed(t.org, 1, RULE_KIND, A, { name: 'Name', other: 1 }),
      sealed(t.org, 2, RULE_KIND, B, { name: 'Name', description: '' }),
      sealed(t.org, 3, RULE_KIND, C, { name: 'Name' }),
    ]);
    const scope = t.store.getState().events[t.org]!;
    expect(ruleProfile(scope, A)).toEqual({ kind: 'none' });
    expect(ruleProfile(scope, B)).toEqual({ kind: 'none' });
    expect(ruleProfile(scope, C)).toEqual({ kind: 'named', name: 'Name', description: null });
  });

  it('takes a name of 1 to 100 code points on one line and a description of at most 2000', () => {
    expect(checkedRuleName('  Done  ')).toBe('Done');
    // 100 characters outside the basic plane are 200 UTF-16 units: the contract counts code points
    expect(checkedRuleName('😀'.repeat(100))).toBe('😀'.repeat(100));
    for (const text of ['', '  ', 'x'.repeat(101), 'a\nb', 'a\rb']) expect(checkedRuleName(text)).toBeNull();
    expect(checkedDescription('  ')).toBe('');
    expect(checkedDescription('😀'.repeat(2000))).toBe('😀'.repeat(2000));
    expect(checkedDescription('x'.repeat(2001))).toBeNull();
  });

  it('orders the rules enabled first, then switched off, then archived, each as the hub sent them', () => {
    const rules = [
      parseRule(rule(A, { state: 'archived', archived_at: AT }))!,
      parseRule(rule(B, { state: 'disabled' }))!,
      parseRule(rule(C))!,
    ];
    expect(shownOrder(rules).map((found) => found.id)).toEqual([C, B, A]);
  });
});

describe('the condition as text', () => {
  const names: Record<string, string> = { [A]: 'Payments', [B]: 'Ada' };
  const name = (_field: string, value: string) => names[value] ?? null;

  it('writes clauses, groups and negation as the query language does', () => {
    expect(
      conditionText(
        {
          and: [
            { field: 'status', op: '=', value: 'inProgress' },
            { field: 'state', op: 'in', values: ['idle', 'failed'] },
            {
              or: [
                { field: 'topic', op: '=', value: A },
                { field: 'assignee', op: 'empty' },
              ],
            },
            { not: { field: 'points', op: '>=', value: 5 } },
          ],
        },
        name,
        '?',
      ),
    ).toBe(
      'status = inProgress AND state IN (idle, failed) AND (topic = Payments OR assignee IS EMPTY) AND NOT (points >= 5)',
    );
  });

  it('names a known ID, says an unknown one in words, and quotes a text that is no bare word', () => {
    expect(conditionText({ field: 'assignee', op: 'not_in', values: [B, C] }, name, '(unknown)')).toBe(
      'assignee NOT IN (Ada, (unknown))',
    );
    expect(conditionText({ field: 'reporter', op: 'not_empty' }, name, '?')).toBe('reporter IS NOT EMPTY');
    expect(conditionText({ field: 'topic', op: '!=', value: 'two words' }, name, '?')).toBe('topic != "two words"');
  });

  it('writes durations, functions and lists of a function', () => {
    expect(conditionText({ field: 'due', op: '<', value: { duration: '-3d' } }, name, '?')).toBe('due < -3d');
    expect(conditionText({ field: 'sprint', op: 'in', list: { fn: 'openSprints', args: [] } }, name, '?')).toBe(
      'sprint IN openSprints()',
    );
    expect(
      conditionText({ field: 'created', op: '>', value: { fn: 'startOfDay', args: [{ duration: '-1d' }] } }, name, '?'),
    ).toBe('created > startOfDay(-1d)');
  });

  it('says a node out of form in words and never descends without bound', () => {
    expect(conditionText(null, name, '?')).toBe('?');
    expect(conditionText({ field: 'status', op: 'like', value: 'x' }, name, '?')).toBe('?');
    expect(conditionText({ op: '=', value: 'x' }, name, '?')).toBe('?');
    expect(conditionText({ field: 'status', op: 1, value: 'x' }, name, '?')).toBe('?');
    expect(conditionText({ field: 'status', op: '=', value: true }, name, '?')).toBe('status = ?');
    expect(conditionText({ field: 'status', op: 'in' }, name, '?')).toBe('status IN ()');
    let deep: unknown = { field: 'status', op: '=', value: 'todo' };
    for (let index = 0; index < 20; index += 1) deep = { not: deep };
    expect(conditionText(deep, name, '?')).toContain('?');
    let call: unknown = { duration: '1d' };
    for (let index = 0; index < 20; index += 1) call = { fn: 'f', args: [call] };
    expect(conditionText({ field: 'due', op: '<', value: call }, name, '?')).toContain('?');
  });
});
