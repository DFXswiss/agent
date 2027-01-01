// The repository overview in the browser (ADR-1035 section 7 as ADR-1137 sections 7 and 9 replace its read): the
// hub's summary and a repository's pull requests read as they are - figures, branch states, the reader's state, the
// task where the hub joins one - the query of the filters and pages, the caller's ignore list, answers outside the API
// form refused, and the live counter of the slice on the frame `pulls`.
import { describe, expect, it } from 'vitest';
import summaryFixture from '../../../../contracts/fixtures/api/pulls-summary.response/valid/basic.json';
import previewFixture from '../../../../contracts/fixtures/api/pulls-summary.response/valid/preview.json';
import pullsFixture from '../../../../contracts/fixtures/api/pulls.response/valid/basic.json';
import heldFixture from '../../../../contracts/fixtures/api/pulls.response/valid/merge-hold.json';
import aboveFixture from '../../../../contracts/fixtures/api/pulls.response/valid/total-above-the-bound.json';
import {
  ignorePull,
  loadPulls,
  loadSummary,
  OverviewError,
  PULLS_COUNTED,
  pullParams,
  summaryParams,
  unignorePull,
} from '../../../src/core/repos/overview';
import { countChange, frames } from '../../../src/core/store/slices/repos';
import { taskWorld } from '../tasks/world';
import { AT, COUNTS, pullRow, REPO, summary, summaryRepo, TASK, taskOf, ZERO } from './answers';

describe('the summary', () => {
  it('reads the figures, branches, reader and read of every repository as the hub sends them', async () => {
    const t = await taskWorld();
    const throttled = summaryRepo({
      id: '0190f000-0000-7000-8000-00000000a002',
      repo: null,
      alias: 'app',
      read_at: null,
      read_error: 'alias_unmapped',
      private: null,
      reader: { state: 'throttled', reconcile_seconds: null, reset_at: AT },
      branches: [{ name: 'feature', head_sha: null, ci: 'none', ci_counts: {}, read_at: null }],
      blocked: false,
      counts: { ...ZERO, open_issues: null },
      ignored: 2,
    });
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, () => summary([summaryRepo(), throttled], { ignored: 2 }));
    const found = await loadSummary(t.context, t.org);
    expect(found.blocked).toBe(1);
    expect(found.ignored).toBe(2);
    expect(found.total).toBeNull();
    expect(found.blockedNames).toEqual([]);
    expect(found.reader).toEqual({ state: 'throttled', resetAt: AT });
    expect(found.totals).toEqual(COUNTS);
    expect(found.repos[0]).toEqual({
      id: REPO,
      repo: 'dfxswiss/backend',
      alias: 'api',
      readAt: AT,
      readError: null,
      private: false,
      reader: { state: 'ok', resetAt: null },
      blocked: true,
      branches: { develop: 'failure', staging: 'success', main: null },
      lights: [],
      counts: COUNTS,
      ignored: 0,
    });
    expect(found.repos[1]).toMatchObject({
      repo: null,
      alias: 'app',
      readError: 'alias_unmapped',
      reader: { state: 'throttled', resetAt: AT },
      branches: { develop: null, staging: null, main: null },
      counts: { open_issues: null },
      ignored: 2,
    });
  });

  it('takes the contract fixture and refuses answers outside the form', async () => {
    const t = await taskWorld();
    let answer: unknown = summaryFixture;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, () => answer);
    await expect(loadSummary(t.context, t.org)).resolves.toBeDefined();
    for (const bad of [
      null,
      summary('x' as never),
      summary([summaryRepo()], { blocked: -1 }),
      summary([summaryRepo()], { ignored: undefined }),
      summary([summaryRepo()], { totals: { ...COUNTS, open: 'x' } }),
      summary([summaryRepo({ id: 'nope' })]),
      summary([summaryRepo({ reader: { state: 'asleep' } })]),
      summary([summaryRepo({ reader: null })]),
      summary([summaryRepo({ branches: {} })]),
      summary([summaryRepo({ branches: [{ name: 'develop', ci: 'blue' }] })]),
      summary([summaryRepo({ counts: { ...COUNTS, open: null } })]),
      summary([summaryRepo({ counts: null })]),
      summary([summaryRepo({ ignored: -1 })]),
    ]) {
      answer = bad;
      await expect(loadSummary(t.context, t.org)).rejects.toBeInstanceOf(OverviewError);
    }
  });
});

describe('the repositories a page asks for', () => {
  it('sends the filter, the repository, the order and the limit, and nothing it does not name', async () => {
    expect(summaryParams({}).toString()).toBe('');
    const view = { show: 'blocked', repo: 'a/b', sort: 'open_desc', limit: 10 } as const;
    expect(summaryParams(view).toString()).toBe('show=blocked&repo=a%2Fb&sort=open_desc&limit=10');
    expect(summaryParams({ repo: 'a/b', evidence: true }).toString()).toBe('repo=a%2Fb&evidence=all');
    expect(summaryParams({ evidence: false }).toString()).toBe('');
  });

  it('takes the number, the blocked names and the reader of all of them from the hub', async () => {
    const t = await taskWorld();
    let extra: Record<string, unknown> = {
      repos_total: 12,
      blocked_repos: ['dfxswiss/web'],
      reader: { state: 'throttled', reconcile_seconds: null, reset_at: AT },
    };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, () => summary([summaryRepo()], extra));
    expect(await loadSummary(t.context, t.org, { limit: 10 })).toMatchObject({
      total: 12,
      blockedNames: ['dfxswiss/web'],
      reader: { state: 'throttled', resetAt: AT },
    });
    expect(t.client.of(`GET /v1/orgs/${t.org}/pulls/summary`)[0]!.target).toMatch(/\/summary\?limit=10$/);
    extra = {};
    expect((await loadSummary(t.context, t.org, { limit: 10 })).reader).toBeNull();
    for (const bad of [{ repos_total: undefined }, { blocked_repos: [7] }, { reader: { state: 'asleep' } }]) {
      extra = bad;
      await expect(loadSummary(t.context, t.org, { limit: 10 })).rejects.toBeInstanceOf(OverviewError);
    }
  });

  it('takes the contract fixture of a read with a limit', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, () => previewFixture);
    expect((await loadSummary(t.context, t.org, { limit: 10 })).total).toBe(previewFixture.repos_total);
  });
});

describe('the pull requests of a repository', () => {
  it('reads one page with its task, review and link, and the next page after `next`', async () => {
    const t = await taskWorld();
    const next = '0190f000-0000-7000-8000-0000000b0002';
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      if (query.get('after') === next) return { pulls: [pullRow(3)], more: false, next: null };
      return {
        pulls: [
          pullRow(1, { task: taskOf() }),
          pullRow(2, {
            class: 'draft',
            draft: true,
            review_decision: null,
            mergeable: null,
            task: taskOf({ number: null, state: null }),
          }),
        ],
        more: true,
        next,
      };
    });
    const first = await loadPulls(t.context, t.org, { repo: 'DFXswiss/Backend' });
    expect(first.next).toBe(next);
    expect(first.pulls[0]).toEqual({
      id: '0190f000-0000-7000-8000-0000000b0001',
      repo: 'dfxswiss/backend',
      number: 1,
      title: 'Change 1',
      author: 'someone',
      head: 'feature/1',
      base: 'develop',
      updatedAt: AT,
      url: 'https://github.com/dfxswiss/backend/pull/1',
      cls: 'merge_ready',
      mergeHold: null,
      draft: false,
      ci: 'success',
      mergeable: 'clean',
      review: 'approved',
      ignored: false,
      task: { id: TASK, number: 4, living: true },
    });
    expect(first.pulls[1]).toMatchObject({
      cls: 'draft',
      draft: true,
      review: 'none',
      mergeable: null,
      task: { id: TASK, number: null },
    });
    const second = await loadPulls(t.context, t.org, { repo: 'DFXswiss/Backend', after: next });
    expect(second).toEqual({ pulls: [expect.objectContaining({ number: 3, task: null })], next: null, total: null });
    expect(t.client.of(`GET /v1/orgs/${t.org}/pulls`).map((call) => call.target.split('?')[1])).toEqual([
      'repo=DFXswiss%2FBackend',
      `repo=DFXswiss%2FBackend&after=${next}`,
    ]);
  });

  it('sends the filters the route offers and only those', () => {
    expect(
      pullParams({
        repo: 'a/b',
        cls: 'merge_ready',
        author: 'someone',
        withoutTask: true,
        release: true,
        ignored: true,
      }).toString(),
    ).toBe('repo=a%2Fb&class=merge_ready&author=someone&task=none&release=1&ignored=1');
    expect(pullParams({ repo: 'a/b', cls: 'ready', author: '', withoutTask: false }).toString()).toBe('repo=a%2Fb');
    // a count of the overview page says itself which pull requests it holds: the hub refuses the two switches with it
    expect(pullParams({ repo: 'a/b', countedAs: 'red', release: true, ignored: true }).toString()).toBe(
      'repo=a%2Fb&counted_as=red',
    );
    expect(pullParams({ repo: 'a/b', limit: 10, total: true }).toString()).toBe('repo=a%2Fb&limit=10&total=true');
  });

  it('reads the condition that holds a pull request as the hub names it', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => heldFixture);
    const [held] = (await loadPulls(t.context, t.org, { repo: 'a/b' })).pulls;
    expect(held).toMatchObject({
      cls: 'waiting',
      mergeHold: { kind: 'all_checks', found: { code: 'aggregate_earlier', values: {} } },
    });
  });

  it('takes the contract fixture and a pull request without a task field, and refuses other answers', async () => {
    const t = await taskWorld();
    const { task: _task, ...older } = pullRow(1);
    let answer: unknown = pullsFixture;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => answer);
    await expect(loadPulls(t.context, t.org, { repo: 'a/b' })).resolves.toBeDefined();
    answer = { pulls: [older], more: false, next: null };
    expect((await loadPulls(t.context, t.org, { repo: 'a/b' })).pulls[0]!.task).toBeNull();
    expect((await loadPulls(t.context, t.org, { repo: 'a/b' })).total).toBeNull();
    // the hub counts up to its bound and says with one more that there are more
    answer = aboveFixture;
    expect((await loadPulls(t.context, t.org, { repo: 'a/b', limit: 10, total: true })).total).toBe(PULLS_COUNTED + 1);
    // `more` without `next` ends the paging
    answer = { pulls: [], more: true, next: null };
    expect((await loadPulls(t.context, t.org, { repo: 'a/b' })).next).toBeNull();
    for (const bad of [
      null,
      { pulls: null, more: false, next: null },
      { pulls: [], next: null },
      { pulls: ['x'], more: false, next: null },
      { pulls: [], more: false, next: null, total: -1 },
      { pulls: [pullRow(1, { id: 'nope' })], more: false, next: null },
      { pulls: [pullRow(1, { class: 'ready' })], more: false, next: null },
      { pulls: [pullRow(1, { ci: 'blue' })], more: false, next: null },
      { pulls: [pullRow(1, { title: null })], more: false, next: null },
      { pulls: [pullRow(1, { task: { id: TASK } })], more: false, next: null },
      { pulls: [pullRow(1, { merge_hold: { kind: 'all_checks' } })], more: false, next: null },
    ]) {
      answer = bad;
      await expect(loadPulls(t.context, t.org, { repo: 'a/b' })).rejects.toBeInstanceOf(OverviewError);
    }
  });
});

describe('the ignore list', () => {
  it('ignores a pull request by repository and number and ends the row of a pull request again', async () => {
    const t = await taskWorld();
    const row = '0190f000-0000-7000-8000-00000000c001';
    const pull = '0190f000-0000-7000-8000-0000000b0001';
    let added = true;
    t.client
      .on(`POST /v1/orgs/${t.org}/pulls/ignores`, () => ({ id: row, pull_id: pull, added }))
      .on(`GET /v1/orgs/${t.org}/pulls/ignores`, () => ({
        ignores: [
          { id: row, pull_id: pull, repo: 'a/b', alias: null, number: 1, title: 'x', state: 'open', created_at: AT },
        ],
        max: 500,
      }))
      .on(`POST /v1/orgs/${t.org}/pulls/ignores/${row}/remove`, () => ({ id: row, pull_id: pull, removed: true }));
    expect(await ignorePull(t.context, t.org, 'a/b', 1)).toBe(true);
    added = false;
    expect(await ignorePull(t.context, t.org, 'a/b', 1)).toBe(false);
    expect(t.client.of(`POST /v1/orgs/${t.org}/pulls/ignores`)[0]!.body).toEqual({ repo: 'a/b', number: 1 });
    expect(await unignorePull(t.context, t.org, pull)).toBe(true);
    expect(await unignorePull(t.context, t.org, '0190f000-0000-7000-8000-0000000b0009')).toBe(false);
    expect(t.client.of(`POST /v1/orgs/${t.org}/pulls/ignores/${row}/remove`)).toHaveLength(1);
  });

  it('refuses answers outside the form', async () => {
    const t = await taskWorld();
    t.client
      .on(`POST /v1/orgs/${t.org}/pulls/ignores`, () => ({ id: 'x' }))
      .on(`GET /v1/orgs/${t.org}/pulls/ignores`, () => ({ ignores: null }));
    await expect(ignorePull(t.context, t.org, 'a/b', 1)).rejects.toBeInstanceOf(OverviewError);
    await expect(unignorePull(t.context, t.org, REPO)).rejects.toBeInstanceOf(OverviewError);
  });
});

describe('the live counter', () => {
  it('counts the frames `pulls` of each org and ignores a frame without its org', async () => {
    const t = await taskWorld();
    frames.pulls(t.store, { org_id: t.org });
    frames.pulls(t.store, {});
    frames.pulls(t.store, null);
    countChange(t.store, t.org);
    expect(t.store.getState().repos.changes).toEqual({ [t.org]: 2 });
  });

  it('counts a frame of a measuring run for the page of the runs alone', async () => {
    const t = await taskWorld();
    frames.pulls(t.store, { org_id: t.org, measuring: true });
    expect(t.store.getState().repos).toEqual({ changes: {}, measuring: { [t.org]: 1 } });
    frames.pulls(t.store, { org_id: t.org });
    expect(t.store.getState().repos).toEqual({ changes: { [t.org]: 1 }, measuring: { [t.org]: 1 } });
  });
});
