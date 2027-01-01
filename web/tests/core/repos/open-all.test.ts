// U-WEB-core-open-all (ADR-1516 section 10, contracts/changes/PULLS-EVERY-OPEN.md): the read of every open pull request
// of the overview repositories - the query of only the filters that are set, the answer as the hub gives it (state,
// blockers, task, person, who acts next, the total and the next page), every malformed answer refused, and the pages a
// "Load more" or "Load all" asked for read one after the other.
import { describe, expect, it } from 'vitest';
import heldFixture from '../../../../contracts/fixtures/api/pulls-open-all.response/valid/merge-hold.json';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadOpenAll, NEXT, openAllQuery, readOpenAll, STATES, WORK_REPEATS } from '../../../src/core/repos/openAll';
import { loadOpenCounts, loadOpenList } from '../../../src/core/repos/openCounts';
import { loadOpenHistory } from '../../../src/core/repos/openHistory';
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
    ).toBe('kind=release&repo=Example-Org%2FApp&state=ready&age=week&person=none&form=3&sort=state&after=after-id');
    expect(openAllQuery({ kind: 'feature', person: '' }, null).toString()).toBe('');
    expect(openAllQuery({ kind: 'feature', next: '' }, null).toString()).toBe('');
  });

  it('names every kind and who acts next', () => {
    expect(openAllQuery({ kind: 'all' }, null).toString()).toBe('kind=all');
    expect(openAllQuery({ kind: 'all', state: 'red', next: 'session', person: 'a-user' }, null, 10).toString()).toBe(
      'kind=all&state=red&next=session&person=a-user&form=3&limit=10',
    );
  });

  it('names the form that counts every workgroup with each person, and without one none', () => {
    const search = (person: string | null) => openAllQuery({ kind: 'feature', person }, null).toString();
    expect([search('p'), search('none'), search('hidden')]).toEqual([
      'person=p&form=3',
      'person=none&form=3',
      'person=hidden&form=3',
    ]);
    expect([search(null), search('')]).toEqual(['', '']);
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
      mergeHold: null,
      // a hub that names nothing that repeats, as every one before ADR-4718
      work: { ...ROW.work, repeats: null },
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

  it('reads the condition that holds a waiting one', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => heldFixture);
    const [held] = (await loadOpenAll(t.context, t.org, { kind: 'feature' }, null)).pulls;
    expect(held).toMatchObject({
      state: 'waiting',
      next: 'hub',
      mergeHold: { kind: 'review1_blockers', found: { code: 'blockers', values: { count: '2' } } },
    });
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

  it('reads a step the hub sends as unknown by its word, and keeps a word it does not know', async () => {
    const t = await taskWorld();
    const words = ['parked', 'no_device', 'rounds_pause', 'review_refused', 'a_newer_step', null];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => ({
      total: null,
      uncounted: 0,
      pulls: words.map((unknown) => ({ ...ROW, work: { ...ROW.work, step: 'unknown', unknown } })),
      more: false,
      next: null,
    }));
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(page.pulls.map((pull) => [pull.work?.step, pull.work?.unknown])).toEqual([
      ['parked', null],
      ['no_device', null],
      ['rounds_pause', null],
      ['review_refused', null],
      ['unknown', 'a_newer_step'],
      ['unknown', null],
    ]);
  });

  it('reads the place of a pull request in the queue for the heavy runs, where the hub names one', async () => {
    const t = await taskWorld();
    const queued = { ...ROW.work, step: 'unknown', unknown: 'heavy_queue', place: 2 };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => ({
      total: null,
      uncounted: 0,
      pulls: [{ ...ROW, work: queued }, ROW],
      more: false,
      next: null,
    }));
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(page.pulls.map((pull) => [pull.work?.step, pull.work?.place])).toEqual([
      ['heavy_queue', 2],
      ['review_2', undefined],
    ]);
    expect(page.pulls[1]?.work).not.toHaveProperty('place');
  });

  it('reads what repeats without an end with its count', async () => {
    const t = await taskWorld();
    const repeats = WORK_REPEATS.map((reason, index) => ({ reason, count: index + 3 }));
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => ({
      total: null,
      uncounted: 0,
      pulls: repeats.map((found) => ({ ...ROW, work: { ...ROW.work, repeats: found } })),
      more: false,
      next: null,
    }));
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(page.pulls.map((pull) => pull.work?.repeats)).toEqual(repeats);
  });

  it('keeps the total as the hub gives it: none is null, never the number of its rows', async () => {
    const t = await taskWorld();
    let total: number | null = null;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => ({
      total,
      uncounted: 0,
      pulls: [ROW],
      more: false,
      next: null,
    }));
    expect((await loadOpenAll(t.context, t.org, { kind: 'all' }, null)).total).toBeNull();
    total = 69;
    expect((await loadOpenAll(t.context, t.org, { kind: 'all' }, null)).total).toBe(69);
  });

  it('refuses every answer of another form', async () => {
    const t = await taskWorld();
    const answers: unknown[] = [
      null,
      { total: -1, uncounted: 0, pulls: [], more: false, next: null },
      { uncounted: 0, pulls: [], more: false, next: null },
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
      { total: 1, uncounted: 0, pulls: [{ ...ROW, merge_hold: 'all_checks' }], more: false, next: null },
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
        { ...ROW.work, step: 'heavy_queue', place: 'first' },
        { ...ROW.work, repeats: 'many_rounds' },
        { ...ROW.work, repeats: { reason: 'weather', count: 3 } },
        { ...ROW.work, repeats: { reason: 'job_again', count: 'three' } },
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
      const rows = [1, 2, 3].map((number) => ({ ...ROW, number, state: 'review' }));
      return { total: 3, uncounted: 0, pulls: rows, more: false, next: null };
    });
    return asked;
  }

  it('is asked once more where its query means the same list, and its state of a review is read', async () => {
    const t = await taskWorld();
    const asked = former(t);
    const page = await loadOpenAll(t.context, t.org, { kind: 'feature', state: 'review' }, null, 10);
    expect([page.total, page.pulls.map((pull) => pull.state)]).toEqual([3, ['review', 'review', 'review']]);
    expect(asked.map(String)).toEqual(['state=review&limit=10&form=2', 'state=review&limit=10']);
    await loadOpenAll(t.context, t.org, { kind: 'release' }, null);
    expect(asked.at(-1)!.toString()).toBe('kind=release');
    await loadOpenAll(t.context, t.org, { kind: 'feature' }, null);
    expect(asked.at(-1)!.toString()).toBe('');
  });

  // red before: the person's list came without the workgroup, and either state of a review as both (Review 2 of #4386)
  it('is not asked for a wider list than the one the page shows', async () => {
    const t = await taskWorld();
    const asked = former(t);
    for (const [only, form] of [
      [{ person: 'p' }, '3'],
      [{ person: 'none' }, '3'],
      [{ person: 'p', state: 'draft' }, '3'],
      [{ state: 'review_defects' }, '2'],
      [{ state: 'review_missing' }, '2'],
    ] as const) {
      asked.length = 0;
      await expect(loadOpenAll(t.context, t.org, { kind: 'feature', ...only }, null)).rejects.toMatchObject({
        code: 'response_invalid',
      });
      expect(asked.map((query) => query.get('form'))).toEqual([form]);
    }
  });

  it('gives no figure, list or chart of a person either', async () => {
    const t = await taskWorld();
    const answers: Readonly<Record<string, Record<string, unknown>>> = {
      'open-counts': { repos: [{ repo: ROW.repo, open: 3 }], total: 3, uncounted: 0 },
      'open-list': { repo: ROW.repo, open: 3, pulls: [], more: false, next: null },
      'open-history': { slot_seconds: 1800, days: 7, person: 'p', first_at: null, latest_at: null, points: [] },
    };
    const chart = {
      counts: { wg: 'w', person: 'p', age: null },
      slots: 0,
      complete: 0,
      gaps: 0,
      absent: 0,
      stale: false,
    };
    const reads: Readonly<Record<string, (person: string | null) => Promise<unknown>>> = {
      'open-counts': (person) => loadOpenCounts(t.context, t.org, person),
      'open-list': (person) => loadOpenList(t.context, t.org, ROW.repo, null, person),
      'open-history': (person) => loadOpenHistory(t.context, t.org, 7, person, null, 'w'),
    };
    for (const [name, read] of Object.entries(reads)) {
      // the course over time counts a person within one workgroup, the others in every one the reader reads
      const form = name === 'open-history' ? '2' : '3';
      let present = false;
      t.client.on(`GET /v1/orgs/${t.org}/pulls/${name}`, (_body: unknown, target: string) => {
        const query = new URL(target, 'https://hub.example').searchParams;
        // the present hub refuses a person without the form, as it does the page from before (Review 1 of #4386)
        if (present && query.has('person') && query.get('form') !== form) throw new HubError('client_outdated', 409);
        if (!present && (query.has('wg') || query.has('form'))) throw new HubError('request_invalid', 400);
        return { ...answers[name], ...(present && { counted_at: null, ...chart }) };
      });
      await expect(read('p'), name).rejects.toMatchObject({ code: 'response_invalid' });
      // everybody's figures mean the same there, but its chart names none of what the page shows beside the line; the
      // present hub answers the person's
      if (name === 'open-history') await expect(read(null)).rejects.toMatchObject({ code: 'response_invalid' });
      else await expect(read(null), name).resolves.toBeDefined();
      present = true;
      await expect(read('p'), name).resolves.toBeDefined();
      // any other failure stays as the hub named it
      const refusal = new HubError('not_found', 404);
      t.client.on(`GET /v1/orgs/${t.org}/pulls/${name}`, () => {
        throw refusal;
      });
      await expect(read('p'), name).rejects.toBe(refusal);
    }
  });

  it('shows none either where the hub takes the query and answers in its former form', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
      repos: [{ repo: ROW.repo, open: 3 }],
      total: 3,
      uncounted: 0,
    }));
    await expect(loadOpenCounts(t.context, t.org, 'p')).rejects.toMatchObject({ code: 'response_invalid' });
    // everybody's counts mean the same in that form, which names no bars
    expect(await loadOpenCounts(t.context, t.org)).toMatchObject({ total: 3, people: null });
  });

  it('reads the bars as the hub names them, and refuses them in another form', async () => {
    const t = await taskWorld();
    let people: unknown = [
      { person: ROW.person_id, open: 2 },
      { person: 'none', open: 1 },
    ];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
      repos: [{ repo: ROW.repo, open: 3 }],
      total: 3,
      uncounted: 0,
      people,
      counted_at: null,
    }));
    expect((await loadOpenCounts(t.context, t.org)).people).toEqual(people);
    for (people of [{}, [7], [{ person: 7, open: 1 }], [{ person: 'none', open: -1 }], [{ person: 'none' }]])
      await expect(loadOpenCounts(t.context, t.org), JSON.stringify(people)).rejects.toMatchObject({
        code: 'response_invalid',
      });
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
