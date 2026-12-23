// The records of a pull request on its page in jsdom (docs/platform/pull-request-records.md, "The page";
// `ui/records/PullRecords.tsx`) against a scripted hub in the contract's shapes: the routes of the records and the
// extension of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` are built by sibling pull requests, so these tests
// hold the page to the shapes of "Shapes". With `pull_records` and `task_todos` off nothing is rendered or read (the
// page's own tests, `github-pull.test.tsx`, run with both off and stay as they were). On: the stored decision only once
// the answer carries one, worded "the pull request's own rules pass" and never "can merge"; the reviews of the head with
// models, passes and counts, the findings on request with merge blockers first; the tasks with their to-dos and those
// the pull request left marked; the other records of the head; the earlier heads folded and paged; and a new record as
// a line that offers to show it without moving the page.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { PullRef } from '../../src/core/pulls/address';
import type { DeepLinkHit } from '../../src/core/pulls/deeplink';
import { pullPath } from '../../src/core/records/api';
import { TASK_TODO } from '../../src/core/records/sealed';
import { FRESH_MS, PullRecords } from '../../src/ui/records/PullRecords';
import {
  HEAD,
  NUMBER,
  OLD,
  otherRecord,
  pullAnswer,
  R1,
  R2,
  R3,
  R4,
  recordText,
  REPO,
  reviewRecord,
  reviewTodo,
  sealed,
  TASK,
  TODO1,
  TODO2,
  todoRow,
} from '../core/records/fixtures';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const PULL: PullRef = { repo: REPO, number: NUMBER };

function features(t: TaskWorld, on: Record<string, boolean>) {
  act(() => t.store.update('config', (config) => ({ ...config, config: { ...config.config, features: on } as never })));
}

/** A verified link of the pull request to the task in the default workgroup (the fields the section reads). */
const hit = (t: TaskWorld, writer = true): DeepLinkHit =>
  ({ org: t.org, link: { taskId: TASK, wg: t.wg }, writer }) as unknown as DeepLinkHit;

function show(t: TaskWorld, hits: readonly DeepLinkHit[] = [hit(t)]) {
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  mount(t, [{ path: '/', element: <PullRecords pull={PULL} hits={hits} /> }], '/');
}

const PULL_ROUTE = (t: TaskWorld) => `GET ${pullPath(t.org, PULL)}`;
const FINDINGS = (t: TaskWorld, record: string) => `GET ${pullPath(t.org, PULL)}/records/${record}/findings`;

/** The head with Review 1 (one blocker, one to-do, one hint) and a local CI report, their texts sealed. */
async function head(t: TaskWorld, extra: Record<string, unknown> = {}) {
  const texts = {
    [R1]: await recordText(t, R1, 'One blocker remains', [
      { position: 1, file: 'web/a.ts', line: 7, text: 'A hint' },
      { position: 2, file: 'web/b.ts', line: null, text: 'A test is missing' },
      { position: 3, file: 'src/c.py', line: 12, text: 'The route answers 500' },
    ]),
  };
  return pullAnswer({
    head_records: [reviewRecord(R1, 1, { merge_blocker: 1, task_todo: 1, hint: 1 }), otherRecord(R3, 'local_ci')],
    counts: { open_blockers: 1, todos_left: 1 },
    texts,
    ...extra,
  });
}

describe('the switches', () => {
  it('renders and reads nothing while both are off', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer());
    features(t, { pull_records: false, task_todos: false });
    show(t);
    expect(screen.queryByTestId('records.section')).toBeNull();
    expect(t.client.calls.filter((call) => call.target.includes('/pulls/') || call.target.includes('/todos'))).toEqual(
      [],
    );
  });

  it('shows only the to-dos with task_todos on and pull_records off', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({ todos: [], next_cursor: null }));
    features(t, { task_todos: true });
    show(t);
    expect(await screen.findByTestId('todos.summary')).toBeVisible();
    expect(screen.queryByTestId('records.reviews')).toBeNull();
    expect(t.client.of(PULL_ROUTE(t))).toHaveLength(0);
  });
});

describe('the records of the head', () => {
  it('says nothing of records the hub does not serve, and nothing of a decision it does not store', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer());
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.unserved')).toHaveTextContent(
      'The hub sends no records for this pull request.',
    );
    expect(screen.queryByTestId('records.decision')).toBeNull();
    expect(screen.queryByTestId('records.reviews')).toBeNull();
    expect(document.body.textContent).not.toMatch(/can merge/i);
  });

  it('says that the platform keeps no records of a pull request the hub has no row of', async () => {
    const t = await taskWorld();
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.not_kept')).toBeVisible();
  });

  it('shows the reviews of the head with models, passes and counts, and the findings with merge blockers first', async () => {
    const t = await taskWorld();
    const answer = await head(t);
    t.client.on(PULL_ROUTE(t), () => answer);
    t.client.on(FINDINGS(t, R1), () => ({
      findings: [
        { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null },
        { record_id: R1, position: 2, class: 'task_todo', harm: null, todo_id: TODO2 },
        { record_id: R1, position: 3, class: 'merge_blocker', harm: 'regression', todo_id: null },
      ],
    }));
    features(t, { pull_records: true });
    show(t);
    const review = await screen.findByTestId('records.review');
    expect(review).toHaveAttribute('data-run', '1');
    expect(screen.getByTestId('records.reviews')).toHaveTextContent(`Reviews of the head ${HEAD.slice(0, 12)}`);
    expect(screen.getByTestId('records.counts')).toHaveTextContent('Open merge blockers: 1 · To-dos left: 1');
    expect(within(review).getByTestId('records.review.models')).toHaveTextContent('Models: model-a, model-b');
    expect(within(review).getByTestId('records.review.passes')).toHaveTextContent('2 complete passes');
    expect(within(review).getByTestId('records.review.counts')).toHaveTextContent(
      'Merge blockers: 1 · To-dos: 1 · Hints: 1',
    );
    // the findings are read when they are asked for
    expect(t.client.of(FINDINGS(t, R1))).toHaveLength(0);
    fireEvent.click(within(review).getByTestId('records.findings.toggle'));
    const rows = await screen.findAllByTestId('records.finding');
    expect(rows.map((row) => row.getAttribute('data-class'))).toEqual(['merge_blocker', 'task_todo', 'hint']);
    expect(within(rows[0]!).getByTestId('records.finding.harm')).toHaveTextContent(
      'Something that works stops working',
    );
    expect(within(rows[0]!).getByTestId('records.finding.where')).toHaveTextContent('src/c.py:12');
    expect(within(rows[0]!).getByTestId('records.finding.text')).toHaveTextContent('The route answers 500');
    expect(within(rows[1]!).getByTestId('records.finding.where')).toHaveTextContent(/^web\/b\.ts$/);
    expect(within(rows[1]!).getByTestId('records.finding.todo')).toBeVisible();
    fireEvent.click(within(review).getByTestId('records.review.summary.toggle'));
    expect(screen.getByTestId('records.review.summary.text')).toHaveTextContent('One blocker remains');
  });

  it('says that a record text cannot be opened here', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [reviewRecord(R1, 2, {})], texts: {} }));
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.review.sealed')).toHaveTextContent('cannot be opened here');
    expect(screen.getByTestId('records.review')).toHaveAttribute('data-run', '2');
  });

  it('shows the other records of the head by kind in words', async () => {
    const t = await taskWorld();
    const answer = await head(t);
    t.client.on(PULL_ROUTE(t), () => answer);
    features(t, { pull_records: true });
    show(t);
    const others = await screen.findAllByTestId('records.record');
    expect(others).toHaveLength(1);
    expect(within(others[0]!).getByTestId('records.record.kind')).toHaveTextContent('Local CI report');
  });

  it('shows no review at a head without one', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [otherRecord(R3, 'notice')] }));
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.reviews.none')).toBeVisible();
    expect(within(screen.getByTestId('records.record')).getByTestId('records.record.kind')).toHaveTextContent('Notice');
  });
});

describe('the stored decision', () => {
  it('words a stored merge as the pull request rules passing, never as "can merge"', async () => {
    const t = await taskWorld();
    const decision = { verdict: 'merge', blockers: [], head_sha: HEAD, assessed_at: '2026-12-23T10:00:00.000Z' };
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [], decision }));
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.decision.verdict')).toHaveTextContent(
      "The pull request's own rules pass",
    );
    expect(document.body.textContent).not.toMatch(/can merge/i);
  });

  it('names every blocker of a stored decision', async () => {
    const t = await taskWorld();
    const decision = {
      verdict: 'blocked',
      blockers: ['review2_missing', 'checks_failed'],
      head_sha: HEAD,
      assessed_at: '2026-12-23T10:00:00.000Z',
    };
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [], decision }));
    features(t, { pull_records: true });
    show(t);
    const blockers = await screen.findAllByTestId('records.decision.blocker');
    expect(blockers.map((item) => item.textContent)).toEqual(['Rule review2_missing', 'Rule checks_failed']);
  });
});

describe('the tasks and their to-dos', () => {
  it('marks the to-dos this pull request left', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    const texts = {
      [TODO1]: await sealed(t, TASK_TODO, TODO1, { text: 'From the order' }),
      [TODO2]: await sealed(t, TASK_TODO, TODO2, { text: 'Add the missing test' }),
    };
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({
      todos: [todoRow(TODO1, 1, { origin: 'order' }), reviewTodo(TODO2, 2)],
      next_cursor: null,
      texts,
    }));
    features(t, { pull_records: true, task_todos: true });
    show(t);
    const rows = await screen.findAllByTestId('todos.row');
    expect(rows.map((row) => row.getAttribute('data-left'))).toEqual(['false', 'true']);
    expect(within(rows[1]!).getByTestId('todos.left')).toHaveTextContent('Left by this pull request');
    expect(screen.getByTestId('records.task.link')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
  });

  it('marks a to-do done with this pull request at the head the hub keeps, without another read', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => ({ todos: [todoRow(TODO1, 1)], next_cursor: null }));
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, () => ({
      todo: todoRow(TODO1, 1, {
        state: 'done',
        done: { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id },
      }),
    }));
    features(t, { pull_records: true, task_todos: true });
    show(t);
    await screen.findByTestId('records.reviews');
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.done'));
    expect(screen.getByTestId('todos.done.pull')).toHaveValue(`${REPO}#${NUMBER}`);
    fireEvent.click(screen.getByTestId('todos.done.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('todos.row')).toHaveAttribute('data-state', 'done'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`)[0]!.body).toMatchObject({ head_sha: HEAD });
    expect(t.client.of(PULL_ROUTE(t))).toHaveLength(1);
  });
});

describe('the earlier heads', () => {
  it('are folded, read on request without the current head, a page at a time', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    t.client.on(`GET ${pullPath(t.org, PULL)}/records`, (_body, target) =>
      target.includes('cursor=')
        ? { records: [reviewRecord(R4, 2, {}, { head_sha: OLD })], next_cursor: null }
        : {
            records: [reviewRecord(R1, 1, {}), reviewRecord(R2, 1, { hint: 2 }, { head_sha: OLD })],
            next_cursor: 'n2',
          },
    );
    features(t, { pull_records: true });
    show(t);
    const fold = await screen.findByTestId('records.earlier');
    expect(t.client.of(`GET ${pullPath(t.org, PULL)}/records`)).toHaveLength(0);
    fireEvent.click(within(fold).getByTestId('records.earlier.toggle'));
    await waitFor(() => expect(within(fold).getAllByTestId('records.record')).toHaveLength(1));
    expect(within(fold).getByTestId('records.record')).toHaveAttribute('data-head', OLD);
    fireEvent.click(within(fold).getByTestId('records.earlier.more'));
    await waitFor(() => expect(within(fold).getAllByTestId('records.record')).toHaveLength(2));
    expect(within(fold).queryByTestId('records.earlier.more')).toBeNull();
  });
});

describe('a calm page', () => {
  it('offers a new record as a line and changes the page only when asked', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const t = await taskWorld();
      let answer = pullAnswer({ head_records: [] });
      t.client.on(PULL_ROUTE(t), () => answer);
      features(t, { pull_records: true });
      show(t);
      expect(await screen.findByTestId('records.reviews.none')).toBeVisible();
      answer = pullAnswer({ head_records: [reviewRecord(R1, 1, {})] });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(await screen.findByTestId('records.fresh')).toHaveTextContent('There are new records');
      // the page shows what it showed until the line is used
      expect(screen.getByTestId('records.reviews.none')).toBeVisible();
      fireEvent.click(screen.getByTestId('records.fresh.show'));
      expect(await screen.findByTestId('records.review')).toBeVisible();
      expect(screen.queryByTestId('records.fresh')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
