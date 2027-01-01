// The records of a pull request on its page in jsdom (docs/platform/pull-request-records.md, "The page";
// `ui/records/PullRecords.tsx`) against a scripted hub in the shapes of the contracts of DFXswiss/agent#2293 (the
// records, their findings and the head's records and counts), #2298 (the stored decision) and #2291 (the to-dos). With `pull_records` and `task_todos` off nothing is rendered or read
// (the page's own tests, `github-pull.test.tsx`, run with both off and stay as they were). On: the stored decision only
// when the answer carries one of the head, worded "the pull request's own rules pass" and never "can merge"; the reviews
// of the head with models, passes, counts and the summary of their `review.verdict`, the findings on request with merge
// blockers first; the tasks with their to-dos and those the pull request left marked; the other records of the head;
// the earlier heads folded, paged and bounded; and a new record as a line that offers to show it without moving the
// page.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import type { PullRef } from '../../src/core/pulls/address';
import type { DeepLinkHit } from '../../src/core/pulls/deeplink';
import { pullPath } from '../../src/core/records/api';
import { frames } from '../../src/core/store/slices/repos';
import { putTasks } from '../../src/core/store/slices/tasks';
import { FRESH_MS, PullRecords, RETRY_MS } from '../../src/ui/records/PullRecords';
import { PullDeepLinkAllScreen } from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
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
  putVerified,
  R1,
  R2,
  R3,
  R4,
  REPO,
  reviewRecord,
  reviewTodo,
  TASK,
  TASK2,
  TODO1,
  TODO2,
  todoRow,
  todosAnswer,
  writtenAnswer,
} from '../core/records/fixtures';
import todosEmpty from '../core/records/contract/todos-empty.json';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn } from './reach';
import { held } from './task-page/kit';
import { explained } from './explained';

const PULL: PullRef = { repo: REPO, number: NUMBER };

function features(t: TaskWorld, on: Record<string, boolean>) {
  act(() => t.store.update('config', (config) => ({ ...config, config: { ...config.config, features: on } as never })));
}

/** A verified link of the pull request to the task in the default workgroup (the fields the section reads). */
const hit = (t: TaskWorld, writer = true): DeepLinkHit =>
  ({ org: t.org, link: { taskId: TASK, wg: t.wg }, writer }) as unknown as DeepLinkHit;

function show(t: TaskWorld, hits: readonly DeepLinkHit[] = [hit(t)], locale: 'en' | 'de' = 'en') {
  // both scopes answer as one hub: an ascending page (`next_after`) of one would mark the client's hub as an old one
  // (`net/pages.ts`), and the read of the other's events, a review's summary among them, would fail
  for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
  mount(t, [{ path: '/', element: <PullRecords pull={PULL} hits={hits} /> }], '/', locale);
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
    // the section is named for what it shows: the to-dos of the linked tasks, not the records
    const title = screen.getByTestId('records.section').querySelector('h2');
    expect(title).toHaveTextContent('To-dos of the linked tasks');
    expect(title).not.toHaveTextContent('Records of the platform');
    expect(screen.queryByTestId('records.loading')).toBeNull();
  });

  it('names the section for the records while pull_records is on', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    features(t, { pull_records: true });
    show(t);
    await screen.findByTestId('records.reviews');
    expect(screen.getByTestId('records.section').querySelector('h2')).toHaveTextContent('Records of the platform');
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

  it('names the head a review was carried over from and why the other one lapsed (ADR-2930)', async () => {
    const t = await taskWorld();
    const record = reviewRecord(R1, 1, {});
    const review = { ...record.review, carried: { record_id: R3, head_sha: OLD, proof: 'lists' } };
    const compared = { reviewed_head: OLD, at: AT };
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({
        head_records: [{ ...record, review }],
        counts: counts(0, 0),
        review_carry: [
          { ...compared, run: 1, record_id: R3, proof: 'lists', reason: null },
          { ...compared, run: 2, record_id: R4, proof: null, reason: 'own_change' },
        ],
      }),
    );
    features(t, { pull_records: true });
    show(t);
    const carried = await screen.findByTestId('records.review.carried');
    expect(carried).toHaveAttribute('data-head', OLD);
    expect(carried).toHaveAttribute('data-proof', 'lists');
    expect(carried).toHaveTextContent(OLD.slice(0, 7));
    const lapsed = screen.getAllByTestId('records.review.lapsed');
    expect(lapsed).toHaveLength(1);
    expect(lapsed[0]).toHaveAttribute('data-run', '2');
    expect(lapsed[0]).toHaveTextContent("the pull request's own change is no longer the same");
  });

  it.each([
    [
      'en',
      'since then its own commits changed only CSV files, and a merge of the base branch conflicted at most in Markdown',
      'too many commits lie between the two heads',
      'a new commit of its own that changes more than CSV files',
    ],
    [
      'de',
      'Seither änderten eigene Commits nur CSV-Dateien, und ein Merge des Ziel-Branches stand höchstens in Markdown-',
      'zwischen den beiden Heads liegen zu viele Commits',
      'einen neuen eigenen Commit, der mehr als CSV-Dateien ändert',
    ],
  ] as const)('says in %s what kept or ended a review (ADR-3588)', async (locale, kept, many, commit) => {
    for (const [reason, text] of [
      ['too_many', many],
      ['own_commit', commit],
    ] as const) {
      const t = await taskWorld();
      const record = reviewRecord(R1, 1, {});
      const review = { ...record.review, carried: { record_id: R3, head_sha: OLD, proof: 'lists' } };
      t.client.on(PULL_ROUTE(t), () =>
        pullAnswer({
          head_records: [{ ...record, review }],
          counts: counts(0, 0),
          review_carry: [{ reviewed_head: OLD, at: AT, run: 2, record_id: R4, proof: null, reason }],
        }),
      );
      features(t, { pull_records: true });
      show(t, undefined, locale);
      expect(await screen.findByTestId('records.review.carried')).toHaveTextContent(kept);
      expect(screen.getByTestId('records.review.lapsed')).toHaveTextContent(text);
      cleanup();
    }
  });

  it('says that the platform keeps no records of a pull request the hub has no row of', async () => {
    const t = await taskWorld();
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.not_kept')).toBeVisible();
  });

  it('shows a pull request outside the core repositories from its row while the hub serves them', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => {
      throw new HubError('not_found', 404);
    });
    // the first page holds only a record of an earlier head: the reviews of the head come in head_records
    t.client.on(`${PULL_ROUTE(t)}/records`, () => ({
      records: [reviewRecord(R2, 1, {}, { head_sha: OLD })],
      next: '2026-12-23T10:00:00.000000Z,0193f1a0-0000-7000-8000-000000000999',
      pull: {
        repo: REPO.toLowerCase(),
        number: NUMBER,
        head_sha: HEAD,
        task_id: TASK,
        counts: { open_blockers: 1, todos_left: 0 },
        created_at: AT,
        updated_at: AT,
      },
      head_records: [reviewRecord(R1, 1, { merge_blocker: 1 })],
    }));
    features(t, { pull_records: true, pull_records_all_repositories: true });
    show(t);
    const reviews = await screen.findByTestId('records.reviews');
    expect(reviews).toHaveAttribute('data-head', HEAD);
    expect(reviews).toHaveAttribute('data-outside', 'true');
    expect(screen.getByTestId('records.counts')).toHaveTextContent('Open merge blockers: 1 · To-dos left: 0');
    expect(screen.getAllByTestId('records.review').map((item) => item.getAttribute('data-record'))).toEqual([R1]);
    expect(screen.queryByTestId('records.decision')).toBeNull();
    expect(screen.queryByTestId('records.hold')).toBeNull();
  });

  it.each([
    ['not_admin', 'person', 'A person merges it', 'the hub could not confirm that a task of an admin created it'],
    ['ready_refused', 'hub', 'The hub merges it once nothing is missing', 'so a person marks it ready'],
    ['light_refused', 'person', 'A person merges it', 'the hub could not start the light checks'],
    ['no_checks', 'hub', 'The hub merges it once nothing is missing', 'this head has no checks'],
    ['review2', 'hub', 'The hub merges it once nothing is missing', 'the second review is missing or found defects'],
    ['new_code', 'hub', 'The hub merges it once nothing is missing', 'a reason this page does not know yet: new_code'],
  ])('names why the hub does not merge outside the core repositories: %s', async (reason, by, who, words) => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => {
      throw new HubError('not_found', 404);
    });
    t.client.on(`${PULL_ROUTE(t)}/records`, () => ({
      records: [],
      next: null,
      pull: {
        repo: REPO.toLowerCase(),
        number: NUMBER,
        head_sha: HEAD,
        task_id: TASK,
        counts: { open_blockers: 0, todos_left: 0 },
        created_at: AT,
        updated_at: AT,
        hold: { reason, merged_by: by, at: AT },
      },
      head_records: [reviewRecord(R1, 1, {})],
    }));
    features(t, { pull_records: true, pull_records_all_repositories: true });
    show(t);
    const hold = await screen.findByTestId('records.hold');
    expect(hold).toHaveAttribute('data-reason', reason);
    expect(hold).toHaveAttribute('data-merged-by', by);
    expect(within(hold).getByTestId('records.hold.merged_by')).toHaveTextContent(who);
    expect(within(hold).getByTestId('records.hold.reason')).toHaveTextContent(words);
  });

  describe('an open page follows the hold without a click', () => {
    /** The page of a pull request outside the core repositories whose hold the test changes; how often it was read. */
    async function opened() {
      const t = await taskWorld();
      let hold: unknown = null;
      let slow: Promise<unknown> | null = null;
      let failing = 0;
      let head = HEAD;
      t.client.on(PULL_ROUTE(t), () => {
        throw new HubError('not_found', 404);
      });
      const answer = () => ({
        records: [],
        next: null,
        pull: {
          repo: REPO.toLowerCase(),
          number: NUMBER,
          head_sha: head,
          task_id: TASK,
          counts: { open_blockers: 0, todos_left: 0 },
          created_at: AT,
          updated_at: AT,
          hold,
        },
        head_records: head === HEAD ? [reviewRecord(R1, 1, {})] : [],
      });
      t.client.on(`${PULL_ROUTE(t)}/records`, () => {
        if (failing > 0) {
          failing -= 1;
          throw new HubError('internal', 500);
        }
        return slow === null ? answer() : slow.then(answer);
      });
      features(t, { pull_records: true, pull_records_all_repositories: true });
      show(t);
      await screen.findByTestId('records.reviews');
      expect(screen.queryByTestId('records.hold')).toBeNull();
      const becomes = (reason: string | null) => {
        hold = reason === null ? null : { reason, merged_by: 'hub', at: AT };
      };
      /** The next answers wait for `promise`; null: they come at once. */
      const waits = (promise: Promise<unknown> | null) => {
        slow = promise;
      };
      /** The next `count` reads fail. */
      const fails = (count: number) => {
        failing = count;
      };
      /** The next answers are of another head. */
      const moves = (sha: string) => {
        head = sha;
      };
      return { t, becomes, waits, fails, moves, reads: () => t.client.of(`${PULL_ROUTE(t)}/records`).length };
    }

    it('offers a new head and keeps the hold of the shown one until it is applied', async () => {
      const { t, becomes, moves } = await opened();
      moves('e'.repeat(40));
      becomes('ready_refused');
      act(() => frames.pulls(t.store, { org_id: t.org }));
      expect(await screen.findByTestId('records.fresh', {}, { timeout: 900 })).toBeVisible();
      // the hold is the other head's: it does not stand beside the records of this one
      expect(screen.queryByTestId('records.hold')).toBeNull();
      fireEvent.click(screen.getByTestId('records.fresh.show'));
      expect(await screen.findByTestId('records.hold')).toHaveAttribute('data-reason', 'ready_refused');
      expect(screen.queryByTestId('records.fresh')).toBeNull();
    });

    it('reads a change again within a second when its read failed, without another frame', async () => {
      const { t, becomes, fails, reads } = await opened();
      fails(1);
      becomes('ready_refused');
      act(() => frames.pulls(t.store, { org_id: t.org }));
      expect(await screen.findByTestId('records.hold', {}, { timeout: 900 })).toHaveAttribute(
        'data-reason',
        'ready_refused',
      );
      expect(reads()).toBe(3);
    });

    it('stops reading a change again after a few failures until the page asks by itself', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const { t, becomes, fails, reads } = await opened();
        fails(10);
        becomes('ready_refused');
        act(() => frames.pulls(t.store, { org_id: t.org }));
        await act(async () => vi.advanceTimersByTimeAsync(15_000));
        expect(reads()).toBe(2 + RETRY_MS.length);
        expect(screen.queryByTestId('records.hold')).toBeNull();
        fails(0);
        await act(async () => vi.advanceTimersByTimeAsync(FRESH_MS));
        expect(await screen.findByTestId('records.hold')).toBeVisible();
      } finally {
        vi.useRealTimers();
      }
    });

    it.each(['hidden', 'answered'])('drops the next try of a failed read once the page is %s', async (by) => {
      let visibility: DocumentVisibilityState = 'visible';
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const { t, becomes, fails, reads } = await opened();
        fails(1);
        becomes('ready_refused');
        act(() => frames.pulls(t.store, { org_id: t.org }));
        await act(async () => vi.advanceTimersByTimeAsync(0));
        expect(reads()).toBe(2);
        // before the next try is due: the page is hidden, or a newer change has its answer
        if (by === 'hidden') {
          visibility = 'hidden';
          act(() => {
            document.dispatchEvent(new Event('visibilitychange'));
          });
        } else {
          act(() => frames.pulls(t.store, { org_id: t.org }));
          await act(async () => vi.advanceTimersByTimeAsync(0));
          expect(screen.getByTestId('records.hold')).toBeVisible();
        }
        const before = reads();
        await act(async () => vi.advanceTimersByTimeAsync(10_000));
        expect(before).toBe(by === 'hidden' ? 2 : 3);
        expect(reads()).toBe(before);
      } finally {
        vi.useRealTimers();
        delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
      }
    });

    it('shows a new and an ended hold with the live frame', async () => {
      const { t, becomes, reads } = await opened();
      becomes('ready_refused');
      act(() => frames.pulls(t.store, { org_id: t.org }));
      // well within the second an event may take, and long before the page would ask by itself
      expect(await screen.findByTestId('records.hold', {}, { timeout: 900 })).toHaveAttribute(
        'data-reason',
        'ready_refused',
      );
      expect(screen.queryByTestId('records.fresh')).toBeNull();
      becomes(null);
      act(() => frames.pulls(t.store, { org_id: t.org }));
      await waitFor(() => expect(screen.queryByTestId('records.hold')).toBeNull(), { timeout: 900 });
      expect(reads()).toBe(3);
    });

    it('reads again after a reconnect, whose frames are lost, and not for another organization', async () => {
      const { t, becomes, reads } = await opened();
      becomes('light_refused');
      act(() => frames.pulls(t.store, { org_id: '0190f000-0000-7000-8000-0000000000f2' }));
      expect(reads()).toBe(1);
      act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
      expect(await screen.findByTestId('records.hold', {}, { timeout: 900 })).toHaveAttribute(
        'data-reason',
        'light_refused',
      );
      expect(reads()).toBe(2);
    });

    it('reads a change again once it is shown, when the page was hidden before its answer came', async () => {
      // the document's own value, shadowed for this test and given back by removing the shadow
      let visibility: DocumentVisibilityState = 'visible';
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
      const turns = (value: DocumentVisibilityState) => {
        visibility = value;
        act(() => {
          document.dispatchEvent(new Event('visibilitychange'));
        });
      };
      try {
        const { t, becomes, waits, reads } = await opened();
        const slow = held<unknown>();
        waits(slow.promise);
        becomes('ready_refused');
        act(() => frames.pulls(t.store, { org_id: t.org }));
        await waitFor(() => expect(reads()).toBe(2));
        turns('hidden');
        await act(async () => slow.resolve(null));
        expect(screen.queryByTestId('records.hold')).toBeNull();
        waits(null);
        turns('visible');
        // long before the page would ask by itself
        expect(await screen.findByTestId('records.hold', {}, { timeout: 900 })).toBeVisible();
        expect(reads()).toBe(3);
      } finally {
        delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
      }
    });
  });

  it('keeps a pull request outside the core repositories as not kept while the switch is off', async () => {
    const t = await taskWorld();
    features(t, { pull_records: true, pull_records_all_repositories: false });
    show(t);
    expect(await screen.findByTestId('records.not_kept')).toBeVisible();
    expect(t.client.calls.filter((call) => call.target.includes('/records'))).toEqual([]);
  });

  it('shows the reviews of the head with models, passes and counts, and the findings with merge blockers first', async () => {
    const t = await taskWorld();
    const answer = head(t);
    t.client.on(PULL_ROUTE(t), () => answer);
    t.client.on(FINDINGS(t, R1), () =>
      findingsAnswer(reviewRecord(R1, 1, { merge_blocker: 1, task_todo: 1, hint: 1 }), [
        // the order the hub was asked for (`order=class`)
        { record_id: R1, position: 3, class: 'merge_blocker', harm: 'regression', todo_id: null },
        { record_id: R1, position: 2, class: 'task_todo', harm: null, todo_id: TODO2 },
        { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null },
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
    // the findings are read when they are asked for, the first ten with the hub's number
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

  it('shows ten findings of a review and leads to all of them', async () => {
    const t = await taskWorld();
    const answer = head(t);
    t.client.on(PULL_ROUTE(t), () => answer);
    const findings = Array.from({ length: 10 }, (_, index) => ({
      record_id: R1,
      position: index + 1,
      class: 'hint',
      harm: null,
      todo_id: null,
    }));
    t.client.on(FINDINGS(t, R1), () => ({ ...findingsAnswer(reviewRecord(R1, 1, { hint: 12 }), findings), total: 12 }));
    features(t, { pull_records: true });
    show(t);
    fireEvent.click(within(await screen.findByTestId('records.review')).getByTestId('records.findings.toggle'));
    expect(await screen.findAllByTestId('records.finding')).toHaveLength(10);
    expect(t.client.of(FINDINGS(t, R1))[0]!.target).toContain('?limit=10&order=class');
    const all = screen.getByTestId('records.findings.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `/github/${REPO}/pull/${NUMBER}/all?list=findings&org=${t.org}&record=${R1}`);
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

  it('shows whether the local CI run passed and its jobs per result, or who gave it without its facts', async () => {
    const t = await taskWorld();
    const job = { id: 'ruff', result: 'pass', exit_code: 0, duration_ms: 4200, timeout_ms: 600000 };
    const facts = {
      base_sha: 'e'.repeat(40),
      ran_at: AT,
      runner_version: 47,
      private: true,
      omitted: null,
      passed: false,
      counts: { pass: 1, fail: 1, error: 0, timeout: 0, not_applicable: 0 },
      jobs: [job, { ...job, id: 'pytest-unit', result: 'fail', exit_code: 1 }],
    };
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({ head_records: [otherRecord(R3, 'local_ci', { local_ci: facts }), otherRecord(R2, 'local_ci')] }),
    );
    features(t, { pull_records: true });
    show(t);
    const cell = await screen.findByTestId('records.record.local_ci');
    expect(cell).toHaveAttribute('data-passed', 'false');
    expect(cell).toHaveTextContent('Failed · 2 jobs: 1 passed, 1 failed, 0 not applicable');
    expect(screen.getAllByTestId('records.record')).toHaveLength(2);
  });

  it('names a release record by its type with its outcome, base and findings', async () => {
    const t = await taskWorld();
    const release = (type: string, outcome: string, findings: number) => ({
      release: { type, outcome, findings, base: 'staging' },
    });
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({
        head_records: [
          otherRecord(R3, 'release', release('release_review', 'pass', 0)),
          otherRecord(R4, 'release', release('security_review', 'fail', 1)),
          otherRecord(R2, 'release', release('security_review', 'fail', 3)),
        ],
      }),
    );
    features(t, { pull_records: true });
    show(t);
    const rows = await screen.findAllByTestId('records.record');
    expect(rows.map((row) => within(row).getByTestId('records.record.kind').textContent)).toEqual([
      'Release review',
      'Security review',
      'Security review',
    ]);
    const facts = rows.map((row) => within(row).getByTestId('records.record.release'));
    expect(facts[0]).toHaveTextContent('Passed for staging: 0 findings');
    expect(facts[0]).toHaveAttribute('data-outcome', 'pass');
    expect(facts[1]).toHaveTextContent('Failed for staging: 1 finding');
    expect(facts[1]).not.toHaveTextContent('findings');
    expect(facts[2]).toHaveTextContent('Failed for staging: 3 findings');
  });

  it.each([
    [3, 2, 'changed screenshot baselines', '2 defects'],
    [1, 1, 'changed screenshot baseline', '1 defect'],
  ])(
    'shows a visual review of %i baselines with its result, %i defects and the reviewed head',
    async (files, defects, named, found) => {
      const t = await taskWorld();
      const base = 'b'.repeat(40);
      const visual = (result: 'approved' | 'rejected', count: number) => ({
        base_sha: base,
        result,
        defects: count,
        files,
        digest: 'e'.repeat(64),
      });
      t.client.on(PULL_ROUTE(t), () =>
        pullAnswer({
          head_records: [
            otherRecord(R3, 'visual_review', { visual: visual('approved', 0) }),
            otherRecord(R4, 'visual_review', { visual: visual('rejected', defects) }),
          ],
        }),
      );
      features(t, { pull_records: true });
      show(t);
      const rows = await screen.findAllByTestId('records.record');
      expect(rows).toHaveLength(2);
      expect(within(rows[0]!).getByTestId('records.record.kind')).toHaveTextContent('Visual review');
      const approved = within(rows[0]!).getByTestId('records.record.visual');
      expect(approved).toHaveAttribute('data-result', 'approved');
      expect(approved).toHaveTextContent(`Approved ${files} ${named} against ${base.slice(0, 12)}`);
      const rejected = within(rows[1]!).getByTestId('records.record.visual');
      expect(rejected).toHaveAttribute('data-defects', String(defects));
      expect(rejected).toHaveTextContent(`Rejected ${files} ${named} against ${base.slice(0, 12)}: ${found}`);
      // the digest names no path and is never shown
      expect(document.body.textContent).not.toContain('e'.repeat(64));
    },
  );

  it('shows no review at a head without one', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [otherRecord(R3, 'notice')] }));
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.reviews.none')).toBeVisible();
    expect(within(screen.getByTestId('records.record')).getByTestId('records.record.kind')).toHaveTextContent('Notice');
  });
});

describe('what the records name', () => {
  it('names the organization of each section while several link the pull request', async () => {
    const t = await taskWorld();
    const other = '0190f000-0000-7000-8000-0000000000f2';
    putVerified(t, 'org.profile', {}, { name: 'Example Labs' }, t.org);
    t.client.on(eventsRoute(other), () => NO_EVENTS);
    features(t, { pull_records: true });
    show(t, [hit(t), { ...hit(t), org: other }]);
    const sections = await screen.findAllByTestId('records.section');
    expect(sections.map((section) => section.dataset.org)).toEqual([t.org, other]);
    expect(screen.getAllByTestId('records.org').map((name) => name.textContent)).toEqual([
      'Example Labs',
      'Unnamed organization',
    ]);
  });

  it('opens the text of a review whose task the browser knows without a link, and of no unknown one', async () => {
    const t = await taskWorld();
    const [known, unknown] = [TASK2, '0190f000-0000-7000-8000-000000000003'];
    putTasks(t.store, [taskRow(t, { task_id: known }) as never]);
    putVerdict(t, 'Nothing is left', { run: 1, task: known });
    putVerdict(t, 'Never shown', { run: 2, task: unknown });
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({
        head_records: [
          reviewRecord(R1, 1, {}, { task_id: known }),
          reviewRecord(R2, 2, {}, { task_id: unknown }),
          reviewRecord(R3, 2, {}, { task_id: null }),
        ],
      }),
    );
    features(t, { pull_records: true });
    show(t);
    const [first, second] = await screen.findAllByTestId('records.review');
    fireEvent.click(within(first!).getByTestId('records.review.summary.toggle'));
    expect(within(first!).getByTestId('records.review.summary.text')).toHaveTextContent('Nothing is left');
    expect(within(second!).getByTestId('records.review.sealed')).toBeVisible();
    expect(document.body.textContent).not.toContain('Never shown');
  });

  it('says a single pass of a review, and a local CI run that passed', async () => {
    const t = await taskWorld();
    const record = reviewRecord(R1, 1, {});
    const local_ci = {
      base_sha: 'e'.repeat(40),
      ran_at: AT,
      runner_version: 47,
      private: true,
      omitted: null,
      passed: true,
      counts: { pass: 2, fail: 0, error: 0, timeout: 0, not_applicable: 0 },
      jobs: ['ruff', 'pytest-unit'].map((id) => ({
        id,
        result: 'pass',
        exit_code: 0,
        duration_ms: 4200,
        timeout_ms: 600000,
      })),
    };
    const head_records = [
      { ...record, review: { ...record.review, passes: 1 } },
      otherRecord(R3, 'local_ci', { local_ci }),
    ];
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records }));
    features(t, { pull_records: true });
    show(t);
    expect((await screen.findByTestId('records.review.passes')).textContent).toBe('1 complete pass');
    expect(screen.getByTestId('records.record.local_ci')).toHaveTextContent(
      'Passed · 2 jobs: 2 passed, 0 failed, 0 not applicable',
    );
  });

  it('says what a notice reports, with the person it waits for where the hub names one', async () => {
    const t = await taskWorld();
    const notice = (id: string, codes: string[], login: string | null) => otherRecord(id, 'notice', { codes, login });
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({
        head_records: [
          notice(R1, ['finished', 'waits_for_person'], 'example-person'),
          notice(R2, ['waits_for_person'], null),
        ],
      }),
    );
    features(t, { pull_records: true });
    show(t);
    const words = await screen.findAllByTestId('records.record.codes');
    expect(words.map((one) => one.textContent)).toEqual([
      ' · Process finished at this head · Waits for example-person',
      ' · Waits for a person',
    ]);
  });

  it('names a linked task by the number the browser knows', async () => {
    const t = await taskWorld();
    putTasks(t.store, [taskRow(t, { task_id: TASK, number: 17 }) as never]);
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosEmpty);
    features(t, { task_todos: true });
    show(t);
    expect(await screen.findByTestId('records.task.link')).toHaveTextContent('Task #17');
  });

  it('shows no answer for the pull request the page has left', async () => {
    const t = await taskWorld();
    const next: PullRef = { repo: REPO, number: NUMBER + 1 };
    const slow = held<unknown>();
    t.client.on(PULL_ROUTE(t), () => slow.promise);
    t.client.on(`GET ${pullPath(t.org, next)}`, () => ({
      ...pullAnswer({ head_records: [reviewRecord(R2, 1, {}, { number: next.number })] }),
      number: next.number,
    }));
    for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    features(t, { pull_records: true });
    const hits = [hit(t)];
    function Page() {
      const [pull, setPull] = useState(PULL);
      return (
        <>
          <button type="button" onClick={() => setPull(next)}>
            Next
          </button>
          <PullRecords pull={pull} hits={hits} />
        </>
      );
    }
    mount(t, [{ path: '/', element: <Page /> }], '/');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByTestId('records.review')).toHaveAttribute('data-record', R2);
    await act(async () => slow.resolve(pullAnswer({ head_records: [reviewRecord(R1, 1, {})] })));
    expect(screen.getByTestId('records.review')).toHaveAttribute('data-record', R2);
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

  it('names every blocker in words as a plain list, and when it was assessed', async () => {
    const t = await taskWorld();
    const codes = ['draft', 'changes_requested', 'merge_blockers', 'brand_new_rule'];
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [], decision: decision('wait', codes) }));
    features(t, { pull_records: true });
    show(t);
    const list = await screen.findByRole('list', { name: 'Still missing' });
    expect(screen.getByRole('heading', { name: 'Still missing' })).toBeVisible();
    const blockers = within(list).getAllByRole('listitem');
    expect(blockers.map((item) => item.getAttribute('data-reason'))).toEqual(codes);
    expect(blockers.map((item) => item.textContent)).toEqual([
      // the words of auto-merge for the same condition, which claim nothing the hub could not read
      'the pull request is a draft',
      'a review requests changes, or the hub could not read the reviews at GitHub',
      // a code of the decision alone
      'a review of this head names an open merge blocker, or no review is recorded yet',
      // a code the page has no words for is named, never only "another reason"
      'a reason this page does not know yet: brand_new_rule',
    ]);
    // nothing to turn: the lines say all there is
    expect(list.querySelector('details, button')).toBeNull();
    expect(screen.getByTestId('records.decision.assessed')).toHaveAttribute('data-variant');
    expect(screen.getByTestId('records.decision')).toHaveTextContent('Assessed');
    expect(explained('records.decision.info')).toContain('The hub judges them once more right before the merge.');
    expect(screen.queryByTestId('records.decision.blockers.overview.show-all')).toBeNull();
  });

  it.each([
    [
      'the first ten and their number',
      (codes: string[]) => decision('blocked', codes.slice(0, 10), { blockers_total: 12 }),
    ],
    ['every one, as before', (codes: string[]) => decision('blocked', codes)],
  ])('shows ten blockers and leads to the page of all of them when the hub answers %s', async (_name, answer) => {
    const t = await taskWorld();
    const codes = Array.from({ length: 12 }, (_, index) => (index % 2 === 0 ? 'checks' : 'approvals'));
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [], decision: answer(codes) }));
    features(t, { pull_records: true });
    show(t);
    const list = await screen.findByTestId('records.decision.blockers');
    // the page asks for no more than it shows
    expect(t.client.of(PULL_ROUTE(t))[0]!.target).toMatch(/\?blockers=10$/);
    const lines = () => within(list).getAllByTestId('records.decision.blocker');
    expect(lines()).toHaveLength(10);
    const all = screen.getByTestId('records.decision.blockers.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `${PAGE_OF}/all?list=blockers&org=${t.org}`);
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
    // the page holds the lists of up to ten tasks: each stands folded behind its count until it is asked for
    const toggle = await screen.findByTestId('todos.folded.toggle');
    expect(within(toggle).getByTestId('todos.summary')).toHaveTextContent('2 open to-dos');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('todos.overview')).toBeNull();
    expect(screen.queryByTestId('todos.add')).toBeNull();
    fireEvent.click(toggle);
    const rows = screen.getAllByTestId('todos.row');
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
    fireEvent.click(await screen.findByTestId('todos.folded.toggle'));
    fireEvent.click(screen.getByTestId('todos.actions.more'));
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

  it('keeps the text, the sending and the refusal of a new to-do while its list is folded', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosEmpty);
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    const answer = held<void>();
    t.client.on(`POST /v1/tasks/${TASK}/todos`, async () => {
      await answer.promise;
      throw new HubError('quota_exceeded', 413, { reason: 'open_todos_limit' });
    });
    features(t, { task_todos: true });
    show(t);
    const toggle = await screen.findByTestId('todos.folded.toggle');
    const fold = () => {
      fireEvent.click(toggle);
      expect(screen.queryByTestId('todos.add')).toBeNull();
      fireEvent.click(toggle);
    };
    fireEvent.click(toggle);
    fireEvent.change(screen.getByTestId('todos.add.text'), { target: { value: 'One more' } });
    fold();
    expect(screen.getByTestId('todos.add.text')).toHaveValue('One more');
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    fold();
    // still on its way: a second send is not possible
    expect(screen.getByTestId('todos.add.submit')).toBeDisabled();
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/todos`)).toHaveLength(1));
    // the refusal comes while the list is folded, and stands there with the text when it is opened again
    fireEvent.click(toggle);
    await act(async () => answer.resolve());
    fireEvent.click(toggle);
    expect(await screen.findByTestId('todos.add.error')).toHaveTextContent('The task already has 200 open to-dos.');
    expect(screen.getByTestId('todos.add.text')).toHaveValue('One more');
    expect(screen.getByTestId('todos.add.submit')).toBeEnabled();
  });

  it('keeps a text written while the to-do before it is still being added, also after folding the list', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosEmpty);
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.wg, scope_seq: 900 }] }));
    const answer = held<void>();
    t.client.on(`POST /v1/tasks/${TASK}/todos`, async (body) => {
      await answer.promise;
      return writtenAnswer(todoRow((body as { todo_id: string }).todo_id, 1, { created_by: t.me.id }), 1);
    });
    features(t, { task_todos: true });
    show(t);
    const toggle = await screen.findByTestId('todos.folded.toggle');
    fireEvent.click(toggle);
    fireEvent.change(screen.getByTestId('todos.add.text'), { target: { value: 'The first' } });
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    fireEvent.change(screen.getByTestId('todos.add.text'), { target: { value: 'The second' } });
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/todos`)).toHaveLength(1));
    await act(async () => answer.resolve());
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(1));
    expect(screen.getByTestId('todos.text')).toHaveTextContent('The first');
    expect(screen.getByTestId('todos.add.text')).toHaveValue('The second');
    // sent without a change meanwhile, the field is empty again
    fireEvent.click(screen.getByTestId('todos.add.submit'));
    await waitFor(() => expect(screen.getAllByTestId('todos.row')).toHaveLength(2));
    expect(screen.getByTestId('todos.add.text')).toHaveValue('');
  });

  it('shows ten linked tasks and leads to the full list of every link for the others', async () => {
    const t = await taskWorld();
    const task = (n: number) => `0190f000-0000-7000-8000-0000000003${String(n).padStart(2, '0')}`;
    const hits = Array.from(
      { length: 12 },
      (_, n) => ({ org: t.org, link: { taskId: task(n), wg: t.wg }, writer: true }) as unknown as DeepLinkHit,
    );
    for (let n = 0; n < 12; n += 1) t.client.on(`GET /v1/tasks/${task(n)}/todos`, () => todosEmpty);
    features(t, { task_todos: true });
    show(t, hits);
    await waitFor(() => expect(screen.getAllByTestId('records.task')).toHaveLength(10));
    const rest = screen.getByTestId('records.tasks.overview.remainder');
    expect(rest).toHaveTextContent('2 more tasks link this pull request: show every link');
    expect(rest).toHaveAttribute('href', `/github/${REPO}/pull/${NUMBER}/all`);
    // only the tasks shown read their to-dos
    await waitFor(() => expect(screen.getAllByTestId('todos.summary')).toHaveLength(10));
    expect(t.client.calls.filter((call) => call.target.endsWith('/todos?limit=10'))).toHaveLength(10);
  });

  it('leads nowhere else while every linked task is shown', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => todosEmpty);
    features(t, { task_todos: true });
    show(t);
    await screen.findByTestId('todos.summary');
    expect(screen.getAllByTestId('records.task')).toHaveLength(1);
    expect(screen.queryByTestId('records.tasks.overview.remainder')).toBeNull();
  });
});

const RECORDS = (t: TaskWorld) => `GET ${pullPath(t.org, PULL)}/records`;
const PAGE_OF = `/github/${REPO}/pull/${NUMBER}`;

/** Opens the folded earlier heads. */
async function earlier() {
  const fold = await screen.findByTestId('records.earlier');
  fireEvent.click(within(fold).getByTestId('records.earlier.toggle'));
  return fold;
}

describe('the earlier heads', () => {
  it('are folded, and on request the ten newest with the hub number and the way to all of them', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [reviewRecord(R1, 1, {})] }));
    t.client.on(RECORDS(t), () => ({
      // the page read the head before it moved: its record stands above already
      records: [reviewRecord(R1, 1, {}), reviewRecord(R2, 1, { hint: 2 }, { head_sha: OLD })],
      next: NEXT,
      total: 37,
    }));
    features(t, { pull_records: true });
    show(t);
    await screen.findByTestId('records.earlier');
    expect(t.client.of(RECORDS(t))).toHaveLength(0);
    const fold = await earlier();
    const row = await within(fold).findByTestId('records.record');
    expect(row).toHaveAttribute('data-head', OLD);
    expect(t.client.of(RECORDS(t)).map((call) => call.target)).toEqual([
      `${pullPath(t.org, PULL)}/records?limit=10&heads=earlier`,
    ]);
    const all = within(fold).getByTestId('records.earlier.overview.show-all');
    expect(all).toHaveTextContent('Show all 37');
    expect(all).toHaveAttribute('href', `${PAGE_OF}/all?list=records&org=${t.org}`);
  });

  it('name no number the hub did not count, and say that there is none', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    t.client.on(RECORDS(t), () => ({ records: [], next: null, total: 0 }));
    features(t, { pull_records: true });
    show(t);
    const fold = await earlier();
    expect(await within(fold).findByText('No record is kept at an earlier head.')).toBeVisible();
    expect(within(fold).queryByTestId('records.earlier.overview.show-all')).toBeNull();
    cleanup();
    t.client.on(RECORDS(t), () => ({
      records: [reviewRecord(R2, 1, {}, { head_sha: OLD })],
      next: NEXT,
      total: 10_001,
    }));
    show(t);
    expect(await within(await earlier()).findByTestId('records.earlier.overview.show-all')).toHaveTextContent(
      'Show all, more than 10,000',
    );
  });
});

describe('the list pages of the records', () => {
  const page = (t: TaskWorld, query: string) =>
    mount(
      t,
      [
        { path: '/github/:owner/:repo/pull/:number', element: <p data-testid="landing">pull request</p> },
        { path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> },
      ],
      `${PAGE_OF}/all?${query}`,
    );

  it('offers no order of the earlier records on a hub that takes none', async () => {
    const t = await taskWorld();
    t.client.on(RECORDS(t), (_body, target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return { records: [reviewRecord(R2, 1, {}, { head_sha: OLD })], next: null };
    });
    page(t, `list=records&org=${t.org}`);
    expect(await screen.findByTestId('records.record')).toBeVisible();
    expect(screen.queryByTestId('records.earlier.all.sort')).toBeNull();
    const targets = t.client.of(RECORDS(t)).map((call) => call.target);
    expect(targets.at(-1)).toBe(`${pullPath(t.org, PULL)}/records?heads=earlier`);
  });

  it('reads the records of the earlier heads in pages in both orders of the hub, with a search', async () => {
    const t = await taskWorld();
    t.client.on(RECORDS(t), (_body, target) => {
      if (target.includes('sort=newest'))
        return { records: [otherRecord(R4, 'local_ci', { head_sha: OLD })], next: null };
      return target.includes('before=')
        ? { records: [otherRecord(R4, 'local_ci', { head_sha: OLD })], next: null }
        : { records: [reviewRecord(R2, 1, {}, { head_sha: OLD })], next: NEXT };
    });
    const { router } = page(t, `list=records&org=${t.org}`);
    await waitFor(() => expect(screen.getByTestId('records.record').dataset.kind).toBe('local_ci'));
    fireEvent.change(screen.getByTestId('records.earlier.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(screen.getByTestId('records.record').dataset.kind).toBe('review'));
    readOn('records.earlier.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('records.record')).toHaveLength(2));
    const targets = t.client.of(RECORDS(t)).map((call) => call.target);
    expect(targets[0]).toBe(`${pullPath(t.org, PULL)}/records?heads=earlier&sort=newest`);
    expect(targets[1]).toBe(`${pullPath(t.org, PULL)}/records?heads=earlier&sort=oldest`);
    expect(targets[2]).toBe(
      `${pullPath(t.org, PULL)}/records?before=${encodeURIComponent(NEXT)}&heads=earlier&sort=oldest`,
    );
    expect(targets).toHaveLength(3);
    expect(screen.getAllByTestId('records.record').map((row) => row.dataset.kind)).toEqual(['review', 'local_ci']);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'local ci' } });
    await waitFor(() => expect(screen.getAllByTestId('records.record')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('records.earlier.all.back'));
    expect(router.state.location.pathname).toBe(PAGE_OF);
  });

  it('says a failed first read with a way to try again, and that a wrong address has no record', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on(RECORDS(t), () => {
      if (fail) throw new HubError('unavailable', 503);
      return { records: [reviewRecord(R2, 1, {}, { head_sha: OLD })], next: null };
    });
    page(t, `list=records&org=${t.org}`);
    expect(await screen.findByTestId('records.earlier.all.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('records.earlier.all.retry'));
    expect(await screen.findByTestId('records.record')).toBeVisible();
    cleanup();
    page(t, 'list=records&org=nobody');
    expect(await screen.findByTestId('records.earlier.all.empty')).toHaveTextContent('No record is kept');
    cleanup();
    page(t, `list=findings&org=${t.org}&record=none`);
    expect(await screen.findByTestId('records.findings.all.empty')).toHaveTextContent('names no findings');
  });

  it('shows everything the stored decision misses, with a search over the words and their order', async () => {
    const t = await taskWorld();
    const codes = Array.from({ length: 12 }, (_, index) => (index === 11 ? 'draft' : 'checks'));
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [], decision: decision('blocked', codes) }));
    page(t, `list=blockers&org=${t.org}`);
    await waitFor(() => expect(screen.getAllByTestId('records.decision.blocker')).toHaveLength(12));
    // its own page has no limit
    expect(t.client.of(PULL_ROUTE(t)).every((call) => !call.target.includes('?'))).toBe(true);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'is a draft' } });
    await waitFor(() => expect(screen.getAllByTestId('records.decision.blocker')).toHaveLength(1));
    cleanup();
    // in the order of the decision, or by the words; the address keeps the choice
    t.client.on(PULL_ROUTE(t), () =>
      pullAnswer({ head_records: [], decision: decision('blocked', ['draft', 'checks', 'frozen']) }),
    );
    const { router } = page(t, `list=blockers&org=${t.org}`);
    const words = () => screen.getAllByTestId('records.decision.blocker').map((row) => row.textContent!);
    await waitFor(() => expect(words()).toHaveLength(3));
    const given = words();
    const named = [...given].sort((a, b) => a.localeCompare(b, 'en'));
    expect(named).not.toEqual(given);
    fireEvent.change(screen.getByTestId('records.decision.blockers.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(words()).toEqual(named));
    expect(new URLSearchParams(router.state.location.search).get('sort')).toBe('name');
    cleanup();
    // no decision of this head, and an address without an organization
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    for (const org of [t.org, 'nobody']) {
      page(t, `list=blockers&org=${org}`);
      // the same element says "loading" until the read ends
      await waitFor(() =>
        expect(screen.getByTestId('records.decision.blockers.all.empty')).toHaveAttribute('data-status', 'ready'),
      );
      cleanup();
    }
  });

  it('shows every finding of a review, merge blockers first or in its order', async () => {
    const t = await taskWorld();
    const findings = Array.from({ length: 12 }, (_, index) => ({
      record_id: R1,
      position: index + 1,
      class: index === 11 ? 'merge_blocker' : 'hint',
      harm: index === 11 ? 'data' : null,
      todo_id: null,
    }));
    // the hub makes both orders
    t.client.on(FINDINGS(t, R1), (_body, target) =>
      findingsAnswer(
        reviewRecord(R1, 1, { merge_blocker: 1, hint: 11 }),
        target.endsWith('?order=class') ? [findings[11]!, ...findings.slice(0, 11)] : findings,
      ),
    );
    page(t, `list=findings&org=${t.org}&record=${R1}`);
    await waitFor(() => expect(screen.getAllByTestId('records.finding')).toHaveLength(12));
    const first = () => screen.getAllByTestId('records.finding')[0]!.dataset.position;
    expect(first()).toBe('12');
    cleanup();
    page(t, `list=findings&org=${t.org}&record=${R1}&sort=position`);
    await screen.findAllByTestId('records.finding');
    expect(first()).toBe('1');
    expect(t.client.of(FINDINGS(t, R1)).at(-1)!.target).toContain('?order=position');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'merge blocker' } });
    await waitFor(() => expect(screen.getAllByTestId('records.finding')).toHaveLength(1));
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

  it('offers a new assessment of the same head without a push or a new record, and nothing while nothing changed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const t = await taskWorld();
      let answer = pullAnswer({ head_records: [], decision: decision('blocked', ['checks_not_green']) });
      t.client.on(PULL_ROUTE(t), () => answer);
      features(t, { pull_records: true });
      show(t);
      expect(await screen.findByTestId('records.decision')).toHaveAttribute('data-verdict', 'blocked');
      // the same answer again: nothing is offered
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(t.client.of(PULL_ROUTE(t))).toHaveLength(2);
      expect(screen.queryByTestId('records.fresh')).toBeNull();
      // the hub assessed the same head again, with another verdict and no blocker
      answer = pullAnswer({
        head_records: [],
        decision: decision('merge', [], { assessed_at: '2026-11-26T13:00:00.000Z' }),
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(await screen.findByTestId('records.fresh')).toBeVisible();
      expect(screen.getByTestId('records.decision')).toHaveAttribute('data-verdict', 'blocked');
      fireEvent.click(screen.getByTestId('records.fresh.show'));
      await waitFor(() => expect(screen.getByTestId('records.decision')).toHaveAttribute('data-verdict', 'merge'));
      expect(screen.queryByTestId('records.decision.blocker')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('withdraws an offer once the hub is back at what the page shows', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const t = await taskWorld();
      const first = pullAnswer({ head_records: [], decision: decision('blocked', ['checks_not_green']) });
      let answer = first;
      t.client.on(PULL_ROUTE(t), () => answer);
      features(t, { pull_records: true });
      show(t);
      await screen.findByTestId('records.decision');
      answer = pullAnswer({ head_records: [], decision: decision('merge', []) });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(await screen.findByTestId('records.fresh')).toBeVisible();
      answer = first;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(screen.queryByTestId('records.fresh')).toBeNull();
      expect(screen.getByTestId('records.decision')).toHaveAttribute('data-verdict', 'blocked');
    } finally {
      vi.useRealTimers();
    }
  });

  it('drops an answer that comes after the one of a later read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const t = await taskWorld();
      const first = pullAnswer({ head_records: [], decision: decision('blocked', ['checks_not_green']) });
      const slow = held<unknown>();
      let reads = 0;
      t.client.on(PULL_ROUTE(t), () => {
        reads += 1;
        return reads === 2 ? slow.promise : first;
      });
      features(t, { pull_records: true });
      show(t);
      await screen.findByTestId('records.decision');
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS * 2);
      });
      expect(reads).toBe(3);
      await act(async () => slow.resolve(pullAnswer({ head_records: [], decision: decision('merge', []) })));
      expect(screen.queryByTestId('records.fresh')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('offers a later assessment with the same verdict and blockers, and keeps the page on a failed read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const t = await taskWorld();
      let answer: unknown = pullAnswer({ head_records: [], decision: decision('blocked', ['checks_not_green']) });
      t.client.on(PULL_ROUTE(t), () => {
        if (answer instanceof Error) throw answer;
        return answer;
      });
      features(t, { pull_records: true });
      show(t);
      await screen.findByTestId('records.decision');
      answer = new HubError('unavailable', 503);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(screen.queryByTestId('records.fresh')).toBeNull();
      expect(screen.queryByTestId('records.failed')).toBeNull();
      answer = pullAnswer({
        head_records: [],
        decision: decision('blocked', ['checks_not_green'], { assessed_at: '2026-11-26T13:00:00.000Z' }),
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(await screen.findByTestId('records.fresh')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('reads nothing again while the page is hidden, and drops a read the hiding overtook', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    // the document's own value, shadowed for this test and given back by removing the shadow
    let visibility: DocumentVisibilityState = 'visible';
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
    try {
      const t = await taskWorld();
      const slow = held<unknown>();
      let reads = 0;
      t.client.on(PULL_ROUTE(t), () => {
        reads += 1;
        return reads === 1 ? pullAnswer({ head_records: [] }) : slow.promise;
      });
      features(t, { pull_records: true });
      show(t);
      await screen.findByTestId('records.reviews.none');
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS);
      });
      expect(reads).toBe(2);
      visibility = 'hidden';
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await act(async () => slow.resolve(pullAnswer({ head_records: [reviewRecord(R1, 1, {})] })));
      expect(screen.queryByTestId('records.fresh')).toBeNull();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FRESH_MS * 2);
      });
      expect(reads).toBe(2);
    } finally {
      delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
      vi.useRealTimers();
    }
  });
});

describe('failed reads', () => {
  it('says a failed read of the pull request with "Read again", and reads it again on request', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on(PULL_ROUTE(t), () => {
      if (fail) throw new HubError('unavailable', 503);
      return pullAnswer({ head_records: [] });
    });
    features(t, { pull_records: true });
    show(t);
    expect(await screen.findByTestId('records.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('records.reviews')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('records.retry'));
    expect(await screen.findByTestId('records.reviews.none')).toBeVisible();
    expect(screen.queryByTestId('records.failed')).toBeNull();
    expect(t.client.of(PULL_ROUTE(t))).toHaveLength(2);
  });

  it('says a failed read of the findings with "Read again", and reads them again on request', async () => {
    const t = await taskWorld();
    const answer = head(t);
    t.client.on(PULL_ROUTE(t), () => answer);
    let fail = true;
    t.client.on(FINDINGS(t, R1), () => {
      if (fail) throw new HubError('unavailable', 503);
      return findingsAnswer(reviewRecord(R1, 1, { merge_blocker: 1, task_todo: 1, hint: 1 }), [
        { record_id: R1, position: 1, class: 'hint', harm: null, todo_id: null },
      ]);
    });
    features(t, { pull_records: true });
    show(t);
    const review = await screen.findByTestId('records.review');
    fireEvent.click(within(review).getByTestId('records.findings.toggle'));
    expect(await screen.findByTestId('records.findings.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('records.findings.retry'));
    expect(await screen.findByTestId('records.finding')).toHaveAttribute('data-class', 'hint');
    expect(screen.queryByTestId('records.findings.failed')).toBeNull();
    expect(t.client.of(FINDINGS(t, R1))).toHaveLength(2);
  });

  it('says a failed read of the earlier heads with "Read again" and reads them again', async () => {
    const t = await taskWorld();
    t.client.on(PULL_ROUTE(t), () => pullAnswer({ head_records: [] }));
    let fail = true;
    t.client.on(RECORDS(t), () => {
      if (fail) throw new HubError('unavailable', 503);
      return { records: [reviewRecord(R2, 1, {}, { head_sha: OLD })], next: null };
    });
    features(t, { pull_records: true });
    show(t);
    const fold = await earlier();
    expect(await within(fold).findByTestId('records.earlier.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(within(fold).getByTestId('records.earlier.retry'));
    expect(await within(fold).findByTestId('records.record')).toBeVisible();
    expect(within(fold).queryByTestId('records.earlier.failed')).toBeNull();
  });
});
