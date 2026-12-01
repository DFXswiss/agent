// Text messages to a local session (ADR-308 sections 6 and 8, KONZEPT E-46): who may write, what can be sent and the
// sealed `session.input` event.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { openEvent } from '../../../src/core/crypto/event';
import { INPUT_MAX, inputSendable, localSession, sendInput } from '../../../src/core/sessions/input';
import type { SessionEntry } from '../../../src/core/store/slices/tasks';
import { workgroupKey } from '../../../src/core/tasks/send';
import { taskWorld } from '../tasks/world';

const SESSION = '0190f000-0000-7000-8000-0000000000a1';
const TASK = '0190f000-0000-7000-8000-000000000001';
const ME = '0190f000-0000-7000-8000-0000000000e1';

const entry = (row: Record<string, unknown>): SessionEntry =>
  ({ row: { state: 'working', ...row }, transitions: [], estimatedAt: null }) as unknown as SessionEntry;

describe('inputSendable', () => {
  it('takes text that is not blank and not longer than the limit', () => {
    expect(inputSendable('Run the tests again.')).toBe(true);
    expect(inputSendable('x'.repeat(INPUT_MAX))).toBe(true);
    expect(inputSendable('')).toBe(false);
    expect(inputSendable(' \n ')).toBe(false);
    expect(inputSendable('x'.repeat(INPUT_MAX + 1))).toBe(false);
  });
});

describe('localSession', () => {
  it('tells a local session, whether it lives and whether the user may write', () => {
    expect(localSession(null, ME)).toEqual({ local: false, live: false, typing: false });
    expect(localSession(entry({ triggered_by: ME }), ME)).toEqual({ local: false, live: false, typing: false });
    expect(localSession(entry({ local_session: true, triggered_by: ME }), ME)).toEqual({
      local: true,
      live: true,
      typing: true,
    });
    expect(localSession(entry({ local_session: true, triggered_by: 'other' }), ME)).toEqual({
      local: true,
      live: true,
      typing: false,
    });
    expect(localSession(entry({ local_session: true, triggered_by: ME }), null)).toEqual({
      local: true,
      live: true,
      typing: false,
    });
    for (const state of ['stopped', 'failed']) {
      expect(localSession(entry({ local_session: true, triggered_by: ME, state }), ME)).toEqual({
        local: true,
        live: false,
        typing: false,
      });
    }
  });
});

describe('sendInput', () => {
  it("seals the text as the user's session.input event of the session and posts it", async () => {
    const t = await taskWorld();
    const posted: unknown[] = [];
    t.client.on(`POST /v1/sessions/${SESSION}/input`, (body) => {
      posted.push(body);
      return { scope_seq: 4 };
    });
    await sendInput(t.context, { org_id: t.org, wg_id: t.wg, task_id: TASK }, SESSION, 'Run the tests again.');
    expect(posted).toHaveLength(1);
    const event = (posted[0] as { event: { header: Record<string, unknown> } }).event;
    expect(event.header).toMatchObject({
      kind: 'session.input',
      scope: 'wg',
      scope_id: t.wg,
      wg: t.wg,
      task: TASK,
      session: SESSION,
      ref: '',
      author: t.me.id,
    });
    const [, key] = await workgroupKey(t.context, t.org, t.wg);
    const plain = await openEvent(key, event, b64uDecode(t.me.identity.public().sig));
    expect(JSON.parse(new TextDecoder().decode(plain))).toEqual({ text: 'Run the tests again.' });
  });
});
