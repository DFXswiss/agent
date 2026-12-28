// ADR-455 section 4 (links between tasks): the link shape, the side a link reads from its task, the read (an older hub
// without the route is `unsupported`), the request of each choice (the inverse ones swap the tasks), add and remove.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  addLink,
  isTaskLink,
  LINK_CHOICES,
  type LinkChoice,
  linkRequest,
  linkSide,
  loadLinks,
  otherTask,
  removeLink,
  type TaskLink,
} from '../../../src/core/tasks/links';
import { sendErrorCode } from '../../../src/core/tasks/send';
import { T0 } from '../log/world';
import { taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

const LINK: TaskLink = {
  link_id: '0190f000-0000-7000-8000-0000000000e1',
  from_task_id: TASK,
  to_task_id: OTHER,
  kind: 'blocks',
  created_by: null,
  created_at: '2026-11-21T12:00:00.000Z',
  direction: 'out',
};

describe('the link shape', () => {
  it('accepts well-formed links only', () => {
    expect(isTaskLink(LINK)).toBe(true);
    expect(isTaskLink({ ...LINK, created_by: TASK, direction: 'in' })).toBe(true);
    const bad = [
      'x',
      { ...LINK, link_id: 1 },
      { ...LINK, from_task_id: null },
      { ...LINK, to_task_id: 2 },
      { ...LINK, kind: 'parent' },
      { ...LINK, created_by: 3 },
      { ...LINK, created_at: null },
      { ...LINK, direction: 'both' },
    ];
    for (const value of bad) expect(isTaskLink(value)).toBe(false);
  });

  it('names the other task and the side the link is on', () => {
    expect(otherTask(LINK)).toBe(OTHER);
    expect(otherTask({ ...LINK, direction: 'in' })).toBe(TASK);
    expect(linkSide({ kind: 'blocks', direction: 'out' })).toBe('blocks');
    expect(linkSide({ kind: 'relates', direction: 'in' })).toBe('relates');
    expect(linkSide({ kind: 'blocks', direction: 'in' })).toBe('blocked-by');
    expect(linkSide({ kind: 'duplicates', direction: 'in' })).toBe('duplicated-by');
  });
});

describe('loadLinks', () => {
  it("reads one page of the links of a task with the hub's total and leaves malformed ones out", async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({
      links: [LINK, { link_id: 'x' }],
      next_before: 'c1',
      total: 250,
    }));
    expect(await loadLinks(t.context, TASK, 10)).toEqual({ supported: true, links: [LINK], next: 'c1', total: 250 });
    await loadLinks(t.context, TASK, 100, 'c1');
    expect(t.client.of(`GET /v1/tasks/${TASK}/links`).map((call) => call.target.split('?')[1])).toEqual([
      'limit=10',
      'limit=100&before=c1',
    ]);
  });

  it('names no total and no further page where the hub names none', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [LINK] }));
    expect(await loadLinks(t.context, TASK, 10)).toEqual({ supported: true, links: [LINK], next: null, total: null });
  });

  it('lists the links newest first, also when an older hub answers another order', async () => {
    const t = await taskWorld();
    const at = (link_id: string, created_at: string): TaskLink => ({ ...LINK, link_id, created_at });
    const [old, newer, same, newest] = [
      at('0190f000-0000-7000-8000-0000000000e1', '2026-11-01T10:00:00.000Z'),
      at('0190f000-0000-7000-8000-0000000000e2', '2026-11-02T10:00:00.000Z'),
      at('0190f000-0000-7000-8000-0000000000e3', '2026-11-02T10:00:00.000Z'),
      at('0190f000-0000-7000-8000-0000000000e4', '2026-11-03T10:00:00.000Z'),
    ];
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [old, newer, newest, same] }));
    const read = await loadLinks(t.context, TASK, 10);
    expect(read.supported && read.links.map((link) => link.link_id)).toEqual(
      [newest, same, newer, old].map((link) => link.link_id),
    );
  });

  it('is unsupported on an older hub and fails on other errors and malformed bodies', async () => {
    const t = await taskWorld();
    // a 404 of the route while the task itself still reads: a hub without the route
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: {}, sessions: [] }));
    expect(await loadLinks(t.context, TASK, 10)).toEqual({ supported: false });
    // a task that no longer reads (deleted meanwhile): its 404 stays `not_found`, never "unsupported"
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      throw new HubError('not_found', 404);
    });
    expect(await rejects(loadLinks(t.context, TASK, 10))).toBe('not_found');
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await rejects(loadLinks(t.context, TASK, 10))).toBe('forbidden');
    for (const bad of ['x', { links: 'x' }]) {
      t.client.on(`GET /v1/tasks/${TASK}/links`, () => bad);
      expect(await rejects(loadLinks(t.context, TASK, 10))).toBe('unavailable');
    }
  });
});

describe('linkRequest', () => {
  it('builds the request of each choice on the task itself; the inverse choices are sent with direction in', () => {
    const sides = LINK_CHOICES.map((choice) => {
      const request = linkRequest(T0, TASK, OTHER, choice);
      expect(request.body.link_id).toMatch(/^[0-9a-f-]{36}$/);
      return [request.from, request.body.to_task_id, request.body.kind, request.body.direction];
    });
    expect(sides).toEqual([
      [TASK, OTHER, 'relates', undefined],
      [TASK, OTHER, 'blocks', undefined],
      [TASK, OTHER, 'blocks', 'in'],
      [TASK, OTHER, 'duplicates', undefined],
      [TASK, OTHER, 'duplicates', 'in'],
    ]);
    expect(Object.keys(linkRequest(T0, TASK, OTHER, 'blocks').body)).not.toContain('direction');
  });

  it('refuses a link to the task itself and an unknown choice', () => {
    expect(() => linkRequest(T0, TASK, TASK, 'relates')).toThrow('request_invalid');
    expect(() => linkRequest(T0, TASK, OTHER, 'parent' as LinkChoice)).toThrow('request_invalid');
  });
});

describe('addLink and removeLink', () => {
  it('sends the prepared link and checks the answer', async () => {
    const t = await taskWorld();
    const request = linkRequest(T0, TASK, OTHER, 'blocked-by');
    t.client.on(`POST /v1/tasks/${TASK}/links`, (body) => ({ link: { ...LINK, ...(body as object) } }));
    await addLink(t.context, request);
    expect(t.client.of(`POST /v1/tasks/${TASK}/links`)[0]!.body).toBe(request.body);
    for (const bad of ['x', { link: 'x' }, { link: { ...LINK, link_id: 'another' } }]) {
      t.client.on(`POST /v1/tasks/${TASK}/links`, () => bad);
      expect(await rejects(addLink(t.context, request))).toBe('unavailable');
    }
  });

  it('names the bound of links per task and passes every other refusal on', async () => {
    const t = await taskWorld();
    const request = linkRequest(T0, TASK, OTHER, 'relates');
    const refuse = (error: HubError) =>
      t.client.on(`POST /v1/tasks/${TASK}/links`, () => {
        throw error;
      });
    refuse(new HubError('quota_exceeded', 413, { quota: { scope: 'task', limit: 1000 } }));
    expect(await rejects(addLink(t.context, request))).toBe('link_quota');
    // another quota, a quota without a scope, a detail without a quota: the hub's code as it is
    for (const detail of [{ quota: { scope: 'org' } }, { quota: 'x' }, 'x', null]) {
      refuse(new HubError('quota_exceeded', 413, detail));
      expect(await rejects(addLink(t.context, request))).toBe('quota_exceeded');
    }
    // the reverse pair of a relates link (or the same pair and kind) under another ID
    refuse(new HubError('conflict', 409));
    expect(await rejects(addLink(t.context, request))).toBe('conflict');
  });

  it('removes a link by its ID', async () => {
    const t = await taskWorld();
    t.client.on(`DELETE /v1/tasks/${TASK}/links/a%2Fb`, () => ({}));
    await removeLink(t.context, TASK, 'a/b');
    expect(t.client.calls.map((call) => `${call.method} ${call.target}`)).toEqual([
      `DELETE /v1/tasks/${TASK}/links/a%2Fb`,
    ]);
  });
});
