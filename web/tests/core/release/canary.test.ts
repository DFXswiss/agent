// The canary task of a release (ADR-1821 section 13, `core/release/canary.ts`) against the simulated `POST /v1/tasks`:
// the ordinary task with the fixed instruction and the release request; never a second one after a second click, a lost
// answer or a refusal `exists`; a refusal says its reason and the next try is a new task.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { CANARY_BRANCH, CANARY_PROMPT, CanaryFailed, createCanary } from '../../../src/core/release/canary';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../tasks/world';

const REQUEST = 'c'.repeat(64);
type Body = { task_id: string; wg_id: string; events: unknown[] } & Record<string, unknown>;

async function world(answer?: (body: Body, t: TaskWorld) => unknown) {
  const t = await taskWorld();
  const created = (body: Body) => ({
    task: taskRow(t, { task_id: body.task_id }),
    session: sessionRow(t, { task_id: body.task_id }),
    events: [],
  });
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on('POST /v1/tasks', (body) => answer?.(body as Body, t) ?? created(body as Body));
  const input = { org: t.org, wg: t.wg, requestId: REQUEST };
  const bodies = () => t.client.of('POST /v1/tasks').map((call) => call.body as Body);
  return { t, input, bodies, create: () => createCanary(t.context, input) };
}

async function failed(promise: Promise<void>): Promise<[string, string | null]> {
  const caught: unknown = await promise.then(
    () => null,
    (error: unknown) => error,
  );
  expect(caught).toBeInstanceOf(CanaryFailed);
  return [(caught as CanaryFailed).code, (caught as CanaryFailed).reason];
}

describe('createCanary', () => {
  it('creates one ordinary task with the fixed instruction and the release request', async () => {
    const { t, bodies, create } = await world();
    await create();
    expect(bodies()).toHaveLength(1);
    const [body] = bodies();
    // no device, no handling, no capture: the hub refuses those for a canary
    expect(Object.keys(body!).sort()).toEqual(['events', 'release_request', 'task_id', 'wg_id']);
    expect(body).toMatchObject({ wg_id: t.wg, release_request: REQUEST });
    expect(body!.events).toHaveLength(2);
    expect(t.store.getState().tasks.tasks[body!.task_id]).toBeDefined();
    expect(CANARY_BRANCH).toBe('release-canary');
    for (const part of [CANARY_BRANCH, 'DFXswiss/agent', 'empty signed commit', 'Push it', 'verification'])
      expect(CANARY_PROMPT).toContain(part);
  });

  it('joins a creation that runs already', async () => {
    const { bodies, create } = await world();
    await Promise.all([create(), create()]);
    expect(bodies()).toHaveLength(1);
  });

  it('sends the identical task again after a lost answer', async () => {
    let lost = true;
    const { bodies, create } = await world(() => {
      if (!lost) return undefined;
      lost = false;
      throw new HubError('unavailable', 0);
    });
    expect(await failed(create())).toEqual(['unavailable', null]);
    await create();
    expect(bodies()).toHaveLength(2);
    expect(JSON.stringify(bodies()[1])).toBe(JSON.stringify(bodies()[0]));
  });

  it('takes `exists` as created, for example after a reload', async () => {
    const { create } = await world(() => {
      throw new HubError('conflict', 409, { reason: 'exists' });
    });
    await expect(create()).resolves.toBeUndefined();
  });

  it('says the reason of a refusal and tries again with a new task', async () => {
    let refused = true;
    const { bodies, create } = await world(() => {
      if (!refused) return undefined;
      refused = false;
      throw new HubError('forbidden', 403, { reason: 'release_approval_required' });
    });
    expect(await failed(create())).toEqual(['forbidden', 'release_approval_required']);
    await create();
    expect(bodies()[1]!.task_id).not.toBe(bodies()[0]!.task_id);
  });
});
