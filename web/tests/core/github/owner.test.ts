// The two reads of a GitHub owner's overview page (ADR-2895, `core/github/owner.ts`): every field of an answer, the
// organizations asked and what of them is shown, the query, and a refused answer out of form.
import { describe, expect, it } from 'vitest';
import { entryParams, findOwner, loadEntries, loadOwner, OwnerError } from '../../../src/core/github/owner';
import { HubError } from '../../../src/core/net/signedFetch';
import { taskWorld } from '../tasks/world';
import { counts, entries, entry, file, type Json, page, repo } from './answers';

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
      branches: [{ name: 'develop', ci: 'success' }],
    });
    expect(found.repos[0]!.releases[0]!.holds).toEqual(holds);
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
    const found = await findOwner(t.context, [OTHER, third, t.org], 'invented');
    expect(found.pages.map((item) => item.org)).toEqual([t.org]);
    expect(found.failed).toEqual([{ org: third, code: 'unavailable' }]);
  });

  it('keeps the order of the organizations, whichever answers first', async () => {
    const t = await taskWorld();
    const [late, first, second] = [
      OTHER,
      '0190f000-0000-7000-8000-00000000beef',
      '0190f000-0000-7000-8000-00000000feed',
    ];
    const answers: string[] = [];
    const refuse = (): never => {
      throw new HubError('unavailable', 503);
    };
    let release = () => {};
    const waiting = new Promise<void>((resolve) => (release = resolve));
    let refused = () => {};
    const after = new Promise<void>((resolve) => (refused = resolve));
    t.client
      .on(`GET /v1/orgs/${late}/github/invented`, async () => {
        await waiting;
        answers.push(late);
        return page();
      })
      .on(`GET /v1/orgs/${t.org}/github/invented`, () => {
        answers.push(t.org);
        release();
        return page();
      })
      .on(`GET /v1/orgs/${first}/github/invented`, async () => {
        await after;
        // the refusal of the second organization has settled
        await new Promise((resolve) => setTimeout(resolve, 0));
        refuse();
      })
      .on(`GET /v1/orgs/${second}/github/invented`, () => {
        refused();
        refuse();
      });
    const found = await findOwner(t.context, [late, t.org, first, second], 'invented');
    expect(answers).toEqual([t.org, late]);
    expect(found.pages.map((item) => item.org)).toEqual([late, t.org]);
    expect(found.failed.map((item) => item.org)).toEqual([first, second]);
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
    const answer = { repo: 'invented/one', read_at: null, problem: 'stale', lists: { 'test-results': file() } };
    t.client.on(`GET /v1/orgs/${t.org}/github/invented/entries`, () =>
      entries({ repos: [answer], next: 100, total: 101 }),
    );
    const found = await loadEntries(t.context, t.org, 'invented', { state: 'red', after: 100 });
    expect(found).toMatchObject({ branch: 'develop', total: 101, next: 100 });
    expect(found.repos[0]).toMatchObject({ readAt: null, problem: 'stale' });
    expect(Object.keys(found.repos[0]!.lists)).toEqual(['test-results']);
    await loadEntries(t.context, t.org, 'invented', {});
    expect(
      t.client.of(`GET /v1/orgs/${t.org}/github/invented/entries`).map((call) => call.target.split('?')[1]),
    ).toEqual(['state=red&after=100', undefined]);
  });

  it('sends only what the route takes', () => {
    const whole = { list: 'test-results', branch: 'staging', state: 'never', repo: 'one' };
    expect(entryParams(whole).toString()).toBe('list=test-results&branch=staging&state=never&repo=one');
    expect(entryParams({ list: 'x', branch: 'main', state: 'y', repo: 'a/b' }).toString()).toBe('');
  });
});
