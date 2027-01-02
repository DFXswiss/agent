// The state of the pull requests a view shows, read from the hub alone (ADR-1137, ADR-1316 work package P2): the
// summary of the organization names the core repositories the hub keeps, the hub's row of each pull request gives its
// state; a repository the hub does not keep, one it cannot read, a pull request without a row and a row of another
// form are failures of that pull request alone, a refused summary fails the batch; every waiting pull request of a
// workgroup goes into one batch (at most 50), an unknown `mergeable` is read once more (once per asked read), and a fix
// is followed by a fresh read - against the core task world, whose client answers the hub's routes. No device is asked.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { type PullState, PULLS_MAX } from '../../../src/core/pulls/checks';
import { STATES_PAGES_MAX, STATES_REPOS_MAX } from '../../../src/core/pulls/hubState';
import {
  beingChecked,
  checkPulls,
  readStatuses,
  RECHECK_MS,
  refreshAfterFix,
  type Timer,
} from '../../../src/core/pulls/status';
import { pullStatus } from '../../../src/core/pulls/state';
import { canFix, displayOf } from '../../../src/core/pulls/view';
import { taskWorld, type TaskWorld } from '../tasks/world';

const SHA = 'a'.repeat(40);

interface Hub {
  /** The rows by `owner/name#n` in lower case. */
  readonly rows: Map<string, Record<string, unknown>>;
  /** The repositories the hub keeps (lower case) with their `read_error`. */
  readonly repos: Map<string, string | null>;
  /** The paths of every read of a row. */
  readonly reads: string[];
}

const row = (repo: string, number: number, extra: Record<string, unknown> = {}) => ({
  id: `row-${number}`,
  repo: repo.toLowerCase(),
  number,
  title: `PR ${number}`,
  author: 'octo-user',
  state: 'open',
  draft: false,
  base: 'main',
  head: 'feature',
  head_sha: SHA,
  mergeable: 'conflict',
  mergeable_current: true,
  updated_at: '2026-12-15T10:00:00.000Z',
  ...extra,
});

/** A world whose hub keeps `a/b` and answers a row for every pull request of it (`answer` changes a row). */
async function world(answer: (number: number) => Record<string, unknown> = () => ({})) {
  const w = await taskWorld();
  const hub: Hub = { rows: new Map(), repos: new Map([['a/b', null]]), reads: [] };
  w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => ({
    repos: [
      ...[...hub.repos].map(([repo, error]) => ({ repo, read_error: error, reader: { state: 'ok' } })),
      { repo: null, read_error: 'alias_unmapped' }, // an alias the hub could not map names nothing
      'junk',
    ],
  }));
  const single = async (_body: unknown, target: string) => {
    hub.reads.push(target);
    const [owner, name, number] = target.split('?')[0]!.split('/').slice(-3);
    const key = `${owner}/${name}#${number}`.toLowerCase();
    const known = hub.rows.get(key);
    if (known !== undefined) return known;
    if (!hub.repos.has(`${owner}/${name}`.toLowerCase())) throw new HubError('not_found', 404);
    return row(`${owner}/${name}`, Number(number), answer(Number(number)));
  };
  for (let number = 1; number <= PULLS_MAX + 1; number += 1)
    w.client.on(`GET /v1/orgs/${w.org}/pulls/a/b/${number}`, single);
  w.client.on(`GET /v1/orgs/${w.org}/pulls/A/B/1`, single); // the address as the link spells it
  return { w, hub };
}

/** A timer whose ticks the test runs. */
function manualTimer() {
  const ticks: { tick: () => void; ms: number; stopped: boolean }[] = [];
  const timer: Timer = {
    start: (tick, ms) => {
      ticks.push({ tick, ms, stopped: false });
      return ticks.length - 1;
    },
  };
  const run = (ms: number) => {
    for (const item of ticks.filter((entry) => entry.ms === ms && !entry.stopped)) {
      item.stopped = true;
      item.tick();
    }
  };
  return { ticks, timer, run };
}

const target = (w: TaskWorld) => ({ org: w.org, wg: w.wg, task: null });
const status = (w: TaskWorld, key: string) => pullStatus(w.store.getState().pulls, w.wg, key);
const summaries = (w: TaskWorld) => w.client.of(`GET /v1/orgs/${w.org}/pulls/summary`).length;

/** Waits until no pull request of `keys` is being checked. */
async function settled(w: TaskWorld, keys: readonly string[]) {
  await vi.waitFor(() => {
    for (const key of keys) expect(status(w, key)?.status).not.toBe('checking');
  });
}

afterEach(() => vi.useRealTimers());

describe('readStatuses', () => {
  it("reads the hub's row of each pull request of a kept repository and asks no device", async () => {
    const { w, hub } = await world();
    const states = await readStatuses(w.context, target(w), [{ repo: 'A/B', number: 1 }]);
    expect([...states.keys()]).toEqual(['a/b#1']);
    expect(states.get('a/b#1')).toMatchObject({ repo: 'A/B', found: true, mergeable: false, head_sha: SHA });
    expect(hub.reads).toEqual([`/v1/orgs/${w.org}/pulls/A/B/1?blockers=10`]);
    expect(w.client.calls.some((call) => call.target.startsWith('/v1/me/devices'))).toBe(false);
    expect(w.client.calls.some((call) => call.target.startsWith('/v1/device-requests'))).toBe(false);
  });

  it('names what the hub could not read, pull request by pull request', async () => {
    const { w, hub } = await world();
    hub.repos.set('c/d', 'not_installed');
    hub.rows.set('a/b#2', { ...row('a/b', 2), state: 'dirty' }); // a row of another form
    hub.rows.set('a/b#3', row('a/b', 4)); // a row of another pull request
    hub.repos.set('e/f', null);
    w.client.on(`GET /v1/orgs/${w.org}/pulls/e/f/1`, () => {
      throw new HubError('forbidden', 403);
    });
    w.client.on(`GET /v1/orgs/${w.org}/pulls/a/b/9`, () => {
      throw new HubError('not_found', 404);
    });
    const states = await readStatuses(w.context, target(w), [
      { repo: 'x/y', number: 1 },
      { repo: 'c/d', number: 1 },
      { repo: 'a/b', number: 2 },
      { repo: 'a/b', number: 3 },
      { repo: 'a/b', number: 9 },
      { repo: 'e/f', number: 1 },
    ]);
    expect(Object.fromEntries(states)).toEqual({
      'x/y#1': 'not_kept',
      'c/d#1': 'read_not_installed',
      'a/b#2': 'response_invalid',
      'a/b#3': 'response_invalid',
      'a/b#9': 'no_row',
      'e/f#1': 'forbidden',
    });
  });

  it("carries the hub's reader with the row, and names it as the cause of a missing row (REVIEW.md E-88)", async () => {
    const { w } = await world();
    const reset = '2026-12-15T11:00:00.000Z';
    const repos: Record<string, unknown> = {
      'a/b': { state: 'throttled', reset_at: reset },
      'c/d': { state: 'throttled' },
      'e/f': { state: 'not_configured' },
      'g/h': { state: 'ok', reconcile_seconds: 60 },
      'i/j': 'junk',
      'k/l': { state: 'throttled', reset_at: reset },
      'm/n': { state: 'not_configured' },
      'o/p': { state: 'throttled', reset_at: reset },
    };
    w.client.on(`GET /v1/orgs/${w.org}/pulls/o/p/1`, () => {
      throw new HubError('forbidden', 403);
    });
    w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => ({
      repos: Object.entries(repos).map(([repo, reader]) => ({ repo, read_error: null, reader })),
    }));
    for (const repo of ['c/d', 'e/f', 'g/h', 'i/j'])
      w.client.on(`GET /v1/orgs/${w.org}/pulls/${repo}/1`, () => row(repo, 1));
    for (const repo of ['k/l', 'm/n'])
      w.client.on(`GET /v1/orgs/${w.org}/pulls/${repo}/1`, () => {
        throw new HubError('not_found', 404);
      });
    const refs = Object.keys(repos).map((repo) => ({ repo, number: 1 }));
    const states = await readStatuses(w.context, target(w), refs);
    const reader = (key: string) => (states.get(key) as PullState).reader;
    expect(reader('a/b#1')).toEqual({ state: 'throttled', reset_at: reset });
    expect(reader('c/d#1')).toEqual({ state: 'throttled', reset_at: null });
    expect(reader('e/f#1')).toEqual({ state: 'not_configured' });
    // a reader that reads, or one of another form, adds nothing
    expect(states.get('g/h#1')).not.toHaveProperty('reader');
    expect(states.get('i/j#1')).not.toHaveProperty('reader');
    expect(states.get('k/l#1')).toBe('no_row_throttled');
    expect(states.get('m/n#1')).toBe('no_row_not_configured');
    // a refusal of the hub itself stays what it is
    expect(states.get('o/p#1')).toBe('forbidden');
  });

  it('fails the whole batch when the summary is refused or of another form', async () => {
    const { w } = await world();
    const refs = [{ repo: 'a/b', number: 1 }];
    w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(readStatuses(w.context, target(w), refs)).rejects.toMatchObject({ code: 'forbidden' });
    w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => ({ repos: 'x' }));
    await expect(readStatuses(w.context, target(w), refs)).rejects.toMatchObject({ code: 'response_invalid' });
    w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => 'x');
    await expect(readStatuses(w.context, target(w), refs)).rejects.toMatchObject({ code: 'response_invalid' });
  });
});

describe('readStatuses of a repository outside the core ones', () => {
  const READ_AT = '2026-12-15T10:05:00.000Z';
  /** A row of `GET /v1/orgs/{org}/pulls/states`. */
  const shown = (repo: string, number: number, extra: Record<string, unknown> = {}) => ({
    ...row(repo, number),
    ci: 'pass',
    review1: null,
    review2: null,
    read_at: READ_AT,
    task: null,
    task_hidden: false,
    display_only: true,
    ...extra,
  });
  const named = (repo: string, extra: Record<string, unknown> = {}) => ({
    repo,
    reader: 'ok',
    read_error: null,
    read_at: READ_AT,
    ...extra,
  });
  const page = (pulls: unknown[], repos: unknown[], next: string | null = null) => ({
    pulls,
    repos,
    next,
    more: next !== null,
  });
  const path = (w: TaskWorld) => `GET /v1/orgs/${w.org}/pulls/states`;

  it('takes the state from the states route and names no head repository of a pull request it only shows', async () => {
    const { w } = await world();
    w.client.on(path(w), () =>
      page(
        [shown('x/y', 1), shown('x/y', 2, { display_only: false }), shown('x/y', 3, { author: null, read_at: null })],
        [named('x/y')],
      ),
    );
    const refs = [1, 2, 3].map((number) => ({ repo: 'X/Y', number }));
    const states = await readStatuses(w.context, target(w), [...refs, { repo: 'a/b', number: 1 }]);
    expect(states.get('x/y#1')).toMatchObject({ repo: 'X/Y', found: true, mergeable: false, head_repo: null });
    const fixable = (key: string) =>
      canFix(displayOf(refs[0]!, { status: 'ready', state: states.get(key) as PullState, at: 1 }), true);
    expect(fixable('x/y#1')).toBe(false);
    // a core repository the summary does not name keeps what the view knows of it
    expect(states.get('x/y#2')).toMatchObject({ head_repo: 'X/Y' });
    expect(fixable('x/y#2')).toBe(true);
    expect(states.get('x/y#3')).toMatchObject({ found: true });
    expect(states.get('a/b#1')).toMatchObject({ found: true });
    expect(w.client.of(path(w))).toHaveLength(1);
  });

  it('shows no open state of a pull request GitHub never answered for', async () => {
    const { w } = await world();
    const unread = { title: 'Title not read from GitHub yet', base: 'unknown', head: 'unknown', read_at: null };
    w.client.on(path(w), () =>
      page(
        [shown('x/y', 1, unread), shown('x/z', 1, unread), shown('x/y', 2, { read_at: null })],
        [named('x/y'), named('x/z', { reader: 'not_configured' })],
      ),
    );
    const refs = [
      { repo: 'x/y', number: 1 },
      { repo: 'x/z', number: 1 },
      { repo: 'x/y', number: 2 },
    ];
    const states = await readStatuses(w.context, target(w), refs);
    expect(states.get('x/y#1')).toBe('no_row');
    expect(states.get('x/z#1')).toBe('no_row_not_configured');
    expect(states.get('x/y#2')).toMatchObject({ found: true });
  });

  it('shows no open state where the hub cannot read the repository, and names why', async () => {
    // the hub answers such a row as one GitHub never answered for, whatever it read before (`agent_hub.pulls.states`)
    const { w } = await world();
    const unknown = { base: 'unknown', head: 'unknown', read_at: null, mergeable: null, mergeable_current: false };
    const reasons: Record<string, [Record<string, unknown>, string]> = {
      'x/archived': [{ reader: 'failing' }, 'no_row_failing'],
      'x/other': [{ reader: 'not_configured' }, 'no_row_not_configured'],
      'x/absent': [{ read_error: 'not_installed' }, 'read_not_installed'],
      'x/refused': [{ read_error: 'forbidden' }, 'read_forbidden'],
    };
    const repos = Object.keys(reasons);
    w.client.on(path(w), () =>
      page(
        repos.map((repo) => shown(repo, 1, unknown)),
        repos.map((repo) => named(repo, reasons[repo]![0])),
      ),
    );
    const states = await readStatuses(
      w.context,
      target(w),
      repos.map((repo) => ({ repo, number: 1 })),
    );
    expect(Object.fromEntries(states)).toEqual(
      Object.fromEntries(repos.map((repo) => [`${repo}#1`, reasons[repo]![1]])),
    );
  });

  it('does not read the route for core repositories alone', async () => {
    const { w } = await world();
    w.client.on(path(w), () => page([], []));
    await readStatuses(w.context, target(w), [{ repo: 'a/b', number: 1 }]);
    expect(w.client.of(path(w))).toHaveLength(0);
  });

  it('names why a pull request has no state', async () => {
    const { w } = await world();
    w.client.on(path(w), () =>
      page(
        [
          'junk',
          { repo: 5, number: 1 },
          { repo: 'x/y', number: '1' },
          shown('x/other', 1),
          shown('x/form', 1, { state: 'dirty' }),
          shown('x/flag', 1, { display_only: 'yes' }),
          shown('x/late', 1),
          shown('x/broken', 1),
        ],
        [
          'junk',
          { repo: null },
          named('x/read'),
          named('x/unread', { read_at: null }),
          named('x/failing', { reader: 'failing' }),
          named('x/refused', { read_error: 'not_installed' }),
          named('x/late', { reader: 'throttled' }),
          named('x/broken', { reader: 'failing' }),
          named('x/throttled', { reader: 'throttled' }),
          named('x/off', { reader: 'not_configured' }),
          named('x/form'),
          named('x/flag'),
        ],
      ),
    );
    const names = [
      ...['read', 'unread', 'failing', 'refused', 'late', 'broken', 'throttled', 'off', 'form', 'flag'],
      'nowhere',
    ];
    const states = await readStatuses(
      w.context,
      target(w),
      names.map((name) => ({ repo: `x/${name}`, number: 1 })),
    );
    expect(states.get('x/late#1')).toMatchObject({ found: true, reader: { state: 'throttled', reset_at: null } });
    states.delete('x/late#1');
    // a row of a repository whose newest read failed carries that: it is the read before (red before: dropped)
    expect(states.get('x/broken#1')).toMatchObject({ found: true, reader: { state: 'failing' } });
    states.delete('x/broken#1');
    // and a row such a repository lacks has no reader of its own to blame: it may simply be missing
    expect(Object.fromEntries(states)).toEqual({
      'x/read#1': 'not_open',
      'x/unread#1': 'no_row',
      'x/failing#1': 'no_row',
      'x/refused#1': 'read_not_installed',
      'x/throttled#1': 'no_row_throttled',
      'x/off#1': 'no_row_not_configured',
      'x/form#1': 'response_invalid',
      'x/flag#1': 'response_invalid',
      'x/nowhere#1': 'not_kept',
    });
  });

  it('reads on page by page until it found every one, and no page more', async () => {
    const { w } = await world();
    w.client.on(path(w), (_body: unknown, address: string) => {
      const after = new URLSearchParams(address.split('?')[1] ?? '').get('after');
      if (after === null) return page([shown('x/y', 1)], [named('x/y')], 'id 1');
      if (after === 'id 1') return page([shown('x/y', 2)], [], 'id 2');
      return page([shown('x/y', 3)], []);
    });
    const read = (...numbers: number[]) =>
      readStatuses(
        w.context,
        target(w),
        numbers.map((number) => ({ repo: 'x/y', number })),
      );
    expect((await read(1, 2)).get('x/y#2')).toMatchObject({ found: true });
    expect(w.client.of(path(w))).toHaveLength(2);
    // one no page lists is not open, once the last page is read
    expect((await read(4)).get('x/y#4')).toBe('not_open');
    expect(w.client.of(path(w))).toHaveLength(5);
  });

  it('gives up after STATES_PAGES_MAX pages', async () => {
    const { w } = await world();
    w.client.on(path(w), () => page([], [named('x/y')], 'again'));
    const states = await readStatuses(w.context, target(w), [{ repo: 'x/y', number: 1 }]);
    expect(states.get('x/y#1')).toBe('unavailable');
    expect(w.client.of(path(w))).toHaveLength(STATES_PAGES_MAX);
  });

  it('does not take a repository a full list of repositories lacks for one the hub does not keep', async () => {
    // review of #4615: the hub names at most STATES_REPOS_MAX repositories and leaves the last ones by name out, while
    // their pull requests stay on the pages (red before: `not_kept` for both)
    const { w } = await world();
    const full = Array.from({ length: STATES_REPOS_MAX }, (_item, index) => named(`x/r${index}`));
    w.client.on(path(w), (_body: unknown, address: string) =>
      address.includes('after=') ? page([shown('x/zz', 1)], []) : page([shown('x/r0', 1)], full, 'id 1'),
    );
    const refs = [
      { repo: 'x/zz', number: 1 },
      { repo: 'x/zz', number: 2 },
      { repo: 'x/r0', number: 2 },
    ];
    const states = await readStatuses(w.context, target(w), refs);
    const found = states.get('x/zz#1') as PullState;
    expect(found).toMatchObject({ found: true, head_repo: null });
    expect(found.reader ?? null).toBeNull();
    // no page lists it, and the hub's list does not say whether it reads the repository
    expect(states.get('x/zz#2')).toBe('unavailable');
    expect(states.get('x/r0#2')).toBe('not_open');
    // a list below the bound is complete: a repository it lacks is none of the hub's, and no page is read for it
    const { w: small } = await world();
    small.client.on(path(small), () => page([], full.slice(1), 'id 1'));
    expect((await readStatuses(small.context, target(small), [refs[0]!])).get('x/zz#1')).toBe('not_kept');
    expect(small.client.of(path(small))).toHaveLength(1);
  });

  it('fails only its own pull requests when the route fails or answers in another form', async () => {
    for (const [answer, code] of [
      [() => ({ ...page([], []), pulls: 'x' }), 'response_invalid'],
      [() => ({ ...page([], []), repos: 'x' }), 'response_invalid'],
      [() => ({ ...page([], []), more: 1 }), 'response_invalid'],
      [() => ({ ...page([], []), next: 1 }), 'response_invalid'],
      [() => 'x', 'response_invalid'],
      [
        () => {
          throw new HubError('forbidden', 403);
        },
        'forbidden',
      ],
      [
        () => {
          throw new HubError('not_found', 404);
        },
        'not_kept',
      ],
    ] as const) {
      const { w } = await world();
      w.client.on(path(w), answer);
      const states = await readStatuses(w.context, target(w), [
        { repo: 'x/y', number: 1 },
        { repo: 'a/b', number: 1 },
      ]);
      expect(states.get('x/y#1')).toBe(code);
      expect(states.get('a/b#1')).toMatchObject({ found: true });
    }
  });
});

describe('checkPulls', () => {
  it('batches the pull requests of one render into one read and stores their states', async () => {
    const { w, hub } = await world();
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }]);
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 2 }]);
    expect(status(w, 'a/b#1')).toEqual({ status: 'checking' });
    await settled(w, ['a/b#1', 'a/b#2']);
    expect(summaries(w)).toBe(1);
    expect(status(w, 'a/b#2')).toMatchObject({ status: 'ready', state: { mergeable: false } });
    // known states are not read again unless asked
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }]);
    expect(hub.reads).toHaveLength(2);
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }], { force: true });
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }], { force: true });
    await settled(w, ['a/b#1']);
    expect(hub.reads).toHaveLength(3);
  });

  it('splits more than PULLS_MAX into batches', async () => {
    const { w } = await world();
    const refs = Array.from({ length: PULLS_MAX + 1 }, (_, index) => ({ repo: 'a/b', number: index + 1 }));
    checkPulls(w.context, target(w), refs);
    await settled(
      w,
      refs.map((ref) => `a/b#${ref.number}`),
    );
    expect(summaries(w)).toBe(2);
  });

  it('marks every pull request of a failed batch, and each failure of its own', async () => {
    const { w, hub } = await world();
    hub.repos.delete('a/b');
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }]);
    await settled(w, ['a/b#1']);
    expect(status(w, 'a/b#1')).toEqual({ status: 'failed', code: 'not_kept' });
    w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => {
      throw new Error('network');
    });
    checkPulls(
      w.context,
      target(w),
      [
        { repo: 'a/b', number: 1 },
        { repo: 'a/b', number: 2 },
      ],
      { force: true },
    );
    await settled(w, ['a/b#1', 'a/b#2']);
    expect(status(w, 'a/b#2')).toEqual({ status: 'failed', code: 'unavailable' });
  });

  it('reads an unknown mergeable once more after RECHECK_MS, and again only after "Check again"', async () => {
    const { w, hub } = await world(() => ({ mergeable: 'conflict', mergeable_current: false }));
    const { timer, run } = manualTimer();
    const ref = { repo: 'a/b', number: 1 };
    checkPulls(w.context, target(w), [ref], { timer });
    await settled(w, ['a/b#1']);
    expect(status(w, 'a/b#1')).toMatchObject({ status: 'ready', state: { mergeable: null } });
    run(RECHECK_MS);
    await vi.waitFor(() => expect(hub.reads).toHaveLength(2));
    await settled(w, ['a/b#1']);
    run(RECHECK_MS);
    await Promise.resolve();
    expect(hub.reads).toHaveLength(2);
    checkPulls(w.context, target(w), [ref], { timer, force: true });
    await settled(w, ['a/b#1']);
    run(RECHECK_MS);
    await vi.waitFor(() => expect(hub.reads).toHaveLength(4));
  });

  it('reads it once more after RECHECK_MS by itself with the default timer', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] });
    const { w, hub } = await world(() => ({ mergeable: null }));
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }]);
    await settled(w, ['a/b#1']);
    expect(hub.reads).toHaveLength(1);
    vi.advanceTimersByTime(RECHECK_MS);
    await vi.waitFor(() => expect(hub.reads).toHaveLength(2));
  });

  it('writes nothing after a sign-out', async () => {
    const { w: early, hub } = await world();
    checkPulls(early.context, target(early), [{ repo: 'a/b', number: 1 }]);
    early.store.reset();
    await Promise.resolve();
    await Promise.resolve();
    expect(hub.reads).toHaveLength(0);
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/pulls/summary`, () => {
      w.store.reset();
      return { repos: [] };
    });
    checkPulls(w.context, target(w), [{ repo: 'a/b', number: 1 }]);
    await vi.waitFor(() => expect(w.store.getState().pulls.status).toEqual({}));
    // a queue of the old generation stops before its next batch
    const { w: u } = await world();
    checkPulls(u.context, target(u), [{ repo: 'a/b', number: 1 }]);
    checkPulls(u.context, { ...target(u), wg: 'nowhere' }, [{ repo: 'a/b', number: 1 }]);
    u.client.on(`GET /v1/orgs/${u.org}/pulls/summary`, () => {
      u.store.reset();
      return { repos: [] };
    });
    await vi.waitFor(() => expect(u.store.getState().pulls.status).toEqual({}));
    await Promise.resolve();
    expect(u.store.getState().pulls.status).toEqual({});
  });
});

describe('refreshAfterFix', () => {
  it('reads once more when the read head is not the merge commit yet', async () => {
    const { w, hub } = await world();
    const ref = { repo: 'a/b', number: 1 };
    refreshAfterFix(w.context, target(w), ref, 'b'.repeat(40));
    expect(hub.reads).toHaveLength(0);
    checkPulls(w.context, target(w), [ref]);
    await settled(w, ['a/b#1']);
    refreshAfterFix(w.context, target(w), ref, SHA);
    await Promise.resolve();
    expect(hub.reads).toHaveLength(1);
    refreshAfterFix(w.context, target(w), ref, 'b'.repeat(40));
    await vi.waitFor(() => expect(hub.reads).toHaveLength(2));
    await settled(w, ['a/b#1']);
    refreshAfterFix(w.context, target(w), ref, 'b'.repeat(40));
    await Promise.resolve();
    expect(hub.reads).toHaveLength(2);
  });
});

describe('beingChecked', () => {
  it('is an open, unmerged pull request with an unknown mergeable', () => {
    const open = {
      repo: 'a/b',
      number: 1,
      found: true,
      state: 'open',
      merged: false,
      mergeable: null,
    } as unknown as PullState;
    expect(beingChecked(open)).toBe(true);
    expect(beingChecked({ ...open, state: 'closed' } as PullState)).toBe(false);
    expect(beingChecked({ ...open, merged: true } as PullState)).toBe(false);
    expect(beingChecked({ ...open, mergeable: true } as PullState)).toBe(false);
  });
});
