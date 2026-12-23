// The records of a pull request on its page in jsdom (docs/platform/pull-request-records.md, "The page";
// `ui/records/PullRecords.tsx`) against a scripted hub in the shapes of the contracts of DFXswiss/agent#2293 (the
// records, their findings and the head's records and counts), #2298 (the stored decision) and #2291 (the to-dos). With `pull_records` and `task_todos` off nothing is rendered or read
// (the page's own tests, `github-pull.test.tsx`, run with both off and stay as they were). On: the stored decision only
// when the answer carries one of the head, worded "the pull request's own rules pass" and never "can merge"; the reviews
// of the head with models, passes, counts and the summary of their `review.verdict`, the findings on request with merge
// blockers first; the tasks with their to-dos and those the pull request left marked; the other records of the head;
// the earlier heads folded, paged and bounded; and a new record as a line that offers to show it without moving the
// page.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { PullRef } from '../../src/core/pulls/address';
import type { DeepLinkHit } from '../../src/core/pulls/deeplink';
import { pullPath } from '../../src/core/records/api';
import { EARLIER_MAX, FRESH_MS, PullRecords } from '../../src/ui/records/PullRecords';
import {
  AT,
  counts,
  decision,
  eventsRoute,
  findingsAnswer,
  HEAD,
  NEXT,
  NO_EVENTS,
  NUMBER,
  OLD,
  otherRecord,
  pullAnswer,
  putTodoText,
  putVerdict,
  R1,
  R2,
  R3,
  R4,
  REPO,
  reviewRecord,
  reviewTodo,
  TASK,
  TODO1,
  TODO2,
  todoRow,
  todosAnswer,
  writtenAnswer,
} from '../core/records/fixtures';
import todosEmpty from '../core/records/contract/todos-empty.json';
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
  t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
  mount(t, [{ path: '/', element: <PullRecords pull={PULL} hits={hits} /> }], '/');
}

const PULL_ROUTE = (t: TaskWorld) => `GET ${pullPath(t.org, PULL)}`;
const FINDINGS = (t: TaskWorld, record: string) => `GET /v1/orgs/${t.org}/records/${record}/findings`;

/** The head with Review 1 (one blocker, one to-do, one hint) and a local CI report; the review's summary is the
 *  sealed parameters of its `review.verdict`, held by the event reader. */
function head(t: TaskWorld, extra: Record<string, unknown> = {}) {
  putVerdict(t, 'One blocker remains');
  return pullAnswer({
    head_records: [reviewRecord(R1, 1, { merge_blocker: 1, task_todo: 1, hint: 1 }), otherRecord(R3, 'local_ci')],
    counts: counts(1, 1),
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
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosEmpty);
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
    const answer = head(t);
    t.client.on(PULL_ROUTE(t), () => answer);
    t.client.on(FINDINGS(t, R1), () =>
      findingsAnswer(reviewRecord(R1, 1, { merge_blocker: 1, task_todo: 1, hint: 1 }), [
        { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null },
        { record_id: R1, position: 2, class: 'task_todo', harm: null, todo_id: TODO2 },
        { record_id: R1, position: 3, class: 'merge_blocker', harm: 'regression', todo_id: null },
      ]),
    );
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
    expect(within(rows[0]!).getByTestId('records.finding.position')).toHaveTextContent('Finding 3');
    expect(within(rows[1]!).getByTestId('records.finding.todo')).toBeVisible();
    fireEvent.click(within(review).getByTestId('records.review.summary.toggle'));
    expect(screen.getByTestId('records.review.summary.text')).toHaveTextContent('One blocker remains');
  });

  it('says that a record text cannot be opened here', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [reviewRecord(R1, 2, {})] }));
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.review.sealed')).toHaveTextContent('cannot be opened here');
    expect(screen.getByTestId('records.review')).toHaveAttribute('data-run', '2');
  });

  it('shows the other records of the head by kind in words', async () => {
    const t = await taskWorld();
    const answer = head(t);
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
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [], decision: decision('merge') }));
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.decision.verdict')).toHaveTextContent(
      "The pull request's own rules pass",
    );
    expect(document.body.textContent).not.toMatch(/can merge/i);
  });

  it('names every blocker of a stored decision', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({ head_records: [], decision: decision('blocked', ['review2_missing', 'checks_failed']) }),
    );
    features(t, { pull_records: true });
    show(t);
    const blockers = await screen.findAllByTestId('records.decision.blocker');
    expect(blockers.map((item) => item.textContent)).toEqual(['Rule review2_missing', 'Rule checks_failed']);
  });

  it('shows no decision the hub marks as not of the head', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({ head_records: [], decision: decision('merge', [], { on_head: false }) }),
    );
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.reviews.none')).toBeVisible();
    expect(screen.queryByTestId('records.decision')).toBeNull();
  });
});

describe('the tasks and their to-dos', () => {
  it('marks the to-dos this pull request left', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    putTodoText(t, TODO1, 'From the order');
    putTodoText(t, TODO2, 'Add the missing test');
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () =>
      todosAnswer([todoRow(TODO1, 1, { origin: 'order' }), reviewTodo(TODO2, 2)], 2),
    );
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
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosAnswer([todoRow(TODO1, 1)], 1));
    t.client.on(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`, () =>
      writtenAnswer(
        todoRow(TODO1, 1, {
          state: 'done',
          done: { repo: REPO, number: NUMBER, head_sha: HEAD, session_id: null, by: t.me.id },
        }),
        0,
      ),
    );
    features(t, { pull_records: true, task_todos: true });
    show(t);
    await screen.findByTestId('records.reviews');
    fireEvent.click(await screen.findByTestId('todos.actions.more'));
    fireEvent.click(screen.getByTestId('todos.done'));
    expect(screen.getByTestId('todos.done.pull')).toHaveValue(`${REPO}#${NUMBER}`);
    fireEvent.click(screen.getByTestId('todos.done.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('todos.row')).toHaveAttribute('data-state', 'done'));
    expect(t.client.of(`POST /v1/tasks/${TASK}/todos/${TODO1}/done`)[0]!.body).toEqual({
      repo: REPO,
      number: NUMBER,
      head_sha: HEAD,
    });
    expect(t.client.of(PULL_ROUTE(t))).toHaveLength(1);
  });
});

describe('the earlier heads', () => {
  it('are folded, read on request without the current head, a page at a time', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    t.client.on(`GET ${pullPath(t.org, PULL)}/records`, (_body, target) =>
      target.includes('before=')
        ? { records: [reviewRecord(R4, 2, {}, { head_sha: OLD })], next: null }
        : {
            records: [reviewRecord(R1, 1, {}), reviewRecord(R2, 1, { hint: 2 }, { head_sha: OLD })],
            next: NEXT,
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
    expect(t.client.of(`GET ${pullPath(t.org, PULL)}/records`)[1]!.target).toContain(
      `before=${encodeURIComponent(NEXT)}`,
    );
    expect(within(fold).queryByTestId('records.earlier.more')).toBeNull();
  });

  it(`hold at most ${EARLIER_MAX} records and then say that older ones stay at the hub`, async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    let page = 0;
    t.client.on(`GET ${pullPath(t.org, PULL)}/records`, () => {
      const records = Array.from({ length: 50 }, (_, index) =>
        otherRecord(`0190f000-0000-7000-8000-${String(page * 50 + index).padStart(12, '0')}`, 'notice', {
          head_sha: OLD,
        }),
      );
      page += 1;
      return { records, next: `${AT},${R4}` };
    });
    features(t, { pull_records: true });
    show(t);
    const fold = await screen.findByTestId('records.earlier');
    fireEvent.click(within(fold).getByTestId('records.earlier.toggle'));
    for (let read = 1; read < EARLIER_MAX / 50; read += 1) {
      fireEvent.click(await within(fold).findByTestId('records.earlier.more'));
    }
    await waitFor(() => expect(within(fold).getAllByTestId('records.record')).toHaveLength(EARLIER_MAX));
    expect(within(fold).queryByTestId('records.earlier.more')).toBeNull();
    expect(within(fold).getByTestId('records.earlier.limit')).toHaveTextContent(
      `The page shows the newest ${EARLIER_MAX} records; older ones stay at the hub.`,
    );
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
