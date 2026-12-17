// Automatic resolution of merge conflicts of a linked pull request (ADR-1088 sections 7, 8, 10 and 13,
// contracts/changes/PR-AUTO-FIX.md): the `auto_fix` of a pull request exactly of the form of `pr_link_auto_fix` (the
// fixtures are checked against the contract), read from the hub by repository and number after the links are opened -
// one request per load, in the order asked, null for a pull request the hub does not hold, every load anew - the step's
// link, the setting sent by owner, name and number with the store following the hub's answer, and nothing read while
// the hub has the feature off. The link rows and the `pr_watch` frame carry nothing of it.
import { readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { applyFrame } from '../../../src/core/net/frames';
import {
  AUTO_FIX_BATCH,
  AUTO_FIX_ORDER_STATES,
  AUTO_FIX_REASONS,
  AUTO_FIX_STATES,
  autoFixOn,
  autoFixShown,
  parseAutoFix,
  readAutoFix,
  setAutoFix,
  stepUrl,
} from '../../../src/core/pulls/autoFix';
import { linkPull, loadLinks } from '../../../src/core/pulls/links';
import {
  autoFixKey,
  autoFixOf,
  linkList,
  listKey,
  listPage,
  type PullLink,
  setAutoFixes,
} from '../../../src/core/pulls/state';
import { createStore } from '../../../src/core/store';
import type { PlatformConfig } from '../../../src/core/config/check';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealedRow } from './rows';
import { taskWorld, type TaskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const WGID = '0190f000-0000-7000-8000-0000000000c1';
const ORDER = '0190f000-0000-7000-8000-0000000000f1';
const PULL = '0190f000-0000-7000-8000-0000000000e1';
const INSTALL = 'https://github.com/apps/dfx-agent/installations/new/permissions?target_id=4711';
const FIX = {
  setting: 'on',
  effective: true,
  state: 'handed',
  reason: null,
  last_ordered_at: '2026-12-14T10:02:00.000Z',
  order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
  step: null,
};
const BLOCKED = {
  ...FIX,
  state: 'blocked',
  reason: 'fork_unwritable',
  order: null,
  step: { reason: 'fork_unwritable', url: INSTALL },
};

const contract = (path: string): object =>
  JSON.parse(readFileSync(new URL(`../../../../contracts/${path}`, import.meta.url), 'utf8')) as object;

function ajv() {
  const checker = new Ajv2020({ strict: false });
  checker.addSchema(contract('common.json'));
  checker.addSchema(contract('api/objects.json'));
  return checker;
}

/** `pr_link_auto_fix` of contracts/api/objects.json, the form every item of the read and the setting's answer carry. */
function contractCheck() {
  return ajv().getSchema('https://agent.dfx.swiss/contracts/api/objects.json#/$defs/pr_link_auto_fix')!;
}

/** The response of the read by repository and number (`org-pulls-auto-fix.response.json`). */
function readCheck() {
  return ajv().compile(contract('api/org-pulls-auto-fix.response.json'));
}

const READ = (t: TaskWorld) => `GET /v1/orgs/${t.org}/pulls/auto-fix`;

/** The `pull` parameters of a recorded read, decoded. */
const asked = (target: string): string[] => new URLSearchParams(target.split('?')[1]).getAll('pull');

/** A hub double of the read: answers each asked pull request in order from `held` (by its lower-case address), null
 *  for one it does not hold, as the contract says. */
function hub(t: TaskWorld, held: Readonly<Record<string, unknown>>) {
  t.client.on(READ(t), (_body, target) => ({
    items: asked(target).map((pull) => ({ pull: pull.toLowerCase(), auto_fix: held[pull.toLowerCase()] ?? null })),
  }));
}

function featureOn(t: { readonly store: ReturnType<typeof createStore> }, on: unknown = true) {
  setConfig(t.store, { features: { auto_fix_conflicts: on } } as unknown as PlatformConfig);
}

describe('the auto_fix of a pull request', () => {
  it('has fixtures of the contract’s form, and the parser takes exactly them', () => {
    const valid = contractCheck();
    const fixtures = [
      FIX,
      BLOCKED,
      { ...FIX, setting: 'off', effective: false, state: 'idle', last_ordered_at: null, order: null },
      { ...BLOCKED, reason: 'no_task', step: { reason: 'no_task', url: null } },
      ...AUTO_FIX_ORDER_STATES.map((state) => ({ ...FIX, order: { ...FIX.order, state } })),
      ...AUTO_FIX_REASONS.map((reason) => ({ ...BLOCKED, reason, step: { reason, url: null } })),
      ...AUTO_FIX_STATES.map((state) => ({ ...FIX, state })),
    ];
    for (const fixture of fixtures) {
      expect(valid(fixture), `${JSON.stringify(fixture)} ${JSON.stringify(valid.errors)}`).toBe(true);
      expect(parseAutoFix(fixture), JSON.stringify(fixture)).toBeTruthy();
    }
    // the contract refuses what the parser refuses
    const { step: _step, ...withoutStep } = FIX;
    for (const wrong of [withoutStep, { ...FIX, order: { ...FIX.order, state: 'refused' } }]) {
      expect(valid(wrong), JSON.stringify(wrong)).toBe(false);
      expect(parseAutoFix(wrong), JSON.stringify(wrong)).toBeUndefined();
    }
  });

  it('reads the hub’s answer and nothing else', () => {
    expect(parseAutoFix(FIX)).toEqual({
      setting: 'on',
      effective: true,
      state: 'handed',
      reason: null,
      lastOrderedAt: '2026-12-14T10:02:00.000Z',
      order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
      step: null,
    });
    expect(parseAutoFix(BLOCKED)).toMatchObject({
      state: 'blocked',
      reason: 'fork_unwritable',
      step: { reason: 'fork_unwritable', url: INSTALL },
    });
    expect(
      parseAutoFix({ ...FIX, setting: 'off', effective: false, state: 'idle', last_ordered_at: null, order: null }),
    ).toMatchObject({ setting: 'off', lastOrderedAt: null, order: null });
    expect(AUTO_FIX_ORDER_STATES).not.toContain('refused');
    expect(AUTO_FIX_REASONS).toEqual(expect.arrayContaining(['merge_unsupported', 'undelivered']));
    // absent or null: the hub holds none
    expect(parseAutoFix(undefined)).toBeNull();
    expect(parseAutoFix(null)).toBeNull();
    const { order: _dropped, ...withoutOrder } = FIX;
    const { step: _step, ...withoutStep } = FIX;
    for (const wrong of [
      'x',
      [],
      withoutOrder,
      withoutStep,
      { ...FIX, extra: 1 },
      { ...FIX, setting: 'inherit' },
      { ...FIX, effective: 'yes' },
      { ...FIX, state: 'merging' },
      { ...FIX, reason: 'because' },
      { ...FIX, last_ordered_at: 5 },
      { ...FIX, last_ordered_at: 'yesterday' },
      { ...FIX, order: 'x' },
      { ...FIX, order: { ...FIX.order, extra: 1 } },
      { ...FIX, order: { id: ORDER, state: 'handed' } },
      { ...FIX, order: { ...FIX.order, id: 'not-a-uuid' } },
      { ...FIX, order: { ...FIX.order, id: 5 } },
      { ...FIX, order: { ...FIX.order, state: 'done' } },
      { ...FIX, order: { ...FIX.order, state: 'refused' } },
      { ...FIX, order: { ...FIX.order, at: 'now' } },
      { ...FIX, step: 'x' },
      { ...FIX, step: { reason: 'fork_unwritable' } },
      { ...FIX, step: { reason: 'fork_unwritable', url: INSTALL, extra: 1 } },
      { ...FIX, step: { reason: 'because', url: null } },
      { ...FIX, step: { reason: 'fork_unwritable', url: 5 } },
      // the first version's sealed step
      { ...FIX, step: { task_id: TASK, sealed: 'abc' } },
    ]) {
      expect(parseAutoFix(wrong), JSON.stringify(wrong)).toBeUndefined();
    }
  });

  it('gives the step’s link only as an https link', () => {
    const blocked = parseAutoFix(BLOCKED)!;
    expect(stepUrl(blocked)).toBe(INSTALL);
    expect(stepUrl(parseAutoFix(FIX)!)).toBeNull();
    for (const url of [
      null,
      'http://github.com/apps/dfx-agent/installations/new',
      'javascript:alert(1)',
      '//github.com/apps/dfx-agent',
      'not a url',
    ]) {
      expect(stepUrl({ ...blocked, step: { reason: 'fork_unwritable', url } }), String(url)).toBeNull();
    }
  });

  it('is shown only while the hub publishes the feature on and answered one', () => {
    const store = createStore();
    const fix = parseAutoFix(FIX)!;
    expect(autoFixOn(store.getState())).toBe(false);
    featureOn({ store });
    expect(autoFixOn(store.getState())).toBe(true);
    expect(autoFixShown(true, fix)).toBe(fix);
    expect(autoFixShown(false, fix)).toBeNull();
    // not read, or the hub holds none
    expect(autoFixShown(true, undefined)).toBeNull();
    expect(autoFixShown(true, null)).toBeNull();
    featureOn({ store }, 'true');
    expect(autoFixOn(store.getState())).toBe(false);
  });
});

describe('reading the auto-fix by repository and number', () => {
  it('reads the opened links’ pull requests in one request per load, in order, with null for one the hub does not hold', async () => {
    const t = await taskWorld();
    featureOn(t);
    const app = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    const lib = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    // a row of an older hub still carrying the removed fields: they are not read
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [{ ...app, auto_fix: BLOCKED, pull_id: PULL }, lib, { ...app, tag: app.tag }],
      next_cursor: null,
    }));
    hub(t, { 'org/app#7': FIX });
    await loadLinks(t.context, t.org, t.wg, TASK, false, { autoFix: true });
    const calls = t.client.of(READ(t));
    expect(calls).toHaveLength(1);
    // the addresses as the browser holds them, `#` sent percent-encoded, each pull request once, in the list's order
    expect(asked(calls[0]!.target)).toEqual(['Org/App#7', 'Org/Lib#8']);
    expect(calls[0]!.target).toContain('Org%2FApp%237');
    const request = ajv().compile(contract('api/org-pulls-auto-fix.request.json'));
    expect(request({ pull: asked(calls[0]!.target) }), JSON.stringify(request.errors)).toBe(true);
    const state = t.store.getState().pulls;
    expect(autoFixOf(state, t.org, { repo: 'Org/App', number: 7 })).toEqual(parseAutoFix(FIX));
    // the key is the lower-case address the hub answers
    expect(autoFixOf(state, t.org, { repo: 'org/app', number: 7 })).toEqual(parseAutoFix(FIX));
    expect(autoFixOf(state, t.org, { repo: 'Org/Lib', number: 8 })).toBeNull();
    expect(autoFixOf(state, 'other-org', { repo: 'Org/App', number: 7 })).toBeUndefined();
    expect(autoFixKey(t.org, { repo: 'Org/App', number: 7 })).toBe(`${t.org} org/app#7`);
    // the link carries nothing of auto-fix
    for (const id of linkList(state, listKey(t.wg, TASK)).ids) {
      expect(state.links[id]).not.toHaveProperty('autoFix');
      expect(state.links[id]).not.toHaveProperty('pullId');
    }
    // every load reads anew and the hub's answer replaces what was held (no cache of the client)
    hub(t, { 'org/app#7': BLOCKED, 'org/lib#8': FIX });
    await loadLinks(t.context, t.org, t.wg, TASK, false, { autoFix: true });
    expect(t.client.of(READ(t))).toHaveLength(2);
    const again = t.store.getState().pulls;
    expect(autoFixOf(again, t.org, { repo: 'Org/App', number: 7 })).toMatchObject({ state: 'blocked' });
    expect(autoFixOf(again, t.org, { repo: 'Org/Lib', number: 8 })).toMatchObject({ state: 'handed' });
    hub(t, {});
    await loadLinks(t.context, t.org, t.wg, TASK, false, { autoFix: true });
    expect(autoFixOf(t.store.getState().pulls, t.org, { repo: 'Org/App', number: 7 })).toBeNull();
  });

  it('takes the contract’s fixture of the answer', async () => {
    const t = await taskWorld();
    featureOn(t);
    const fixture = contract('fixtures/api/org-pulls-auto-fix.response/valid/known-and-unknown.json');
    const valid = readCheck();
    expect(valid(fixture), JSON.stringify(valid.errors)).toBe(true);
    // the answer to a read with a pull request it does not name in lower case or of another form is refused
    expect(valid({ items: [{ pull: 'dfxswiss/agent', auto_fix: null }] })).toBe(false);
    expect(valid({ items: [{ pull: 'dfxswiss/agent#1' }] })).toBe(false);
    t.client.on(READ(t), () => fixture);
    const agent = { repo: 'DFXswiss/agent', number: 1088 };
    const api = { repo: 'DFXswiss/api', number: 7 };
    await readAutoFix(t.context, t.org, [agent, api]);
    const state = t.store.getState().pulls;
    expect(autoFixOf(state, t.org, agent)).toMatchObject({
      setting: 'on',
      state: 'handed',
      order: { state: 'handed' },
    });
    expect(autoFixOf(state, t.org, api)).toBeNull();
  });

  it('reads nothing while the hub has the feature off, for a list that shows no rows, or without opened pull requests', async () => {
    const t = await taskWorld();
    const app = await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [app], next_cursor: null }));
    hub(t, { 'org/app#7': FIX });
    await loadLinks(t.context, t.org, t.wg, TASK, false, { autoFix: true });
    featureOn(t);
    // the situation view's list (no option) shows no auto-fix and reads none
    await loadLinks(t.context, t.org, t.wg, TASK);
    // a link whose body does not open names no pull request
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [{ ...app, sealed: null }],
      next_cursor: null,
    }));
    await loadLinks(t.context, t.org, t.wg, TASK, false, { autoFix: true });
    expect(t.client.of(READ(t))).toHaveLength(0);
    expect(t.store.getState().pulls.autoFix).toEqual({});
    // a failed list read reads no auto-fix either
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      throw new HubError('unavailable', 503);
    });
    await loadLinks(t.context, t.org, t.wg, TASK, false, { autoFix: true });
    expect(t.client.of(READ(t))).toHaveLength(0);
  });

  it('asks for at most 50 pull requests per request, each once', async () => {
    const t = await taskWorld();
    featureOn(t);
    hub(t, {});
    const refs = Array.from({ length: AUTO_FIX_BATCH + 1 }, (_, index) => ({ repo: 'Org/App', number: index + 1 }));
    await readAutoFix(t.context, t.org, [...refs, { repo: 'org/APP', number: 1 }]);
    const calls = t.client.of(READ(t));
    expect(AUTO_FIX_BATCH).toBe(50);
    expect(calls.map((call) => asked(call.target).length)).toEqual([50, 1]);
    expect(asked(calls[1]!.target)).toEqual(['Org/App#51']);
    expect(Object.keys(t.store.getState().pulls.autoFix)).toHaveLength(51);
    // nothing to read: no request
    await readAutoFix(t.context, t.org, []);
    expect(t.client.of(READ(t))).toHaveLength(2);
  });

  it('removes what it held when a read fails or the answer is of another form', async () => {
    const t = await taskWorld();
    featureOn(t);
    const app = { repo: 'Org/App', number: 7 };
    const lib = { repo: 'Org/Lib', number: 8 };
    const held = () => [
      autoFixOf(t.store.getState().pulls, t.org, app),
      autoFixOf(t.store.getState().pulls, t.org, lib),
    ];
    const wrongs: unknown[] = [
      null,
      { items: 'x' },
      { items: [{ pull: 'org/app#7', auto_fix: FIX }] },
      {
        items: [
          { pull: 'org/lib#8', auto_fix: FIX },
          { pull: 'org/app#7', auto_fix: FIX },
        ],
      },
      { items: [{ pull: 'org/app#7', auto_fix: FIX }, { pull: 'org/lib#8' }] },
      {
        items: [
          { pull: 'org/app#7', auto_fix: FIX },
          { pull: 'org/lib#8', auto_fix: { ...FIX, state: 'x' } },
        ],
      },
      { items: [{ pull: 'org/app#7', auto_fix: FIX }, 'x'] },
    ];
    for (const wrong of [...wrongs, new HubError('forbidden', 403)]) {
      hub(t, { 'org/app#7': FIX, 'org/lib#8': BLOCKED });
      await readAutoFix(t.context, t.org, [app, lib]);
      expect(held().map((value) => value?.state)).toEqual(['handed', 'blocked']);
      t.client.on(READ(t), () => {
        if (wrong instanceof HubError) throw wrong;
        return wrong;
      });
      await readAutoFix(t.context, t.org, [app, lib]);
      expect(held(), JSON.stringify(wrong)).toEqual([undefined, undefined]);
    }
  });

  it('writes nothing after a sign-out during the read', async () => {
    const t = await taskWorld();
    featureOn(t);
    t.client.on(READ(t), () => {
      t.store.reset();
      featureOn(t);
      return { items: [{ pull: 'org/app#7', auto_fix: FIX }] };
    });
    await readAutoFix(t.context, t.org, [{ repo: 'Org/App', number: 7 }]);
    expect(t.store.getState().pulls.autoFix).toEqual({});
  });

  it('reads the auto-fix of a pull request a person linked', async () => {
    const t = await taskWorld();
    featureOn(t);
    const ref = { repo: 'Org/App', number: 7 };
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, (body) => ({
      created: true,
      link: {
        ...(body as object),
        session_id: null,
        linked_by: t.me.id,
        created_at: '2026-12-14T10:00:00.000Z',
        outcome: null,
        outcome_at: null,
      },
    }));
    hub(t, { 'org/app#7': BLOCKED });
    await linkPull(t.context, t.org, t.wg, TASK, ref);
    expect(asked(t.client.of(READ(t))[0]!.target)).toEqual(['Org/App#7']);
    expect(autoFixOf(t.store.getState().pulls, t.org, ref)).toMatchObject({ state: 'blocked' });
  });

  it('reads no auto-fix of a new link when a sign-out comes while its figures are read', async () => {
    const t = await taskWorld();
    featureOn(t);
    const ref = { repo: 'Org/App', number: 7 };
    const counts = { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 };
    listPage(t.store, listKey(t.wg, null), [], null, true, { counts, stalePeople: null });
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, (body) => ({
      created: true,
      link: {
        ...(body as object),
        session_id: null,
        linked_by: t.me.id,
        created_at: '2026-12-14T10:00:00.000Z',
        outcome: null,
        outcome_at: null,
      },
    }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      // a sign-out while the figures are read; the next person's store has the feature on as well
      t.store.reset();
      featureOn(t);
      return { items: [], next_cursor: null, counts: { ...counts, open: 1 } };
    });
    hub(t, { 'org/app#7': BLOCKED });
    expect(await linkPull(t.context, t.org, t.wg, TASK, ref)).toMatchObject({ status: 'created' });
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(1);
    expect(t.client.of(READ(t))).toHaveLength(0);
    expect(t.store.getState().pulls.autoFix).toEqual({});
  });
});

describe('the pr_watch frame', () => {
  const link: PullLink = {
    wg: WGID,
    epoch: 1,
    tag: 'a',
    taskId: TASK,
    sessionId: null,
    linkedBy: TASK,
    createdAt: '2026-12-14T09:00:00.000Z',
    pull: { repo: 'Org/Repo', number: 4 },
    code: null,
    outcome: null,
    outcomeAt: null,
  };
  const watch = { state: 'conflict', checked_at: '2026-12-14T10:00:00.000Z', current: true };

  it('carries nothing of auto-fix: a field of an older hub is left alone and the frame still applies', () => {
    const store = createStore();
    listPage(store, listKey(WGID, null), [link], null, true);
    applyFrame(store, 'pr_watch', { wg_id: WGID, epoch: 1, tag: 'a', watch, auto_fix: FIX }, 0);
    const held = store.getState().pulls;
    expect(held.links[`${WGID} 1 a`]!.watch).toMatchObject({ state: 'conflict' });
    expect(held.links[`${WGID} 1 a`]).not.toHaveProperty('autoFix');
    expect(held.autoFix).toEqual({});
  });
});

describe('setting a pull request’s auto-fix', () => {
  it('sends the setting by owner, name and number and stores the hub’s answer', async () => {
    const t = await taskWorld();
    featureOn(t);
    const ref = { repo: 'Org/App', number: 7 };
    const other = { repo: 'Org/Lib', number: 8 };
    hub(t, { 'org/app#7': FIX, 'org/lib#8': FIX });
    await readAutoFix(t.context, t.org, [ref, other]);
    const route = `PUT /v1/orgs/${t.org}/pulls/Org/App/7/auto-fix`;
    t.client.on(route, (body) => ({ ...FIX, setting: (body as { setting: string }).setting, effective: false }));
    const answer = await setAutoFix(t.context, t.org, ref, 'off');
    expect(t.client.of(route)[0]!.body).toEqual({ setting: 'off' });
    expect(answer).toMatchObject({ setting: 'off', effective: false });
    expect(autoFixOf(t.store.getState().pulls, t.org, ref)).toEqual(answer);
    // another pull request keeps its own
    expect(autoFixOf(t.store.getState().pulls, t.org, other)).toMatchObject({ setting: 'on' });
    for (const wrong of [{ ...FIX, state: 'x' }, withoutStepOf(FIX), null]) {
      t.client.on(route, () => wrong);
      await expect(setAutoFix(t.context, t.org, ref, 'on')).rejects.toBeInstanceOf(HubError);
    }
    // a refusal of the hub (an unknown pull request) is passed on
    t.client.on(route, () => {
      throw new HubError('not_found', 404);
    });
    await expect(setAutoFix(t.context, t.org, ref, 'on')).rejects.toMatchObject({ code: 'not_found' });
    expect(autoFixOf(t.store.getState().pulls, t.org, ref)).toEqual(answer);
  });

  it('returns the hub’s answer but stores nothing when it comes after a sign-out', async () => {
    const t = await taskWorld();
    featureOn(t);
    const ref = { repo: 'Org/App', number: 7 };
    t.client.on(`PUT /v1/orgs/${t.org}/pulls/Org/App/7/auto-fix`, () => {
      // a sign-out while the setting is sent
      t.store.reset();
      return FIX;
    });
    expect(await setAutoFix(t.context, t.org, ref, 'on')).toMatchObject({ setting: 'on', state: 'handed' });
    expect(t.store.getState().pulls.autoFix).toEqual({});
  });

  it('changes nothing for no entries', () => {
    const store = createStore();
    const before = store.getState().pulls;
    setAutoFixes(store, 'org', []);
    expect(store.getState().pulls).toBe(before);
  });
});

function withoutStepOf(value: typeof FIX): Omit<typeof FIX, 'step'> {
  const { step: _step, ...rest } = value;
  return rest;
}
