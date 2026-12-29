// U-WEB-core-open-all (ADR-1516 section 10, contracts/changes/PULLS-EVERY-OPEN.md): the read of every open pull request
// of the overview repositories - the query of only the filters that are set, the answer as the hub gives it (state,
// blockers, task, person, who acts next, the total and the next page), every malformed answer refused, and the pages a
// "Load more" or "Load all" asked for read one after the other.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadOpenAll, NEXT, openAllQuery, readOpenAll, STATES } from '../../../src/core/repos/openAll';
import { taskWorld } from '../tasks/world';

const ROW = {
  id: '01900000-0000-7000-8000-000000000010',
  repo: 'Example-Org/App',
  number: 42,
  title: 'Add the export',
  author: 'example-user',
  draft: false,
  base: 'develop',
  release: false,
  created_at: '2026-12-20T08:00:00.000Z',
  updated_at: '2026-12-22T09:00:00.000Z',
  changed_at: '2026-12-22T09:05:00.000Z',
  state: 'review_missing',
  blockers: ['checks_running', 'review2_missing'],
  task: { id: '01900000-0000-7000-8000-000000000020', number: 17 },
  task_hidden: false,
  person_id: '01900000-0000-7000-8000-000000000001',
  next: 'person',
  work: {
    kind: 'running',
    step: 'review_2',
    unknown: null,
    by: { kind: 'review', id: '01900000-0000-7000-8000-000000000030' },
    since: '2026-12-22T09:01:00.000Z',
    until: '2026-12-22T13:00:00.000Z',
    overdue: false,
  },
};

describe('the query of one page', () => {
  it('names only the filters that are set and leaves the default kind and order out', () => {
    expect(openAllQuery({ kind: 'feature' }, null).toString()).toBe('');
    expect(
      openAllQuery({ kind: 'feature', repo: '', state: '', age: '', person: null, sort: 'newest' }, null).toString(),
    ).toBe('');
    expect(
      openAllQuery(
        { kind: 'release', repo: 'Example-Org/App', state: 'ready', age: 'week', person: 'none', sort: 'state' },
        'after-id',
      ).toString(),
    ).toBe('kind=release&repo=Example-Org%2FApp&state=ready&age=week&person=none&sort=state&after=after-id');
    expect(openAllQuery({ kind: 'feature', person: '' }, null).toString()).toBe('');
  });

  it('names the workgroup only with a person', () => {
    const search = (person: string | null) => openAllQuery({ kind: 'feature', person, wg: 'w' }, null).toString();
    expect(search('p')).toBe('person=p&wg=w');
    expect([search(null), search(''), search('none')]).toEqual(['', '', 'person=none']);
  });
});

describe('the answer of the hub', () => {
  it('reads a page with every field of a row and the next page while there is more', async () => {
    const t = await taskWorld();
    const targets: string[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
      targets.push(target);
      return {
        total: 3,
        uncounted: 1,
        pulls: [
          ROW,
          {
            ...ROW,
            task: null,
            person_id: null,
            work: { kind: 'hidden', step: null, unknown: null, by: null, since: null, until: null, overdue: false },
          },
          { ...ROW, work: null },
        ],
        more: true,
        next: ROW.id,
      };
    });
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature', state: 'review_missing' }, null);
    expect(targets).toEqual([`/v1/orgs/${t.org}/pulls/open-all?state=review_missing&form=2`]);
    expect(page.total).toBe(3);
    expect(page.uncounted).toBe(1);
    expect(page.next).toBe(ROW.id);
    expect(page.pulls[0]).toEqual({
      id: ROW.id,
      repo: 'Example-Org/App',
      number: 42,
      title: 'Add the export',
      author: 'example-user',
      draft: false,
      base: 'develop',
      release: false,
      createdAt: ROW.created_at,
      updatedAt: ROW.updated_at,
      changedAt: ROW.changed_at,
      state: 'review_missing',
      blockers: ['checks_running', 'review2_missing'],
      task: { id: ROW.task.id, number: 17 },
      taskHidden: false,
      personId: ROW.person_id,
      next: 'person',
      work: ROW.work,
    });
    expect(page.pulls[1]!.task).toBeNull();
    expect(page.pulls[1]!.work).toMatchObject({ kind: 'hidden', step: null, by: null });
    expect(page.pulls[2]!.work).toBeNull();
    await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(targets[1]).toBe(`/v1/orgs/${t.org}/pulls/open-all?form=2`);
    // a preview asks for its rows only
    await loadOpenAll(t.context, t.org, { kind: 'release' }, null, 10);
    expect(targets[2]).toBe(`/v1/orgs/${t.org}/pulls/open-all?kind=release&limit=10&form=2`);
  });

  it('takes every state and actor of the hub, and no total where the hub keeps no figure', async () => {
    const t = await taskWorld();
    const rows = [...STATES.map((state) => ({ ...ROW, state })), ...NEXT.map((next) => ({ ...ROW, next }))];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => ({
      total: null,
      uncounted: 0,
      pulls: rows,
      more: false,
      next: null,
      counted_at: '2026-12-22T09:05:00.000Z',
    }));
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(page.total).toBeNull();
    expect(page.pulls.slice(0, STATES.length).map((pull) => pull.state)).toEqual([...STATES]);
    expect(page.pulls.slice(STATES.length).map((pull) => pull.next)).toEqual([...NEXT]);
  });

  it('refuses every answer of another form', async () => {
    const t = await taskWorld();
    const answers: unknown[] = [
      null,
      { total: -1, uncounted: 0, pulls: [], more: false, next: null },
      { total: 0, uncounted: 0.5, pulls: [], more: false, next: null },
      { total: 0, uncounted: 0, pulls: {}, more: false, next: null },
      { total: 0, uncounted: 0, pulls: [], more: 'no', next: null },
      { total: 0, uncounted: 0, pulls: [], more: false, next: 7 },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, state: 'merged' }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, blockers: ['weather'] }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, blockers: 'draft' }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, next: 'someone' }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, task: { id: 7, number: 1 } }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, task: 'task' }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, task: { id: ROW.id, number: -2 } }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, person_id: 3 }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, task_hidden: 'no' }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, number: 'one' }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, draft: null }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, release: null }], more: false, next: null },
      { total: 1, uncounted: 0, pulls: [{ ...ROW, changed_at: null }], more: false, next: null },
      ...[
        undefined,
        { ...ROW.work, kind: 'fine' },
        { ...ROW.work, step: 'weather' },
        { ...ROW.work, unknown: 7 },
        { ...ROW.work, since: 7 },
        { ...ROW.work, until: 7 },
        { ...ROW.work, overdue: null },
        { ...ROW.work, by: 'hub' },
        { ...ROW.work, by: { kind: 'someone', id: null } },
        { ...ROW.work, by: { kind: 'hub', id: 7 } },
      ].map((work) => ({ total: 1, uncounted: 0, pulls: [{ ...ROW, work }], more: false, next: null })),
      { total: 1, uncounted: 0, pulls: [7], more: false, next: null },
    ];
    let index = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => answers[index]);
    for (index = 0; index < answers.length; index += 1) {
      await expect(loadOpenAll(t.context, t.org, { kind: 'feature' }, null), String(index)).rejects.toThrow();
    }
  });
});

describe('a hub from before the present form of the answer', () => {
  /** That hub: it refuses a parameter it does not know without a pointer and a state it does not know with one, and
   *  answers its own words. */
  function former(t: Awaited<ReturnType<typeof taskWorld>>): URLSearchParams[] {
    const asked: URLSearchParams[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      asked.push(query);
      if (query.has('form') || query.has('wg')) throw new HubError('request_invalid', 400);
      if (query.get('state')?.startsWith('review_'))
        throw new HubError('request_invalid', 400, { pointers: ['/state'] });
      return { total: 1, uncounted: 0, pulls: [{ ...ROW, state: 'review' }], more: false, next: null };
    });
    return asked;
  }

  it('is asked once more in its own words, and its state of a review is read', async () => {
    const t = await taskWorld();
    const asked = former(t);
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature', person: 'p', wg: 'w' }, null, 10);
    expect([page.total, page.pulls.map((pull) => pull.state)]).toEqual([1, ['review']]);
    expect(asked.map(String)).toEqual(['person=p&wg=w&limit=10&form=2', 'person=p&limit=10']);
    for (const state of ['review_defects', 'review_missing', 'review']) {
      await loadOpenAll(t.context, t.org, { kind: 'feature', state }, null);
      expect(asked.at(-1)!.toString()).toBe('state=review');
    }
    await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(asked.at(-1)!.toString()).toBe('');
  });

  it('is not suspected where the hub refuses a value or fails otherwise', async () => {
    const t = await taskWorld();
    for (const refusal of [
      new HubError('request_invalid', 400, { pointers: ['/state'] }),
      new HubError('not_found', 404),
      new HubError('request_invalid', 200, { pointers: [] }),
      new Error('down'),
    ]) {
      let reads = 0;
      t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => {
        reads += 1;
        throw refusal;
      });
      await expect(loadOpenAll(t.context, t.org, { kind: 'feature' }, null)).rejects.toBe(refusal);
      expect(reads).toBe(1);
    }
  });
});

describe('the pages a list asked for', () => {
  it('reads them one after the other, each after the last row of the one before, and stops at the last', async () => {
    const t = await taskWorld();
    const afters: (string | null)[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
      const after = new URL(target, 'https://hub.example').searchParams.get('after');
      afters.push(after);
      const page = after === null ? 1 : Number(after.slice(-1)) + 1;
      const id = `01900000-0000-7000-8000-00000000000${page}`;
      return {
        total: 3,
        uncounted: 0,
        pulls: [{ ...ROW, id, number: page }],
        more: page < 3,
        next: page < 3 ? id : null,
      };
    });
    const two = await readOpenAll(t.context, t.org, { kind: 'release' }, 2, null);
    expect(two.pulls.map((pull) => pull.number)).toEqual([1, 2]);
    expect(two.next).toBe('01900000-0000-7000-8000-000000000002');
    expect(two.pages).toBe(2);
    expect(afters).toEqual([null, '01900000-0000-7000-8000-000000000001']);
    const all = await readOpenAll(t.context, t.org, { kind: 'release' }, 40, null);
    expect(all.pulls.map((pull) => pull.number)).toEqual([1, 2, 3]);
    expect(all.next).toBeNull();
    expect(all.total).toBe(3);
    // with the pages before only what follows them is read, and nothing after the last page
    afters.length = 0;
    const more = await readOpenAll(t.context, t.org, { kind: 'release' }, 3, two);
    expect(more.pulls.map((pull) => pull.number)).toEqual([1, 2, 3]);
    expect([more.pages, more.next]).toEqual([3, null]);
    expect(afters).toEqual(['01900000-0000-7000-8000-000000000002']);
    expect((await readOpenAll(t.context, t.org, { kind: 'release' }, 4, more)).pulls).toHaveLength(3);
    expect(afters).toHaveLength(1);
  });
});
