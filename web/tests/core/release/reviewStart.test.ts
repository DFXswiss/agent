// The start of a review of a release (`core/release/reviewStart.ts`) against the simulated `POST /v1/tasks`: one ordinary
// task with the fixed order and the hub's own commits; never a second one after a second click, a lost answer or the
// refusal `exists`; a refusal says its reason and the next try is a new task.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { ReleaseReviews } from '../../../src/core/release/reviews';
import { ReviewFailed, startReview, startTarget } from '../../../src/core/release/reviewStart';
import { HEAD, NUMBER, OLD, TASK } from '../records/fixtures';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../tasks/world';
import { answer, BASE } from './reviews-hub';

type Body = { task_id: string; wg_id: string; events: unknown[] } & Record<string, unknown>;

async function world(respond?: (body: Body, t: TaskWorld) => unknown) {
  const t = await taskWorld();
  const created = (body: Body) => ({
    task: taskRow(t, { task_id: body.task_id }),
    session: sessionRow(t, { task_id: body.task_id }),
    events: [],
  });
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on('POST /v1/tasks', (body) => respond?.(body as Body, t) ?? created(body as Body));
  const start = (given: ReleaseReviews = answer(t.wg), at = 1) => {
    const review = given.reviews[at]!;
    return startReview(t.context, { org: t.org, answer: given, review, target: startTarget(given, review)! });
  };
  return { t, start, bodies: () => t.client.of('POST /v1/tasks').map((call) => call.body as Body) };
}

async function failed(promise: Promise<void>): Promise<[string, string | null]> {
  const caught: unknown = await promise.then(
    () => null,
    (error: unknown) => error,
  );
  expect(caught).toBeInstanceOf(ReviewFailed);
  return [(caught as ReviewFailed).code, (caught as ReviewFailed).reason];
}

/** Fails the first `POST` with `error` and lets the hub answer the next ones. */
const once = (error: HubError) => {
  let open = true;
  return () => {
    if (!open) return undefined;
    open = false;
    throw error;
  };
};

describe('startTarget', () => {
  it("takes the hub's first workgroup and commit, and nothing the hub does not offer", async () => {
    const { t } = await world();
    const of = (given: ReleaseReviews) => startTarget(given, given.reviews[0]!);
    expect(of(answer(t.wg, { start_in: [t.wg, TASK] }))).toEqual({ wg: t.wg, baseSha: BASE, buildsOn: null });
    expect(of(answer(t.wg, {}, { can_start: false }))).toBeNull();
    expect(of(answer(t.wg, { start_in: [] }))).toBeNull();
    expect(of(answer(t.wg, { base_sha: null }))).toBeNull();
    expect(of(answer(t.wg, { open: false }))).toBeNull();
    // the earlier run only with its task, which the start names to the hub
    const adds = (task_id: string | null) => of(answer(t.wg, {}, { builds_on: { task_id, head_sha: OLD } }));
    expect(adds(TASK)?.buildsOn).toEqual({ taskId: TASK, headSha: OLD });
    expect(adds(null)).toBeNull();
  });
});

describe('startReview', () => {
  it('creates one ordinary task with the fixed order and the values of the hub', async () => {
    const { t, start, bodies } = await world();
    await start();
    expect(bodies()).toHaveLength(1);
    const [body] = bodies();
    // no `modes`, `todos` or `handling`: the hub refuses them beside `release_review`
    expect(Object.keys(body!).sort()).toEqual(['events', 'release_review', 'task_id', 'wg_id']);
    expect(body!.wg_id).toBe(t.wg);
    expect(body!.release_review).toEqual({
      repo: 'dfxswiss/agent',
      number: NUMBER,
      type: 'security_review',
      head_sha: HEAD,
      base_sha: BASE,
      from_sha: null,
      builds_on: null,
    });
    // the title and the order, sealed
    expect(body!.events).toHaveLength(2);
    expect(JSON.stringify(body!.events)).not.toContain('Do the security review');
    expect(t.store.getState().tasks.tasks[body!.task_id]).toBeDefined();
  });

  it('names the earlier run a review adds to', async () => {
    const { t, start, bodies } = await world();
    const given = answer(t.wg, {}, {}, { from_sha: OLD, builds_on: { task_id: TASK, head_sha: OLD } });
    await start(given);
    expect(bodies()[0]!.release_review).toMatchObject({ from_sha: OLD, builds_on: TASK });
    // the sealed order names it too, so it is longer than the one without an earlier run
    const plain = await world();
    await plain.start();
    const size = (body: Body) => JSON.stringify(body.events[1]).length;
    expect(size(bodies()[0]!)).toBeGreaterThan(size(plain.bodies()[0]!));
  });

  it('joins a start that runs already, and keeps the two reviews apart', async () => {
    const { start, bodies } = await world();
    await Promise.all([start(), start(), start(undefined, 0)]);
    expect(
      bodies()
        .map((body) => (body.release_review as { type: string }).type)
        .sort(),
    ).toEqual(['release_review', 'security_review']);
  });

  it('starts a new task once the one before was created', async () => {
    const { start, bodies } = await world();
    await start();
    await start();
    expect(bodies()[1]!.task_id).not.toBe(bodies()[0]!.task_id);
  });

  it('sends the identical task again after a lost answer', async () => {
    const { t, start, bodies } = await world(once(new HubError('unavailable', 0)));
    expect(await failed(start())).toEqual(['unavailable', null]);
    // also when the hub knows a newer commit of main meanwhile: the first task may exist
    await start(answer(t.wg, { base_sha: OLD }));
    expect(bodies()).toHaveLength(2);
    expect(JSON.stringify(bodies()[1])).toBe(JSON.stringify(bodies()[0]));
  });

  it('starts a new task when the hub names the one of the lost answer, for example after it was aborted', async () => {
    const { t, start, bodies } = await world(once(new HubError('unavailable', 0)));
    await failed(start());
    const task = { id: bodies()[0]!.task_id, wg_id: t.wg };
    await start(answer(t.wg, {}, {}, { state: 'unfinished', task }));
    expect(bodies()[1]!.task_id).not.toBe(task.id);
  });

  it('takes `exists` as started: another person was faster', async () => {
    const { start } = await world(() => {
      throw new HubError('conflict', 409, { reason: 'exists' });
    });
    await expect(start()).resolves.toBeUndefined();
  });

  it('says the reason of a refusal and tries again with a new task', async () => {
    const refusals: [HubError, [string, string | null]][] = [
      [new HubError('forbidden', 403, { reason: 'no_grant' }), ['forbidden', 'no_grant']],
      [new HubError('conflict', 409, { reason: 'stale_head' }), ['conflict', 'stale_head']],
      [new HubError('conflict', 409, { reason: 'stale_base' }), ['conflict', 'stale_base']],
      [new HubError('conflict', 409, { reason: 'not_open' }), ['conflict', 'not_open']],
      [new HubError('mode_needs_instruction', 403), ['mode_needs_instruction', null]],
    ];
    for (const [error, said] of refusals) {
      const { start, bodies } = await world(once(error));
      expect(await failed(start())).toEqual(said);
      await start();
      expect(bodies()[1]!.task_id).not.toBe(bodies()[0]!.task_id);
    }
  });

  it('sends nothing for a workgroup the person cannot write', async () => {
    const { t, start, bodies } = await world();
    expect(await failed(start(answer(t.wg, { start_in: [TASK] })))).toEqual(['forbidden', null]);
    expect(bodies()).toEqual([]);
  });

  it('forgets a kept task with the sign-in', async () => {
    const { t, start, bodies } = await world(once(new HubError('unavailable', 0)));
    await failed(start());
    t.store.reset();
    // nobody is signed in: a kept task would be sent without asking who starts it
    expect(await failed(start())).toEqual(['unauthorized', null]);
    expect(bodies()).toHaveLength(1);
  });
});
