// U-WEB-ui-merge-after (ADR-1153, amendment of 2026-12-30): the card "Merge after Review 1" of a pull request and of a
// task in jsdom against the core task world and a fake hub - what holds with its level, who released it and when, an
// admin's release and take back, no button for a member, a refused change, no card for a pull request that takes no
// release or that the hub does not keep, a failed read with "Try again"; the core reads refuse an answer outside the
// contract.
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { loadPullRelease, loadTaskRelease } from '../../src/core/merges/mergeAfter';
import { HubError } from '../../src/core/net/signedFetch';
import type { DeepLinkFound } from '../../src/core/pulls/deeplink';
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
  return { t, sent: () => t.client.of(`PUT ${path}`).map((call) => call.body) };
}

const part = (name: string) => screen.getByTestId(`merge.after.${name}`);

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

  it('says a refused change and keeps what holds', async () => {
    await pullCard({
      save: () => {
        throw new HubError('conflict', 409, { reason: 'release_base' });
      },
    });
    fireEvent.click(await screen.findByTestId('merge.after.release'));
    expect(await screen.findByTestId('merge.after.failed')).toBeInTheDocument();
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
