// The two reads of a GitHub owner's overview page (ADR-2895, `core/github/owner.ts`): every field of an answer, the
// organizations asked and what of them is shown, the query, and a refused answer out of form.
import { describe, expect, it } from 'vitest';
import { entryParams, loadEntries, loadOwner, OwnerError, readOwner } from '../../../src/core/github/owner';
import { HubError } from '../../../src/core/net/signedFetch';
import { taskWorld } from '../tasks/world';
import { cell, counts, entries, entry, file, ignoredRow, type Json, NOW, page, repo } from './answers';

const OTHER = '0190f000-0000-7000-8000-00000000cafe';

describe('the page', () => {
  it('reads every field and keeps an absent figure null', async () => {
    const t = await taskWorld();
    const holds = [
      { kind: 'conflict' },
      { kind: 'merge_state' },
      { kind: 'draft' },
      { kind: 'checks', red: 1, running: 2 },
      { kind: 'list', list: 'test-results', state: 'waiting' },
      { kind: 'entries', list: 'response-times', red: 0, due: 3, never: 3, invalid: 1 },
      { kind: 'gate', item: 'release review', state: 'missing' },
    ];
    const release = { number: 9, title: 'Release', head: 'staging', base: 'main', holds };
    t.client.on(`GET /v1/orgs/${t.org}/github/Invented`, () =>
      page({
        totals: { repos: 1, pulls: null, ignored: 2, tests_red: 1, tests_due: 0, times_due: 0, times_slow: null },
        ignored: [
          entry({ target: { kind: 'pull', repo: 'invented/one', number: 5 } }),
          entry({ target: { kind: 'task', task_id: null }, duration: null, result: null, slow: true, invalid: true }),
        ],
        repos: [repo({ private: null, pulls: null, releases: [release] })],
        ignored_by_repo: [
          ignoredRow({
            measurements: { state: 'none', count: null, read_at: null },
            tests: { ...cell({ state: 'running', count: 3 }), runs: 1, markers: 2 },
          }),
        ],
      }),
    );
    const found = await loadOwner(t.context, t.org, 'Invented');
    expect(found.org).toBe(t.org);
    expect(found.totals).toMatchObject({ pulls: null, ignored: 2, times_slow: null });
    expect(found.ignored[0]).toMatchObject({
      target: { kind: 'pull', repo: 'invented/one', number: 5 },
      duration: 12.5,
    });
    expect(found.ignored[1]).toMatchObject({
      target: { kind: 'task', taskId: null },
      duration: null,
      result: null,
      slow: true,
      invalid: true,
    });
    expect(found.repos[0]).toMatchObject({
      private: null,
      pulls: null,
      branches: [{ name: 'develop', ci: 'success', readAt: NOW }],
    });
    expect(found.repos[0]!.releases[0]!.holds).toEqual(holds);
    expect(found.ignoredByRepo).toEqual([
      {
        repo: 'invented/one',
        measurements: { state: 'none', count: null, readAt: null },
        tests: { state: 'running', count: 3, readAt: NOW },
      },
    ]);
    expect(found.repos[0]!.lists.staging['response-times']).toMatchObject({ state: 'current', counts: counts() });
  });

  it('asks every organization, leaves out the ones without the owner and names the failed ones', async () => {
    const t = await taskWorld();
    const third = '0190f000-0000-7000-8000-00000000beef';
    t.client
      .on(`GET /v1/orgs/${OTHER}/github/invented`, () => {
        throw new HubError('not_found', 404);
      })
      .on(`GET /v1/orgs/${third}/github/invented`, () => {
        throw new HubError('unavailable', 503);
      })
      .on(`GET /v1/orgs/${t.org}/github/invented`, () => page());
    expect(await readOwner(t.context, OTHER, 'invented')).toEqual({ page: null });
    expect(await readOwner(t.context, third, 'invented')).toEqual({ code: 'unavailable' });
    expect(await readOwner(t.context, t.org, 'invented')).toMatchObject({ page: { org: t.org } });
  });

  it.each<[string, Json]>([
    ['no totals', { totals: null }],
    ['a figure that is no number', { totals: { repos: '1' } }],
    ['no list of repositories', { repos: {} }],
    ['an unknown CI state', { repos: [repo({ branches: [{ name: 'develop', ci: 'maybe' }] })] }],
    [
      'an unknown reason',
      { repos: [repo({ releases: [{ number: 1, title: '', head: '', base: '', holds: [{ kind: 'x' }] }] })] },
    ],
    ['an unknown target', { ignored: [entry({ target: { kind: 'person' } })] }],
    ['an unknown list state', { repos: [repo({ lists: { develop: { 'test-results': file({ state: 'x' }) } } })] }],
    ['an unknown state of a cell', { ignored_by_repo: [ignoredRow({ measurements: cell({ state: 'x' }) })] }],
    ['an unknown kind of a marker', { ignored: [entry({ marker: { line: 3, kind: 'x' } })] }],
    ['a name that is no text', { owner: 1 }],
  ])('refuses %s', async (_name, values) => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => page(values));
    await expect(loadOwner(t.context, t.org, 'invented')).rejects.toBeInstanceOf(OwnerError);
  });
});

describe('the rows', () => {
  it('reads a page with the repositories and the next one', async () => {
    const t = await taskWorld();
    const answer = {
      repo: 'invented/one',
      read_at: null,
      problem: 'stale',
      lists: { 'test-results': file() },
      markers: cell({ count: 2 }),
    };
    t.client.on(`GET /v1/orgs/${t.org}/github/invented/entries`, () =>
      entries({
        repos: [answer],
        entries: [entry({ marker: { line: 3, kind: 'todo' } })],
        next: 100,
        total: 101,
      }),
    );
    const found = await loadEntries(t.context, t.org, 'invented', { state: 'red', after: 100 });
    expect(found).toMatchObject({ branch: 'develop', total: 101, next: 100 });
    expect(found.repos[0]).toMatchObject({ readAt: null, problem: 'stale', markers: { count: 2, readAt: NOW } });
    expect(found.entries[0]).toMatchObject({ marker: { line: 3, kind: 'todo' } });
    expect(Object.keys(found.repos[0]!.lists)).toEqual(['test-results']);
    await loadEntries(t.context, t.org, 'invented', {});
    expect(
      t.client.of(`GET /v1/orgs/${t.org}/github/invented/entries`).map((call) => call.target.split('?')[1]),
    ).toEqual(['state=red&after=100', undefined]);
  });

  it('sends only what the route takes', () => {
    const whole = { list: 'test-results', branch: 'staging', state: 'never', repo: 'one' };
    expect(entryParams(whole).toString()).toBe('list=test-results&branch=staging&state=never&repo=one');
    const skipped = { list: 'test-results', state: 'skipped' };
    expect(entryParams(skipped).toString()).toBe('list=test-results&state=skipped');
    expect(entryParams({ list: 'x', branch: 'main', state: 'y', repo: 'a/b' }).toString()).toBe('');
  });
});
