// The repository overview in the browser (ADR-1035 sections 7 and 8): the hub's answer read as it is - figures, branch
// states, pull requests opened with the workgroup key of their epoch, a locked row, bodies that do not open - the
// watched list sealed and opened, the filters of a repository's page, and the live counter of the slice; against the
// core task world with real keys.
import { describe, expect, it } from 'vitest';
import { repoKeys, sealWatch } from '../../../src/core/crypto/repos';
import { Secret } from '../../../src/core/crypto/secret';
import { epochKey, WG } from '../../../src/core/log/state';
import {
  addWatch,
  filterPulls,
  loadOverview,
  loadWatches,
  OverviewError,
  removeWatch,
  type RepoPull,
} from '../../../src/core/repos/overview';
import { countChange, frames } from '../../../src/core/store/slices/repos';
import { sealPull } from './seal';
import { taskWorld, type TaskWorld } from '../tasks/world';

const WATCH = '0190f000-0000-7000-8000-00000000a001';
const LOCKED = '0190f000-0000-7000-8000-00000000a002';
const TASK = '0190f000-0000-7000-8000-000000000001';
const AT = '2026-12-12T12:00:00.000Z';
const COUNTS = { open: 2, draft: 1, conflict: 0, red: 0, ready: 1, superseded: 0, open_issues: 3 };
const ZERO = { open: 0, draft: 0, conflict: 0, red: 0, ready: 0, superseded: 0, open_issues: 0 };

const keyOf = (t: TaskWorld, epoch = 1): Secret => t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, epoch))!;

async function watchRow(t: TaskWorld, id = WATCH, epoch = 1, repo = 'Example-Org/Backend') {
  const keys = await repoKeys(keyOf(t));
  return {
    id,
    wg_id: t.wg,
    epoch,
    sealed: await sealWatch(keys.watch, { org: t.org, wg: t.wg, epoch: 1, watchId: id }, repo),
    added_by: t.me.id,
    added_at: AT,
    read_at: AT,
    read_error: null,
  };
}

async function pullItem(t: TaskWorld, number: number, extra: Record<string, unknown> = {}) {
  const keys = await repoKeys(keyOf(t));
  const body = {
    author: number === 2 ? 'other' : 'someone',
    base: 'develop',
    head: `feature/${number}`,
    number,
    repo: 'Example-Org/Backend',
    title: `Change ${number}`,
    updated_at: AT,
  };
  const { tag, sealed } = await sealPull(keys, WATCH, 1, body);
  return {
    tag,
    state: 'open',
    class: 'ready',
    draft: false,
    release: false,
    counted: true,
    ci: 'success',
    mergeable: 'clean',
    review: 'approved',
    epoch: 1,
    sealed,
    changed_at: AT,
    task: null,
    ...extra,
  };
}

const route = (t: TaskWorld) => `GET /v1/orgs/${t.org}/repo-overview`;

describe('loadOverview', () => {
  it('reads the figures and opens names and pull requests', async () => {
    const t = await taskWorld();
    const living = { id: TASK, number: 4, state: 'working', living: true, last_activity_at: AT, via: 'last_worker' };
    const repo = {
      ...(await watchRow(t)),
      private: false,
      blocked: true,
      branches: { develop: 'failure', staging: 'success', main: null },
      counts: COUNTS,
      pulls: [
        await pullItem(t, 1, { task: living }),
        await pullItem(t, 2, {
          class: 'draft',
          draft: true,
          task: { id: TASK, number: null, state: 'closed', living: false },
        }),
        { ...(await pullItem(t, 3)), sealed: 'A'.repeat(380) },
      ],
    };
    const locked = {
      ...(await watchRow(t, LOCKED)),
      epoch: 9,
      private: null,
      blocked: false,
      branches: { develop: null, staging: null, main: null },
      counts: ZERO,
      pulls: [await pullItem(t, 7)],
      read_at: null,
      read_error: 'github_not_connected',
    };
    const targets: string[] = [];
    t.client.on(route(t), (_body, target) => {
      targets.push(target);
      return { repos: [repo, locked], totals: COUNTS, blocked: 1 };
    });
    const found = await loadOverview(t.context, t.org, { watch: WATCH, release: true });
    expect(targets).toEqual([`/v1/orgs/${t.org}/repo-overview?watch=${WATCH}&pulls=1&release=1`]);
    expect(found.totals).toEqual(COUNTS);
    expect(found.blocked).toBe(1);
    const [first, second] = found.repos;
    expect(first).toMatchObject({ repo: 'Example-Org/Backend', blocked: true, private: false, readAt: AT });
    expect(first!.pulls!.map((item: RepoPull) => [item.number, item.cls, item.task?.living])).toEqual([
      [1, 'ready', true],
      [2, 'draft', false],
    ]);
    expect(first!.pulls![0]).toMatchObject({
      title: 'Change 1',
      author: 'someone',
      head: 'feature/1',
      base: 'develop',
      url: 'https://github.com/Example-Org/Backend/pull/1',
      task: { id: TASK, number: 4, state: 'working', living: true, lastActivityAt: AT, via: 'last_worker' },
    });
    expect(first!.pulls![1]!.task!.number).toBeNull();
    // a hub that sends no last activity and no `via`: both null
    expect(first!.pulls![1]!.task).toMatchObject({ lastActivityAt: null, via: null });
    expect(second).toMatchObject({ repo: null, pulls: [], readAt: null, readError: 'github_not_connected' });
    // without a repository: the counts only
    await loadOverview(t.context, t.org);
    expect(targets[1]).toBe(`/v1/orgs/${t.org}/repo-overview`);
    await loadOverview(t.context, t.org, { watch: WATCH });
    expect(targets[2]).toBe(`/v1/orgs/${t.org}/repo-overview?watch=${WATCH}&pulls=1`);
  });

  it('refuses answers outside the form', async () => {
    const t = await taskWorld();
    const good = {
      ...(await watchRow(t)),
      private: false,
      blocked: false,
      branches: { develop: null, staging: null, main: null },
      counts: ZERO,
    };
    const cases: unknown[] = [
      null,
      { repos: null, totals: ZERO, blocked: 0 },
      { repos: [], totals: ZERO, blocked: -1 },
      { repos: [], totals: { ...ZERO, open: -1 }, blocked: 0 },
      { repos: [{ ...good, id: 'x' }], totals: ZERO, blocked: 0 },
      { repos: [{ ...good, branches: null }], totals: ZERO, blocked: 0 },
      { repos: [{ ...good, branches: { develop: 'purple', staging: null, main: null } }], totals: ZERO, blocked: 0 },
      { repos: [{ ...good, pulls: ['x'] }], totals: ZERO, blocked: 0 },
      { repos: [{ ...good, pulls: [{ ...(await pullItem(t, 1)), task: { id: 'x' } }] }], totals: ZERO, blocked: 0 },
      ...(await Promise.all(
        [{ last_activity_at: 5 }, { last_activity_at: 'yesterday' }, { via: 'creator' }].map(async (extra) => ({
          repos: [
            {
              ...good,
              pulls: [
                { ...(await pullItem(t, 1)), task: { id: TASK, number: 1, state: 'idle', living: true, ...extra } },
              ],
            },
          ],
          totals: ZERO,
          blocked: 0,
        })),
      )),
    ];
    for (const answer of cases) {
      t.client.on(route(t), () => answer);
      await expect(loadOverview(t.context, t.org)).rejects.toBeInstanceOf(OverviewError);
    }
    // a name that does not open is not named
    t.client.on(route(t), () => ({ repos: [{ ...good, sealed: 'A'.repeat(251) }], totals: ZERO, blocked: 0 }));
    expect((await loadOverview(t.context, t.org)).repos[0]!.repo).toBeNull();
  });
});

describe('the watched list', () => {
  it('lists, adds once and removes', async () => {
    const t = await taskWorld();
    const listed = [await watchRow(t), { ...(await watchRow(t, LOCKED)), epoch: 9, read_at: null }];
    t.client.on(`GET /v1/orgs/${t.org}/repo-watches`, () => ({ watches: listed, max: 50 }));
    const rows = await loadWatches(t.context, t.org);
    expect(rows.map((row) => [row.repo, row.readAt])).toEqual([
      ['Example-Org/Backend', AT],
      [null, null],
    ]);
    const sent: unknown[] = [];
    t.client.on(`POST /v1/orgs/${t.org}/repo-watches`, (body) => {
      sent.push(body);
      return { id: (body as { id: string }).id };
    });
    expect(await addWatch(t.context, t.org, t.wg, 'example-org/backend', rows)).toBe('listed');
    expect(await addWatch(t.context, t.org, t.wg, ' Example-Org/App ', rows)).toBe('added');
    const body = sent[0] as { id: string; wg_id: string; epoch: number; sealed: string };
    expect(body.wg_id).toBe(t.wg);
    const keys = await repoKeys(keyOf(t));
    const { openWatch } = await import('../../../src/core/crypto/repos');
    expect(
      await openWatch(keys.watch, { org: t.org, wg: t.wg, epoch: body.epoch, watchId: body.id }, body.sealed),
    ).toBe('Example-Org/App');
    await expect(addWatch(t.context, t.org, t.wg, 'no slash', rows)).rejects.toThrow('header_invalid');
    await expect(addWatch(t.context, t.org, '0190f000-0000-7000-8000-00000000ffff', 'a/b', rows)).rejects.toMatchObject(
      {
        code: 'epoch_stale',
      },
    );
    await expect(addWatch(t.context, '0190f000-0000-7000-8000-00000000eeee', t.wg, 'a/b', rows)).rejects.toMatchObject({
      code: 'not_loaded',
    });
    t.client.on(`POST /v1/orgs/${t.org}/repo-watches/${WATCH}/remove`, () => ({ id: WATCH, removed: true }));
    await removeWatch(t.context, t.org, WATCH);
    expect(t.client.of(`POST /v1/orgs/${t.org}/repo-watches/${WATCH}/remove`)).toHaveLength(1);
    for (const answer of [null, { watches: ['x'] }]) {
      t.client.on(`GET /v1/orgs/${t.org}/repo-watches`, () => answer);
      await expect(loadWatches(t.context, t.org)).rejects.toBeInstanceOf(OverviewError);
    }
  });
});

describe('filterPulls and the live counter', () => {
  const pull = (cls: string, author: string, living: boolean | null) =>
    ({ cls, author, task: living === null ? null : { id: TASK, number: 1, state: 'working', living } }) as RepoPull;

  it('filters what the hub sent', () => {
    const items = [pull('ready', 'Ann', true), pull('draft', 'bob', null), pull('red', 'ann', false)];
    expect(filterPulls(items, {})).toHaveLength(3);
    expect(filterPulls(items, { cls: 'draft' })).toEqual([items[1]]);
    expect(filterPulls(items, { cls: '', author: 'ANN' })).toEqual([items[0], items[2]]);
    expect(filterPulls(items, { author: '', withoutTask: true })).toEqual([items[1], items[2]]);
  });

  it('counts the frames of each organization', async () => {
    const t = await taskWorld();
    frames.repo_overview(t.store, { org_id: t.org, wg_id: t.wg });
    frames.repo_overview(t.store, { wg_id: t.wg });
    countChange(t.store, t.org);
    expect(t.store.getState().repos.changes).toEqual({ [t.org]: 2 });
  });
});
