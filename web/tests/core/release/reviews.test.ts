// The reviews of a release as the hub states them (`core/release/reviews.ts`): the strict read of the answer, and the
// link to the report from the sealed text of the release record - only a GitHub address, only what every candidate says,
// and nothing without access.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { OPERATION_PARAMS } from '../../../src/core/records/sealed';
import {
  loadFurther,
  loadRelease,
  loadReport,
  NO_RELEASE,
  type ReleaseReviews,
  reportOf,
} from '../../../src/core/release/reviews';
import { putEvents } from '../../../src/core/store/slices/events';
import {
  AT,
  eventsRoute,
  findingsAnswer,
  HEAD,
  NO_EVENTS,
  NUMBER,
  OLD,
  otherRecord,
  putVerified,
  R1,
  REPO,
  SESSION,
  TASK,
  TASK2,
} from '../records/fixtures';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { answer, MINE, mine, OUTDATED, review } from './reviews-hub';

const REF = { repo: REPO, number: NUMBER };
const REPORT = 'https://github.com/example-org/reports/blob/main/2026/report.md';

const rejected = (promise: Promise<unknown>): Promise<unknown> =>
  promise.then(
    () => null,
    (error: unknown) => (error as HubError).code,
  );

describe('loadRelease', () => {
  /** The answer `given` for the one organization of the world, through the core. */
  const load = async (t: TaskWorld, given: unknown) => {
    t.client.on(MINE, () => mine([[t.org, given as ReleaseReviews]]));
    return (await loadRelease(t.context, REF)).reviews.rows;
  };

  it('reads both reviews of the pull request, always in the same order, and the workgroups of the grants', async () => {
    const t = await taskWorld();
    const given = answer(t.wg, {}, { state: 'passed', findings: 0, at: AT, head_sha: HEAD, record_id: R1 }, OUTDATED);
    t.client.on(MINE, () => mine([[t.org, { ...given, reviews: [...given.reviews].reverse() }]]));
    expect(await loadRelease(t.context, REF)).toEqual({
      reviews: { rows: [{ org_id: t.org, ...given }], nextBefore: null, truncated: false, total: 1 },
      places: { rows: [{ org: t.org, wg: t.wg }], nextBefore: null, truncated: false, total: 1 },
    });
    expect(t.client.calls.map(({ target }) => target)).toEqual([
      `/v1/me/release-reviews?repo=DFXswiss%2Fagent&number=${NUMBER}&limit=10`,
    ]);
  });

  it('takes a total the hub counts anew as none', async () => {
    const t = await taskWorld();
    t.client.on(MINE, () => ({ ...mine([[t.org, answer(t.wg)]]), reviews_total: null, places_total: null }));
    const { reviews, places } = await loadRelease(t.context, REF);
    expect([reviews.rows.length, reviews.total, places.rows.length, places.total]).toEqual([1, null, 1, null]);
  });

  it('answers two empty lists for a pull request that is no release, and hands every failure on', async () => {
    const t = await taskWorld();
    t.client.on(MINE, () => mine([]));
    expect(await loadRelease(t.context, REF)).toEqual(NO_RELEASE);
    t.client.on(MINE, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejected(loadRelease(t.context, REF))).toBe('unavailable');
  });

  it('reads the further pages of one list alone, each row once and none past the end', async () => {
    const t = await taskWorld();
    const ids = Array.from({ length: 25 }, (_, n) => `0190f000-0000-7000-8000-00000000f${100 + n}`);
    const entries = ids.map((org) => [org, answer(t.wg)] as const);
    t.client.on(MINE, (_body, target) => mine(entries, target));
    const first = await loadRelease(t.context, REF);
    expect([first.reviews.rows.length, first.reviews.total, first.places.rows.length]).toEqual([10, 25, 10]);
    const second = await loadFurther(t.context, REF, first, 'places');
    expect(second.reviews).toBe(first.reviews);
    expect(second.places.rows.map(({ org }) => org)).toEqual(ids.slice(0, 20));
    const whole = await loadRelease(t.context, REF, 'reviews', 9);
    expect(whole.reviews.rows.map(({ org_id }) => org_id)).toEqual(ids);
    expect(whole.reviews.nextBefore).toBeNull();
    expect(whole.places.rows).toHaveLength(10);
    const calls = t.client.calls.length;
    expect(await loadFurther(t.context, REF, whole, 'reviews')).toBe(whole);
    expect(t.client.calls).toHaveLength(calls);
  });

  it('takes every value the hub may give', async () => {
    const t = await taskWorld();
    const good = [
      answer(t.wg, { open: false, base_sha: null, start_in: [] }),
      answer(t.wg, {}, { state: 'running', task: { id: TASK, wg_id: t.wg }, at: AT }),
      answer(t.wg, {}, { state: 'passed', findings: null }),
      answer(t.wg, {}, { state: 'failed', findings: 1000 }),
      answer(t.wg, {}, { from_sha: OLD, builds_on: { task_id: TASK, head_sha: OLD } }),
      // a person who may not start and does not read the earlier run's workgroup gets no task of it
      answer(t.wg, { start_in: [] }, { from_sha: OLD, builds_on: { task_id: null, head_sha: OLD } }),
    ];
    for (const given of good) {
      expect(await load(t, given)).toEqual([{ org_id: t.org, ...given }]);
    }
  });

  it('refuses an answer of another form as a whole', async () => {
    const t = await taskWorld();
    const base = answer(t.wg);
    const one = (changes: Record<string, unknown>) => ({
      ...base,
      reviews: [{ ...review('release_review'), ...changes }, review('security_review')],
    });
    const bad: unknown[] = [
      { ...base, org_id: 'org' },
      { ...base, repo: 1 },
      { ...base, repo: 'dfxswiss/other' },
      { ...base, number: NUMBER + 1 },
      { ...base, open: 'yes' },
      { ...base, head_sha: 'abc' },
      { ...base, base_sha: undefined },
      { ...base, start_in: null },
      { ...base, start_in: ['default'] },
      { ...base, reviews: null },
      { ...base, reviews: [review('release_review')] },
      { ...base, reviews: [review('release_review'), review('release_review')] },
      { ...base, reviews: [null, review('security_review')] },
      one({ type: 'other' }),
      one({ state: 'done' }),
      one({ can_start: 1 }),
      one({ findings: -1 }),
      one({ findings: 1001 }),
      one({ findings: 1.5 }),
      one({ at: 'yesterday' }),
      one({ head_sha: 'HEAD' }),
      one({ task: { id: TASK } }),
      one({ task: 'task' }),
      one({ record_id: 7 }),
      one({ from_sha: '' }),
      one({ builds_on: { task_id: TASK } }),
      one({ builds_on: TASK }),
      one({ builds_on: { task_id: 'task', head_sha: OLD } }),
      one({ state: 'failed', findings: null }),
      one({ state: 'passed', findings: 2 }),
      one({ state: 'outdated', head_sha: null }),
    ];
    for (const given of bad) {
      t.client.on(MINE, () => ({ ...mine([]), reviews: [{ org_id: t.org, ...(given as object) }] }));
      expect([given, await rejected(loadRelease(t.context, REF))]).toEqual([given, 'unavailable']);
    }
    const whole = mine([[t.org, base]]);
    const badPages: unknown[] = [
      null,
      [],
      { ...whole, reviews: null },
      { ...whole, reviews: [null] },
      { ...whole, reviews_total: undefined },
      { ...whole, reviews_next_before: 7 },
      { ...whole, places: [{ org_id: t.org }] },
      { ...whole, places: [null] },
      { ...whole, places_total: -1 },
      { ...whole, places_next_before: undefined },
    ];
    for (const given of badPages) {
      t.client.on(MINE, () => given);
      expect([given, await rejected(loadRelease(t.context, REF))]).toEqual([given, 'unavailable']);
    }
  });
});

describe('reportOf', () => {
  it('takes the one GitHub address of the line `Report:`', () => {
    expect(reportOf([`Passed.\n\nReport: ${REPORT}\n`])).toBe(REPORT);
    expect(reportOf([`Passed.\r\nReport: ${REPORT}\r\nMore.`])).toBe(REPORT);
    // the comment of a refused try says the same
    expect(reportOf([`Report: ${REPORT}`, `Report: ${REPORT}`])).toBe(REPORT);
  });

  it('names no report without the line, with a foreign address, or with different ones', () => {
    const none = [
      [],
      ['Passed.'],
      [`The report: ${REPORT}`],
      [`- Report: ${REPORT}`],
      ['Report: http://github.com/a/b'],
      ['Report: https://github.com.example.org/a/b'],
      ['Report: https://github.com@example.org/a'],
      ['Report: https://example.org/https://github.com/a'],
      ['Report: https://github.com/\\\\example.org/../..//', 'Report: https://github.com/a'],
      ['Report: javascript:alert(1)'],
      [`Report: ${REPORT}`, `Report: ${REPORT}2`],
    ];
    for (const texts of none) expect([texts, reportOf(texts)]).toEqual([texts, null]);
  });
});

describe('loadReport', () => {
  const FACTS = { type: 'security_review', outcome: 'fail', findings: 2 };
  const record = (changes: Record<string, unknown> = {}) =>
    otherRecord(R1, 'release', { release: { ...FACTS, base: 'main' }, ...changes });

  /** The sealed parameters of the `github.comment` that gave the record, with `changes` of its parameters. */
  const comment = (t: TaskWorld, changes: Record<string, unknown> = {}, header: Record<string, unknown> = {}) =>
    putVerified(
      t,
      OPERATION_PARAMS,
      { session: SESSION, task: TASK, ...header },
      {
        type: 'github.comment',
        params: {
          repo: REPO,
          number: NUMBER,
          body: `Not passed.\n\nReport: ${REPORT}`,
          release_record: { ...FACTS, head_sha: HEAD },
          ...changes,
        },
      },
    );

  async function world(given: unknown = record()) {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/records/${R1}/findings`, () => findingsAnswer(given as never, []));
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    const input = review('security_review', { record_id: R1, task: { id: TASK, wg_id: t.wg } });
    return { t, input, load: (changes = {}) => loadReport(t.context, t.org, REF, { ...input, ...changes }) };
  }

  it("opens the record's comment among the events of its session", async () => {
    const { t, load } = await world();
    comment(t);
    // other comments and operations of the session, and another session's comment, are not the record's
    const other = `Report: ${REPORT}2`;
    comment(t, { body: other, release_record: undefined });
    comment(t, { body: other, repo: 'dfxswiss/other' });
    comment(t, { body: other, repo: 7 });
    comment(t, { body: other, number: 1 });
    comment(t, { body: 7 });
    for (const facts of [{ head_sha: OLD }, { type: 'release_review' }, { outcome: 'pass' }, { findings: 3 }])
      comment(t, { body: other, release_record: { ...FACTS, head_sha: HEAD, ...facts } });
    comment(t, { body: other }, { session: TASK2 });
    putVerified(t, OPERATION_PARAMS, { session: SESSION, task: TASK }, { type: 'github.comment', params: null });
    putVerified(t, OPERATION_PARAMS, { session: SESSION, task: TASK }, { type: 'review.verdict', params: {} });
    putVerified(t, OPERATION_PARAMS, { session: SESSION, task: TASK }, null);
    expect(await load()).toBe(REPORT);
  });

  it('opens the report of another release pull request of the same head, whose result the hub names', async () => {
    const { t, load } = await world(record({ number: 1 }));
    comment(t, { body: `Report: ${REPORT}2` });
    comment(t, { number: 1 });
    expect(await load()).toBe(REPORT);
  });

  it('asks nothing without a record or its task', async () => {
    const { t, load } = await world();
    expect(await load({ record_id: null })).toBeNull();
    expect(await load({ task: null })).toBeNull();
    expect(t.client.calls).toEqual([]);
  });

  it('reads no text of a record that is not of this review', async () => {
    const others = [
      record({ release: { ...FACTS, type: 'release_review', base: 'main' } }),
      record({ release: undefined }),
      record({ task_id: TASK2 }),
    ];
    for (const given of others) {
      const { t, load } = await world(given);
      comment(t);
      expect(await load()).toBeNull();
      expect(t.client.of(eventsRoute(t.wg))).toHaveLength(0);
    }
  });

  it('names no report without a session, without access, after an incomplete read or beside an unopened event', async () => {
    const without = await world(record({ session_id: null }));
    comment(without.t);
    expect(await without.load()).toBeNull();

    const { t, load } = await world();
    const entry = comment(t);
    t.client.on(eventsRoute(t.wg), () => {
      throw new HubError('forbidden', 403);
    });
    expect(await load()).toBeNull();
    t.client.on(eventsRoute(t.wg), () => ({ ...NO_EVENTS, next_before: 5 }));
    expect(await load()).toBeNull();
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    expect(await load()).toBe(REPORT);
    putEvents(t.store, t.wg, [
      { ...entry, scopeSeq: entry.scopeSeq + 1000, status: 'locked', header: null, body: null },
    ]);
    expect(await load()).toBeNull();
  });
});
