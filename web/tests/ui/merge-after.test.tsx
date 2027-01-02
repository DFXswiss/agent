// U-WEB-ui-merge-after (ADR-1153, amendment of 2026-12-30): the card "Merge after Review 1" of a pull request and of a
// task in jsdom against the core task world and a fake hub - what holds with its level, who released it and when, an
// admin's release and take back, no button for a member, a refused change, no card for a pull request that takes no
// release or that the hub does not keep, a failed read with "Try again", another person's change shown by the live
// frame `pulls` and after a reconnect, never hidden by a late answer of the own change; the core reads refuse an answer outside the contract.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { loadPullRelease, loadTaskRelease } from '../../src/core/merges/mergeAfter';
import { HubError } from '../../src/core/net/signedFetch';
import type { DeepLinkFound } from '../../src/core/pulls/deeplink';
import { frames } from '../../src/core/store/slices/repos';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { PullMergeAfter, TaskMergeAfter } from '../../src/ui/merges/MergeAfter';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const PULL = { repo: 'example-org/agent', number: 7 };
const TASK = '0190f000-0000-7000-8000-000000000001';
const AT = '2026-12-30T12:00:00.000Z';
const NONE = { merge_after: 'inherit', set_by: null, set_at: null };
const ANSWER = { ...PULL, base: 'develop', ...NONE, task: null, level: null, releasable: true };

interface Options {
  readonly member?: boolean;
  readonly locale?: 'en' | 'de';
  readonly read?: () => unknown;
  readonly save?: (body: unknown) => unknown;
  /** Whether the lookup found the pull request in the organization. */
  readonly named?: boolean;
}

/** The released answer for `PUT` as the hub gives it: the person of the test set it. */
const saved = (answer: object, by: string) => (body: unknown) => {
  const { merge_after: after } = body as { merge_after: string };
  const level = 'level' in answer ? { level: after === 'review1' ? 'pull' : null } : {};
  return { ...answer, merge_after: after, set_by: by, set_at: AT, ...level };
};

async function pullCard(options: Options = {}) {
  const t = await taskWorld({ member: options.member ?? false });
  const path = `/v1/orgs/${t.org}/pulls/example-org/agent/7/merge-release`;
  t.client.on(`GET ${path}`, options.read ?? (() => ANSWER));
  t.client.on(`PUT ${path}`, options.save ?? saved(ANSWER, t.me.id));
  const hits = options.named === false ? [] : [{ org: t.org }];
  const found = { hits, tasks: [] } as unknown as DeepLinkFound;
  t.store.update('me', (me) => ({
    ...me,
    profile: { orgs: [{ org_id: t.org, role: 'admin', private: false, default_wg: t.wg }] },
  }));
  mount(t, [{ path: '/', element: <PullMergeAfter pull={PULL} found={found} /> }], '/', options.locale);
  return {
    t,
    reads: () => t.client.of(`GET ${path}`),
    sent: () => t.client.of(`PUT ${path}`).map((call) => call.body),
  };
}

async function taskCard(options: Options = {}) {
  const t = await taskWorld({ member: options.member ?? false });
  const path = `/v1/tasks/${TASK}/merge-release`;
  const answer = { task_id: TASK, ...NONE };
  t.client.on(`GET ${path}`, options.read ?? (() => answer));
  t.client.on(`PUT ${path}`, options.save ?? saved(answer, t.me.id));
  const row = taskRow(t, { task_id: TASK }) as TaskRow;
  mount(t, [{ path: '/', element: <TaskMergeAfter row={row} /> }], '/', options.locale);
  return {
    t,
    reads: () => t.client.of(`GET ${path}`),
    sent: () => t.client.of(`PUT ${path}`).map((call) => call.body),
  };
}

const part = (name: string) => screen.getByTestId(`merge.after.${name}`);

/** Another person releases and takes back: the frame `pulls` of the organization shows the first, a reconnect the
 *  second, and a frame of another organization reads nothing. */
async function live(
  card: typeof pullCard | typeof taskCard,
  none: object,
  given: object,
  waits: string,
  holds: string,
) {
  let answer = none;
  const { t, reads } = await card({ member: true, read: () => answer });
  expect(await screen.findByTestId('merge.after.line')).toHaveTextContent(waits);
  const before = reads().length;
  answer = given;
  act(() => frames.pulls(t.store, { org_id: '0190f000-0000-7000-8000-0000000000ff' }));
  expect(reads()).toHaveLength(before);
  act(() => frames.pulls(t.store, { org_id: t.org }));
  await waitFor(() => expect(part('line')).toHaveTextContent(holds));
  expect(part('at')).toBeInTheDocument();
  expect(reads()).toHaveLength(before + 1);
  answer = none;
  act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
  await waitFor(() => expect(part('line')).toHaveTextContent(waits));
  expect(reads()).toHaveLength(before + 2);
}

/** A live read that fails leaves the shown answer and says so beside it until a read succeeds, by "Try again" or by the
 *  next frame; one the hub answers with `not_found` hides the card. */
async function kept(
  card: typeof pullCard | typeof taskCard,
  none: object,
  given: object,
  waits: string,
  holds: string,
) {
  let read = (): unknown => given;
  const { t } = await card({ read: () => read() });
  const frame = () => act(() => frames.pulls(t.store, { org_id: t.org }));
  const fail = (code: string, status: number) => {
    read = () => {
      throw new HubError(code, status);
    };
    frame();
  };
  expect(await screen.findByTestId('merge.after.line')).toHaveTextContent(holds);
  fail('unavailable', 503);
  expect(await screen.findByTestId('merge.after.unread')).toHaveAttribute('data-code', 'unavailable');
  expect(part('line')).toHaveTextContent(holds);
  expect(part('at')).toBeInTheDocument();
  read = () => given;
  fireEvent.click(part('retry'));
  await waitFor(() => expect(screen.queryByTestId('merge.after.unread')).toBeNull());
  expect(part('line')).toHaveTextContent(holds);
  fail('unavailable', 503);
  await screen.findByTestId('merge.after.unread');
  fireEvent.click(part('take_back')); // the answer of a change is as good as a read
  await waitFor(() => expect(part('line')).toHaveTextContent(waits));
  expect(screen.queryByTestId('merge.after.unread')).toBeNull();
  fail('unavailable', 503);
  await screen.findByTestId('merge.after.unread');
  read = () => given;
  frame();
  await waitFor(() => expect(part('line')).toHaveTextContent(holds));
  expect(screen.queryByTestId('merge.after.unread')).toBeNull();
  fail('not_found', 404);
  await waitFor(() => expect(screen.queryByTestId('merge.after')).toBeNull());
  read = () => none;
  frame();
  expect(await screen.findByTestId('merge.after.line')).toHaveTextContent(waits);
}

/** An answer the test gives when it wants to. */
function later() {
  let give: (answer: object) => void = () => undefined;
  const answer = new Promise<object>((resolve) => {
    give = resolve;
  });
  return { answer, give: (value: object) => act(async () => give(value)) };
}

/** The answers arrive in the reversed order. First: the own release is sent, another admin takes it back, the read of
 *  that frame is answered before the release - the card keeps the newer read, and reads once more. Then: a read that
 *  began before the change is answered after it - the card shows the change and reads what holds. Last: a change no
 *  read overlapped is shown without another read. */
async function reversed(
  card: typeof pullCard | typeof taskCard,
  none: object,
  given: object,
  waits: string,
  holds: string,
) {
  let read = (): unknown => none;
  let save = later();
  const { t, reads } = await card({ read: () => read(), save: () => save.answer });
  const frame = () => act(() => frames.pulls(t.store, { org_id: t.org }));
  const settled = async (text: string, count: number) => {
    await waitFor(() => expect(reads()).toHaveLength(count));
    await act(async () => undefined);
    expect(part('line')).toHaveTextContent(text);
    expect(reads()).toHaveLength(count);
  };
  fireEvent.click(await screen.findByTestId('merge.after.release'));
  const before = reads().length;
  frame();
  await settled(waits, before + 1);
  await save.give(given);
  await settled(waits, before + 2);

  const old = later();
  read = () => old.answer;
  frame();
  await waitFor(() => expect(reads()).toHaveLength(before + 3));
  save = later();
  fireEvent.click(part('release'));
  read = () => given;
  await save.give(given);
  await settled(holds, before + 4);
  await old.give(none);
  await settled(holds, before + 4);

  save = later();
  fireEvent.click(part('take_back'));
  await save.give(none);
  await settled(waits, before + 4);
}

/** The own change is sent, then a newer read is answered with `not_found` and hides the card: the late answer of the
 *  change never brings it back, also while the read it asks for still waits. */
async function gone(card: typeof pullCard | typeof taskCard, none: object, given: object) {
  let read = (): unknown => none;
  const save = later();
  const { t, reads } = await card({ read: () => read(), save: () => save.answer });
  fireEvent.click(await screen.findByTestId('merge.after.release'));
  const before = reads().length;
  read = () => {
    throw new HubError('not_found', 404);
  };
  act(() => frames.pulls(t.store, { org_id: t.org }));
  await waitFor(() => expect(screen.queryByTestId('merge.after')).toBeNull());
  expect(reads()).toHaveLength(before + 1);
  const last = later();
  read = () => last.answer;
  await save.give(given);
  await waitFor(() => expect(reads()).toHaveLength(before + 2));
  expect(screen.queryByTestId('merge.after')).toBeNull();
  await last.give(none); // what the hub holds then is the last word
  expect(await screen.findByTestId('merge.after.line')).toBeInTheDocument();
}

const GIVEN = { merge_after: 'review1', set_by: '0190f000-0000-7000-8000-0000000000aa', set_at: AT };

describe('the release of a pull request', () => {
  it('is set and taken back by an admin, with who set it and when', async () => {
    const { sent } = await pullCard();
    expect(await screen.findByTestId('merge.after.line')).toHaveTextContent('The hub waits for both reviews');
    expect(screen.queryByTestId('merge.after.by')).toBeNull();
    fireEvent.click(await screen.findByTestId('merge.after.release'));
    await waitFor(() => expect(part('line')).toHaveTextContent('This pull request is released'));
    expect(part('by')).toContainElement(part('person'));
    expect(part('at')).toBeInTheDocument();
    fireEvent.click(part('take_back'));
    await waitFor(() => expect(part('line')).toHaveTextContent('The hub waits for both reviews'));
    expect(screen.queryByTestId('merge.after.by')).toBeNull();
    expect(sent()).toEqual([{ merge_after: 'review1' }, { merge_after: 'inherit' }]);
  });

  it('names the level that holds', async () => {
    const task = { task_id: null, set_by: '0190f000-0000-7000-8000-0000000000aa', set_at: AT };
    await pullCard({ read: () => ({ ...ANSWER, level: 'task', task }) });
    expect(await screen.findByTestId('merge.after.line')).toHaveTextContent('Its task is released');
    expect(part('at')).toBeInTheDocument();
    cleanup();
    await pullCard({ read: () => ({ ...ANSWER, level: 'org' }), locale: 'de' });
    expect(await screen.findByTestId('merge.after.line')).toHaveAttribute('data-state', 'org');
    expect(screen.queryByTestId('merge.after.by')).toBeNull();
  });

  it('is only read by a member', async () => {
    await pullCard({ member: true });
    expect(await screen.findByTestId('merge.after.line')).toBeInTheDocument();
    expect(screen.queryByTestId('merge.after.release')).toBeNull();
  });

  it("shows another person's change by the live frame and after a reconnect", async () => {
    const given = { ...ANSWER, ...GIVEN, level: 'pull' };
    await live(pullCard, ANSWER, given, 'The hub waits for both reviews', 'This pull request is released');
  });

  it('keeps the last answer when reading again fails, and says so until a read succeeds', async () => {
    const given = { ...ANSWER, ...GIVEN, level: 'pull' };
    await kept(pullCard, ANSWER, given, 'The hub waits for both reviews', 'This pull request is released');
  });

  it('never hides a newer read behind the late answer of a change', async () => {
    const given = { ...ANSWER, ...GIVEN, level: 'pull' };
    await reversed(pullCard, ANSWER, given, 'The hub waits for both reviews', 'This pull request is released');
  });

  it('takes no late answer of a change for another pull request', async () => {
    const t = await taskWorld();
    const path = (number: number) => `/v1/orgs/${t.org}/pulls/example-org/agent/${number}/merge-release`;
    const save = later();
    t.client.on(`GET ${path(7)}`, () => ANSWER);
    t.client.on(`PUT ${path(7)}`, () => save.answer);
    t.client.on(`GET ${path(8)}`, () => ({ ...ANSWER, number: 8 }));
    const found = { hits: [{ org: t.org }], tasks: [] } as unknown as DeepLinkFound;
    function Page() {
      const [number, setNumber] = useState(7);
      return (
        <>
          <button type="button" data-testid="next" onClick={() => setNumber(8)} />
          <PullMergeAfter pull={{ ...PULL, number }} found={found} />
        </>
      );
    }
    mount(t, [{ path: '/', element: <Page /> }], '/');
    fireEvent.click(await screen.findByTestId('merge.after.release'));
    fireEvent.click(screen.getByTestId('next'));
    await waitFor(() => expect(t.client.of(`GET ${path(8)}`)).toHaveLength(1));
    await save.give({ ...ANSWER, ...GIVEN, level: 'pull' });
    expect(part('line')).toHaveTextContent('The hub waits for both reviews');
    expect(t.client.of(`GET ${path(8)}`)).toHaveLength(1);
  });

  it('names the organization of each card when several keep the pull request, in words while its name is not read', async () => {
    const t = await taskWorld();
    const other = '0190f000-0000-7000-8000-0000000000ff';
    const orgs = [t.org, other];
    for (const org of orgs) {
      t.client.on(`GET /v1/orgs/${org}/pulls/example-org/agent/7/merge-release`, () => ANSWER);
      t.client.on(`GET /v1/scopes/${org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    }
    const found = { hits: orgs.map((org) => ({ org })), tasks: [] } as unknown as DeepLinkFound;
    mount(t, [{ path: '/', element: <PullMergeAfter pull={PULL} found={found} /> }], '/');
    await waitFor(() => expect(screen.getAllByTestId('merge.after.org')).toHaveLength(2));
    expect(screen.getAllByTestId('merge.after.org')[1]).toHaveTextContent('Unnamed organization');
  });

  it('stays hidden once a newer read found none, whatever a late answer of a change says', async () => {
    await gone(pullCard, ANSWER, { ...ANSWER, ...GIVEN, level: 'pull' });
  });

  it.each([
    ['release_base', 'The base or the branch belongs to the release path.'],
    ['pull_unread', 'The hub has not fully read this pull request yet. Try again in a few minutes.'],
  ])('says a change refused for %s and keeps what holds', async (reason, words) => {
    await pullCard({
      save: () => {
        throw new HubError('conflict', 409, { reason });
      },
    });
    fireEvent.click(await screen.findByTestId('merge.after.release'));
    expect(await screen.findByTestId('merge.after.failed')).toHaveTextContent(words);
    expect(part('line')).toHaveTextContent('The hub waits for both reviews');
  });

  it('has no card where none can be released', async () => {
    const { reads } = await pullCard({ read: () => ({ ...ANSWER, base: 'staging', releasable: false }) });
    await waitFor(() => expect(reads()).toHaveLength(1));
    expect(screen.queryByTestId('merge.after')).toBeNull();
    cleanup();
    const unknown = await pullCard({
      read: () => {
        throw new HubError('not_found', 404);
      },
    });
    await waitFor(() => expect(unknown.reads()).toHaveLength(1));
    expect(screen.queryByTestId('merge.after')).toBeNull();
  });

  it('says a failed read of the organization that names the pull request and reads again', async () => {
    let fail = true;
    const read = () => {
      if (fail) throw new HubError('unavailable', 503);
      return ANSWER;
    };
    await pullCard({ read });
    expect(await screen.findByTestId('merge.after.unread')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('merge.after.release')).toBeNull();
    fail = false;
    fireEvent.click(part('retry'));
    expect(await screen.findByTestId('merge.after.line')).toBeInTheDocument();
    cleanup();
    fail = true;
    const other = await pullCard({ read, named: false });
    await waitFor(() => expect(other.reads()).toHaveLength(1));
    expect(screen.queryByTestId('merge.after')).toBeNull();
  });
});

describe('the release of a task', () => {
  it('says a failed first read without a word on what holds, and reads again', async () => {
    let fail = true;
    await taskCard({
      read: () => {
        if (fail) throw new HubError('unavailable', 503);
        return { task_id: TASK, ...NONE };
      },
    });
    expect(await screen.findByTestId('merge.after.unread')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('merge.after.line')).toBeNull();
    fail = false;
    fireEvent.click(part('retry'));
    expect(await screen.findByTestId('merge.after.line')).toBeInTheDocument();
  });

  it('is set and taken back by an admin', async () => {
    const { sent } = await taskCard();
    expect(await screen.findByTestId('merge.after.line')).toHaveTextContent('Not released');
    fireEvent.click(await screen.findByTestId('merge.after.release'));
    await waitFor(() => expect(part('line')).toHaveTextContent('Every pull request of the task is released'));
    expect(part('person')).toBeInTheDocument();
    fireEvent.click(part('take_back'));
    await waitFor(() => expect(part('line')).toHaveTextContent('Not released'));
    expect(sent()).toEqual([{ merge_after: 'review1' }, { merge_after: 'inherit' }]);
  });

  it("shows another person's change by the live frame and after a reconnect", async () => {
    const none = { task_id: TASK, ...NONE };
    await live(taskCard, none, { ...none, ...GIVEN }, 'Not released', 'Every pull request of the task is released');
  });

  it('keeps the last answer when reading again fails, and says so until a read succeeds', async () => {
    const none = { task_id: TASK, ...NONE };
    await kept(taskCard, none, { ...none, ...GIVEN }, 'Not released', 'Every pull request of the task is released');
  });

  it('never hides a newer read behind the late answer of a change', async () => {
    const none = { task_id: TASK, ...NONE };
    await reversed(taskCard, none, { ...none, ...GIVEN }, 'Not released', 'Every pull request of the task is released');
  });

  it('stays hidden once a newer read found none, whatever a late answer of a change says', async () => {
    const none = { task_id: TASK, ...NONE };
    await gone(taskCard, none, { ...none, ...GIVEN });
  });

  it('is only read by a member', async () => {
    await taskCard({ member: true });
    expect(await screen.findByTestId('merge.after.line')).toBeInTheDocument();
    expect(screen.queryByTestId('merge.after.release')).toBeNull();
  });
});

describe('the core reads', () => {
  it('refuse an answer outside the contract', async () => {
    const t = await taskWorld();
    const pull = `GET /v1/orgs/${t.org}/pulls/example-org/agent/7/merge-release`;
    for (const answer of [
      null,
      { ...ANSWER, merge_after: 'both' },
      { ...ANSWER, level: 'wg' },
      { ...ANSWER, releasable: 'yes' },
      { ...ANSWER, set_by: 'u' },
      { ...ANSWER, task: {} },
      { ...ANSWER, task: { task_id: 1, set_by: 'u', set_at: AT } },
    ]) {
      t.client.on(pull, () => answer);
      await expect(loadPullRelease(t.context, t.org, PULL.repo, PULL.number)).rejects.toThrow(HubError);
    }
    for (const answer of [null, { task_id: TASK, ...NONE, merge_after: 'both' }]) {
      t.client.on(`GET /v1/tasks/${TASK}/merge-release`, () => answer);
      await expect(loadTaskRelease(t.context, TASK)).rejects.toThrow(HubError);
    }
  });
});
