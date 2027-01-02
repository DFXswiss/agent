// U-WEB-ui-claude-items: every renderer of the tab "Claude Code" (`src/ui/claude-items/`, ADR-105 addendum of
// 2026-12-02) in the task page, with each of its forms – the platform's own items as Claude Code gives them to its own
// (operations, work VM jobs and states, test runs, the dedicated Mac, the browser, the waiting card, the model access
// notice), file changes and their folds, single tool calls and hook decisions, prompts that were withdrawn, the
// header of a session without model or version, an earlier start that failed, the session states, the queue's actions,
// an empty and an unverifiable protocol. The look of each kind is fixed by `claude-look.test.tsx`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeAll, describe, expect, it } from 'vitest';
import { SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import type { TimelineItem } from '../../src/core/chat/timeline';
import { formatTime } from '../../src/core/encoding/time';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setGithub } from '../../src/core/store/slices/github';
import { type OperationRow, putOperations } from '../../src/core/store/slices/operations';
import { putQueue } from '../../src/core/store/slices/queue';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import { FoldedLines } from '../../src/ui/claude-items/parts/common';
import { CLIP_CHARS } from '../../src/ui/lists/Clipped';
import { chatItems, claudeItems } from '../../src/ui/registries/chat-items';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { ClaudeLine, DetailedContext } from '../../src/ui/task-tabs/terminal/look';
import { TerminalTab } from '../../src/ui/task-tabs/terminal/TerminalTab';
import { CLAUDE } from '../../src/ui/task-tabs/terminal/theme';
import { BROWSER, BROWSER2, state as browserState } from '../core/browser/world';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';

/** The chat reads newest first (the DFX Work design's conversation card): its rows in the order they happened. */
const oldestFirst = <T,>(nodes: readonly T[]): T[] => [...nodes].reverse();

const OP = '0190f000-0000-7000-8000-0000000000b1';
const OP2 = '0190f000-0000-7000-8000-0000000000b2';
const EARLIER = '0190f000-0000-7000-8000-0000000000a0';

beforeAll(async () => {
  // the browser item is a lazy chunk: loaded once here
  await import('../../src/ui/browser/ClaudeState');
});

/** The task page on its tab "Claude Code" (`?tab=terminal`). */
async function tab(
  options: {
    session?: Record<string, unknown>;
    task?: Record<string, unknown>;
    sessions?: Record<string, unknown>[];
    member?: boolean;
    noSession?: boolean;
    /** The task page at the orchestrator's address `/orchestrator` while this org is selected (ADR-763 §3a). */
    hostedWhile?: string;
    locale?: 'en' | 'de';
  } = {},
) {
  const t = await taskWorld({ member: options.member ?? false });
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, { state: 'idle', ...options.task }),
    sessions: [
      ...(options.noSession === true
        ? []
        : [{ session: sessionRow(t, { state: 'idle', ...options.session }), transitions: [] }]),
      ...(options.sessions ?? []).map((session) => ({ session: sessionRow(t, session), transitions: [] })),
    ],
  }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
  t.client.on('GET /v1/me/credentials', () => ({ credentials: [] }));
  if (options.hostedWhile === undefined) {
    mount(
      t,
      [{ path: '/o/:org/t/:task', element: <TaskScreen /> }],
      `/o/${t.org}/t/${TASK}?tab=terminal`,
      options.locale,
    );
  } else {
    setActiveOrg(t.store, options.hostedWhile);
    mount(
      t,
      [{ path: '/orchestrator', element: <TaskScreen taskId={TASK} back="/app" /> }],
      '/orchestrator?tab=terminal',
    );
  }
  await screen.findByTestId('task.terminal');
  return t;
}

const put = (t: TaskWorld, ...entries: EventEntry[]) => act(() => putEvents(t.store, t.wg, entries));
const event = (t: TaskWorld, kind: string, body: unknown, ts = '2026-11-21T12:00:05.000Z') =>
  verified(t, kind, body, { session: MAIN, ts });
const protocol = () => within(screen.getByTestId('task.terminal.protocol'));
const items = (kind: string) =>
  protocol()
    .getAllByTestId('chat.item')
    .filter((item) => item.dataset.kind === kind);
const bullet = (element: HTMLElement) => within(element).getAllByTestId('claude.bullet')[0]!.style.color;
const rgb = (hex: string) => `rgb(${[1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16)).join(', ')})`;

function opRow(t: TaskWorld, overrides: Partial<OperationRow> = {}): OperationRow {
  return {
    operation_id: OP,
    org_id: t.org,
    wg_id: t.wg,
    task_id: TASK,
    session_id: MAIN,
    device_id: 'd1',
    actor_id: t.me.id,
    type: 'github.create_pull_request',
    state: 'executing',
    error_code: null,
    retryable: false,
    duplicate_of: null,
    attempt: 1,
    params_event_id: null,
    result_event_id: null,
    created_at: '2026-11-21T12:00:01.000Z',
    decided_at: null,
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

let opSeq = 900;
function opEvent(t: TaskWorld, kind: string, body: unknown, op = OP, author = 'd1'): EventEntry {
  const s = opSeq++;
  const header = { id: `o${s}`, kind, ref: op, author, task: TASK, session: MAIN, ts: '2026-11-21T12:00:05.000Z' };
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: s,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body,
  };
}
const both = (t: TaskWorld, id: string, type: string, params: unknown, result: unknown, status = 'succeeded') => [
  opEvent(t, 'operation.params', { operation_id: id, type, params }, id),
  opEvent(t, 'operation.result', { operation_id: id, status, result }, id),
];

describe('platform operations in the form of a tool call', () => {
  it('draws type, subject, state, facts, duplicates, errors, renames and the end of each operation', async () => {
    const t = await tab();
    act(() => {
      putOperations(t.store, [
        opRow(t, { state: 'duplicate', duplicate_of: OP2, triggered_by: t.me.id } as Partial<OperationRow>),
        opRow(t, { operation_id: OP2, type: 'github.comment', state: 'failed', error_code: 'repo_not_allowed' }),
        opRow(t, { operation_id: 'op-3', type: 'task.set_title', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-6', type: 'custom.thing', state: 'accepted' }),
        opRow(t, { operation_id: 'op-7', type: 'github.push', state: 'accepted' }),
      ]);
      putEvents(t.store, t.wg, [
        opEvent(t, 'operation.params', {
          operation_id: OP,
          type: 'github.create_pull_request',
          params: { repo: 'dfx/agent', head: 'feat', base: 'main', title: 'Add x' },
        }),
        opEvent(
          t,
          'operation.params',
          { operation_id: OP2, type: 'github.comment', params: { repo: 'a/b', number: 2, body: 'x' } },
          OP2,
        ),
        opEvent(
          t,
          'operation.result',
          {
            operation_id: OP2,
            status: 'failed',
            error: { code: 'repo_not_allowed', message: 'Next step: allow a/b.' },
          },
          OP2,
        ),
        ...both(t, 'op-3', 'task.set_title', { title: 'Better title' }, {}),
        opEvent(t, 'operation.params', { operation_id: 'op-6', type: 'custom.thing', params: {} }, 'op-6'),
        opEvent(
          t,
          'operation.params',
          { operation_id: 'op-7', type: 'github.push', params: {} },
          'op-7',
          'someone-else',
        ),
        opEvent(t, 'operation.result', { operation_id: 'op-9', status: 7 }, 'op-9'),
        opEvent(t, 'operation.result', { status: 'failed' }, 'op-10'),
        opEvent(t, 'operation.params', { type: 'x' }, 'op-11'),
      ]);
    });
    const cards = await screen.findAllByTestId('operation.card');
    const by = (id: string) => cards.find((card) => card.dataset.operation === id)!;
    expect(within(by(OP)).getByTestId('operation.type')).toHaveTextContent('Create pull request');
    expect(within(by(OP)).getByTestId('operation.subject')).toHaveTextContent('(dfx/agent');
    expect(within(by(OP)).getByTestId('operation.duplicate-of')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}?tab=operations&op=${OP2}`,
    );
    expect(within(by(OP)).getByTestId('operation.triggered-by')).toHaveTextContent('Triggered by you');
    expect(within(by(OP)).getByTestId('operation.open')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}?tab=operations&op=${OP}`,
    );
    expect(bullet(by(OP))).toBe(rgb(CLAUDE.inactive));
    expect(bullet(by(OP2))).toBe(rgb(CLAUDE.error));
    expect(within(by(OP2)).getByTestId('operation.error')).toHaveTextContent('Error: Repository not allowed');
    expect(within(by(OP2)).getByTestId('operation.error').querySelector('[data-code]')).toHaveAttribute(
      'data-code',
      'repo_not_allowed',
    );
    expect(within(by(OP2)).getByTestId('operation.error.message')).toHaveTextContent('Next step: allow a/b.');
    expect(within(by('op-3')).getByTestId('operation.renamed')).toHaveTextContent('Renamed by session');
    expect(within(by('op-3')).getByTestId('operation.fact')).toHaveTextContent('New title: Better title');
    expect(bullet(by('op-3'))).toBe(rgb(CLAUDE.success));
    expect(within(by('op-6')).getByTestId('operation.type')).toHaveTextContent('custom.thing');
    expect(within(by('op-7')).getByTestId('operation.params.unverifiable')).toHaveTextContent('header_invalid');
    // the end of an operation, as Claude Code reports a finished background task
    const ends = screen.getAllByTestId('chat.operation-result');
    expect(ends.map((end) => end.dataset.status)).toEqual(['failed', 'succeeded']);
    expect(ends[0]).toHaveTextContent('Comment finished: Failed');
    expect(bullet(ends[0]!)).toBe(rgb(CLAUDE.error));
    expect(screen.getAllByTestId('chat.operation.invalid')).toHaveLength(3);
  });

  it('says of a result the hub removed that it is no longer stored, and since when (ADR-3022)', async () => {
    const t = await tab();
    act(() => {
      putOperations(t.store, [
        opRow(t, {
          type: 'dfx.debug',
          state: 'succeeded',
          expired_contents: { removed_at: '2026-12-05T10:00:00.000Z', parts: ['result'] },
        }),
      ]);
      putEvents(t.store, t.wg, [
        opEvent(t, 'operation.params', { operation_id: OP, type: 'dfx.debug', params: { table: 'asset' } }),
      ]);
    });
    const card = within(await screen.findByTestId('operation.card'));
    expect(card.getByTestId('operation.expired')).toHaveTextContent(/The result is no longer stored: .*2026/);
  });

  it('draws ten entries and comments and leads to the list page of the result', async () => {
    const t = await tab();
    const eleven = Array.from({ length: 11 }, (_, n) => n);
    act(() => {
      putOperations(t.store, [
        opRow(t, { operation_id: 'op-1', type: 'github.list_issues', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-2', type: 'github.get_issue', state: 'succeeded' }),
      ]);
      putEvents(t.store, t.wg, [
        ...both(
          t,
          'op-1',
          'github.list_issues',
          { repo: 'dfx/agent' },
          {
            issues: eleven.map((n) => ({
              number: 20 - n,
              title: `Issue ${n}`,
              state: 'open',
              author: 'octo',
              labels: n === 0 ? eleven.map((m) => `label-${m}`) : [],
              url: `https://github.com/dfx/agent/issues/${20 - n}`,
            })),
            next_page: null,
            truncated: false,
          },
        ),
        ...both(
          t,
          'op-2',
          'github.get_issue',
          { repo: 'dfx/agent', number: 4 },
          { number: 4, title: 'T', body: '', comments: eleven.map((n) => ({ id: n + 1, body: `Comment ${n}` })) },
        ),
      ]);
    });
    const cards = await screen.findAllByTestId('operation.card');
    const by = (id: string) => within(cards.find((card) => card.dataset.operation === id)!);
    expect(by('op-1').getAllByTestId('operation.entry')).toHaveLength(10);
    expect(by('op-1').getAllByTestId('operation.entry.label')).toHaveLength(10);
    const labels = by('op-1').getByRole('link', { name: 'All labels of #20' });
    expect(labels.getAttribute('href')).toMatch(/\/operations\/op-1\/result\?labels=20$/);
    const list = by('op-1').getByTestId('operation.listing.show-all');
    expect(list).toHaveTextContent(/^Show all$/);
    expect(list.getAttribute('href')).toMatch(/\/operations\/op-1\/result$/);
    expect(by('op-2').getByTestId('operation.issue.comments')).not.toHaveTextContent('Comment 10');
    const comments = by('op-2').getByTestId('operation.issue.show-all');
    expect(comments).toHaveTextContent(/^Show all$/);
    expect(comments.getAttribute('href')).toMatch(/\/operations\/op-2\/result$/);
  });

  it('draws listed issues and pull requests, a read issue and an unverifiable result as lines', async () => {
    const t = await tab();
    const issue = (number: number, title: string, extra: Record<string, unknown> = {}) => ({
      number,
      title,
      state: 'open',
      state_reason: null,
      author: 'octo',
      labels: [],
      assignees: [],
      comments: 0,
      created_at: '2026-11-20T10:00:00Z',
      updated_at: '2026-11-20T10:00:00Z',
      closed_at: null,
      url: `https://github.com/dfx/agent/issues/${number}`,
      ...extra,
    });
    act(() => {
      putOperations(t.store, [
        opRow(t, { operation_id: 'op-1', type: 'github.list_issues', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-2', type: 'github.list_pull_requests', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-3', type: 'github.list_issues', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-4', type: 'github.get_issue', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-5', type: 'github.get_issue', state: 'succeeded' }),
        opRow(t, { operation_id: 'op-6', type: 'github.get_issue', state: 'succeeded' }),
        opRow(t, { operation_id: OP, state: 'succeeded' }),
      ]);
      putEvents(t.store, t.wg, [
        ...both(
          t,
          'op-1',
          'github.list_issues',
          { repo: 'dfx/agent' },
          {
            issues: [
              issue(4, 'Login fails', { labels: ['bug', 'p1'] }),
              issue(3, 'Closed one', { state: 'closed', url: 'javascript:alert(1)', author: null }),
            ],
            next_page: 2,
            truncated: true,
          },
        ),
        ...both(
          t,
          'op-2',
          'github.list_pull_requests',
          { repo: 'dfx/agent' },
          {
            pull_requests: [
              {
                number: 7,
                title: 'Draft PR',
                state: 'open',
                draft: true,
                author: 'octo',
                head: 'feat',
                base: 'main',
                created_at: '2026-11-20T10:00:00Z',
                updated_at: '2026-11-20T10:00:00Z',
                url: 'https://github.com/dfx/agent/pull/7',
              },
            ],
            next_page: null,
            truncated: false,
          },
        ),
        ...both(
          t,
          'op-3',
          'github.list_issues',
          { repo: 'dfx/other' },
          { issues: [], next_page: null, truncated: false },
        ),
        ...both(
          t,
          'op-4',
          'github.get_issue',
          { repo: 'dfx/agent', number: 4 },
          {
            ...issue(4, 'Login fails', { state: 'closed', state_reason: 'completed' }),
            body: 'Steps:\n1. open',
            pull_request: false,
            comments_total: 3,
            comments: [
              { id: 11, author: 'alice', body: 'Seen it too', created_at: '2026-11-21T09:00:00Z' },
              { id: 12, body: 'anon' },
            ],
            comments_next_page: 2,
            truncated: false,
          },
        ),
        ...both(
          t,
          'op-5',
          'github.get_issue',
          { repo: 'dfx/agent', number: 7 },
          {
            ...issue(7, 'A pull request', { author: null }),
            body: null,
            pull_request: true,
            comments_total: 0,
            comments: [],
            comments_next_page: null,
            truncated: true,
          },
        ),
        ...both(
          t,
          'op-6',
          'github.get_issue',
          { repo: 'dfx/agent', number: 8 },
          { number: 8, title: 'T', body: '', comments: [] },
        ),
        opEvent(t, 'operation.params', {
          operation_id: OP,
          type: 'github.create_pull_request',
          params: { repo: 'dfx/agent', head: 'feat', base: 'main', title: 'Add x' },
        }),
        { ...opEvent(t, 'operation.result', null), status: 'unverifiable', code: 'signature_invalid', header: null },
      ]);
    });
    const cards = await screen.findAllByTestId('operation.card');
    const by = (id: string) => within(cards.find((card) => card.dataset.operation === id)!);
    const entries = by('op-1').getAllByTestId('operation.entry');
    expect(entries[0]).toHaveTextContent('#4 Login fails bug p1 octo');
    expect(within(entries[0]!).getByRole('link')).toHaveAttribute('href', 'https://github.com/dfx/agent/issues/4');
    expect(within(entries[1]!).queryByRole('link')).toBeNull();
    expect(within(entries[1]!).getByTestId('operation.entry.state')).toHaveTextContent('(closed)');
    expect(by('op-1').getByTestId('operation.listing.next')).toHaveTextContent('More on page 2.');
    expect(by('op-1').getByTestId('operation.truncated')).toBeInTheDocument();
    expect(by('op-2').getByTestId('operation.entry.draft')).toHaveTextContent('(draft)');
    expect(by('op-3').getByTestId('operation.listing.empty')).toHaveTextContent('No issues.');
    expect(by('op-4').getByTestId('operation.issue')).toHaveTextContent('octo · completed');
    expect(by('op-4').getByTestId('operation.issue.body')).toHaveTextContent('Steps: 1. open');
    expect(by('op-4').getByTestId('operation.issue.comments-count')).toHaveTextContent('Comments: 2 of 3');
    expect(by('op-4').getByTestId('operation.issue.comments')).toHaveTextContent('alice 2026-11-21 Seen it too ? anon');
    expect(by('op-4').getByTestId('operation.issue.next')).toHaveTextContent('More comments on page 2.');
    expect(by('op-5').getByTestId('operation.issue')).toHaveTextContent('This number is a pull request.');
    expect(by('op-5').getByTestId('operation.truncated')).toBeInTheDocument();
    expect(by('op-6').queryByTestId('operation.issue.body')).toBeNull();
    expect(by(OP).getByTestId('operation.result.unverifiable')).toHaveTextContent('signature_invalid');
  });
});

describe('work VM jobs and states, test runs, the dedicated Mac and the browser', () => {
  const job = (overrides: Record<string, unknown> = {}) => ({
    workvm_id: 'wvm-0123abcd',
    job_id: 'j-0123456789ab',
    kind: 'exec',
    command: 'make test',
    state: 'running',
    exit_code: null,
    started_at: '2026-11-21T12:00:01.000Z',
    ended_at: null,
    duration_ms: 0,
    output: 'line 1\n',
    output_bytes: 7,
    ...overrides,
  });
  const vm = (overrides: Record<string, unknown> = {}) => ({
    workvm_id: 'wvm-0123abcd',
    state: 'created',
    scope: 'session',
    size: 'standard',
    cpus: 4,
    memory_mib: 8192,
    disk_gib: 50,
    implicit: false,
    reason: null,
    started_at: '2026-11-21T12:00:00.000Z',
    ended_at: null,
    runtime_ms: 0,
    ...overrides,
  });
  const resources = (declared: boolean) => ({
    declared: declared ? { cpus: 8, memory_mib: 16384, disk_gib: null, sources: ['ci.sh:2'] } : null,
    size: declared ? 'large' : 'standard',
    reason: declared ? 'declared' : 'not_declared',
    message: 'm',
  });

  it('draws jobs as shell commands with their state, size, output and log', async () => {
    const t = await tab();
    put(
      t,
      event(t, 'workvm.run', (({ output: _, ...running }) => running)(job())),
      event(
        t,
        'workvm.run',
        job({ job_id: 'j-0123456789ac', state: 'exited', exit_code: 0, duration_ms: 1500, resources: resources(true) }),
      ),
      event(
        t,
        'workvm.run',
        job({
          job_id: 'j-0123456789ad',
          state: 'exited',
          exit_code: 2,
          duration_ms: 10,
          output: 'a\nb\nc\nd\ne\n',
          output_bytes: 9000,
          resources: resources(false),
          log: { object_id: '0190f000-0000-7000-8000-00000000f001', bytes: 9000, stored_bytes: 9000, truncated: false },
        }),
      ),
      event(
        t,
        'workvm.run',
        job({ job_id: 'j-0123456789ae', state: 'killed', exit_code: null, output: '\n', output_bytes: 1 }),
      ),
      event(
        t,
        'workvm.run',
        (({ output: _, ...stored }) => stored)(
          job({ job_id: 'j-0123456789af', state: 'killed', exit_code: null, output_bytes: 40, command: '' }),
        ),
      ),
      event(t, 'workvm.run', { odd: true }),
    );
    const runs = screen.getAllByTestId('chat.workvm.run');
    expect(runs.map((run) => bullet(run))).toEqual([
      rgb(CLAUDE.inactive),
      rgb(CLAUDE.success),
      rgb(CLAUDE.error),
      rgb(CLAUDE.error),
      rgb(CLAUDE.error),
    ]);
    expect(within(runs[0]!).getByTestId('chat.workvm.run.command')).toHaveTextContent('(make test)');
    expect(within(runs[0]!).getByTestId('chat.workvm.run.state')).toHaveTextContent('Running');
    // a running job without stored output says nothing about it yet
    expect(within(runs[0]!).queryByTestId('chat.workvm.run.not-stored')).toBeNull();
    expect(within(runs[0]!).queryByTestId('chat.workvm.run.no-output')).toBeNull();
    expect(within(runs[1]!).getByTestId('chat.workvm.resources').style.color).toBe(rgb(CLAUDE.inactive));
    expect(within(runs[2]!).getByTestId('chat.workvm.resources').style.color).toBe(rgb(CLAUDE.warning));
    expect(within(runs[2]!).getByTestId('chat.workvm.run.tail')).toBeInTheDocument();
    // the output folds after three lines, as Claude Code folds it, and opens on a click
    expect(within(runs[2]!).getByTestId('chat.workvm.run.text')).toHaveTextContent('a b c');
    fireEvent.click(within(runs[2]!).getByTestId('chat.workvm.run.text.expand'));
    expect(within(runs[2]!).getByTestId('chat.workvm.run.text')).toHaveTextContent('a b c d e');
    // output of white space only is no output, as Claude Code shows it
    expect(within(runs[3]!).getByTestId('chat.workvm.run.no-output')).toBeInTheDocument();
    expect(within(runs[3]!).queryByTestId('chat.workvm.run.text')).toBeNull();
    // a job as the hub stores it since 2026-12-12: no output kept
    expect(within(runs[4]!).getByTestId('chat.workvm.run.not-stored')).toBeInTheDocument();
    expect(within(runs[4]!).getByTestId('chat.workvm.run.command')).toHaveTextContent('(command not stored)');
    expect(within(runs[4]!).queryByTestId('chat.workvm.run.no-output')).toBeNull();
    expect(protocol().getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });

  it('draws work VM states as dim status lines', async () => {
    const t = await tab();
    put(
      t,
      event(t, 'workvm.state', vm()),
      event(t, 'workvm.state', vm({ state: 'stopped', reason: 'idle', runtime_ms: 65_000 })),
      event(t, 'workvm.state', 'odd'),
    );
    const states = screen.getAllByTestId('chat.workvm.state');
    expect(states[0]).toHaveTextContent('✻ Work VM created');
    expect(states[1]).toHaveTextContent('1 min');
    expect(protocol().getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });

  it('draws test runs as shell commands with their summary, state, reason, size, output and log', async () => {
    const t = await tab();
    const run = (overrides: Record<string, unknown> = {}) => ({
      run_id: 'tr-0123456789ab',
      operation_id: '0190f000-0000-7000-8000-00000000c009',
      kind: 'unit',
      command: 'npm test',
      cwd: '/workspace',
      size: 'standard',
      state: 'failed',
      exit_code: 1,
      started_at: '2026-11-21T12:00:00.000Z',
      ended_at: '2026-11-21T12:01:00.000Z',
      duration_ms: 60_000,
      ready_ms: 4_000,
      summary: { passed: 12, failed: 3, skipped: null, errors: null },
      log: null,
      tail: 'FAIL a.test.ts\n',
      reason: null,
      ...overrides,
    });
    put(
      t,
      event(t, 'test.run', run({ resources: resources(false) })),
      event(
        t,
        'test.run',
        run({
          run_id: 'tr-0123456789ac',
          state: 'running',
          exit_code: null,
          ended_at: null,
          ready_ms: 0,
          summary: null,
          tail: ' \n',
          log: { object_id: '0190f000-0000-7000-8000-00000000f002', bytes: 3, stored_bytes: 3, truncated: false },
        }),
      ),
      event(
        t,
        'test.run',
        run({ run_id: 'tr-0123456789ad', state: 'error', summary: null, reason: 'start_failed', exit_code: null }),
      ),
      event(
        t,
        'test.run',
        run({
          run_id: 'tr-0123456789ae',
          state: 'passed',
          exit_code: 0,
          summary: { passed: 2, failed: 0, skipped: null, errors: null },
        }),
      ),
      event(
        t,
        'test.run',
        (({ tail: _, ...stored }) => stored)(
          run({
            run_id: 'tr-0123456789af',
            state: 'error',
            summary: null,
            reason: 'start_failed',
            exit_code: null,
            command: '',
          }),
        ),
      ),
      event(
        t,
        'test.run',
        (({ tail: _, ...running }) => running)(
          run({
            run_id: 'tr-0123456789b0',
            state: 'running',
            exit_code: null,
            ended_at: null,
            summary: null,
            log: null,
          }),
        ),
      ),
      event(t, 'test.run', 7),
    );
    const runs = screen.getAllByTestId('chat.test.run');
    expect(runs.map((item) => bullet(item))).toEqual([
      rgb(CLAUDE.error),
      rgb(CLAUDE.inactive),
      rgb(CLAUDE.error),
      rgb(CLAUDE.success),
      rgb(CLAUDE.error),
      rgb(CLAUDE.inactive),
    ]);
    expect(within(runs[0]!).getByTestId('chat.test.run.summary').style.color).toBe(rgb(CLAUDE.error));
    expect(within(runs[0]!).getByTestId('chat.test.run.state')).toHaveTextContent('Failed');
    expect(within(runs[0]!).getByTestId('chat.test.run.text')).toHaveTextContent('FAIL a.test.ts');
    expect(within(runs[0]!).getByTestId('chat.workvm.resources')).toBeInTheDocument();
    // a tail of white space only is no tail
    expect(within(runs[1]!).getByTestId('chat.test.run.no-tail')).toBeInTheDocument();
    expect(within(runs[1]!).queryByTestId('chat.test.run.text')).toBeNull();
    expect(within(runs[1]!).queryByTestId('chat.test.run.summary')).toBeNull();
    // a run as the hub stores it since 2026-12-12: no tail kept
    expect(within(runs[4]!).getByTestId('chat.test.run.not-stored')).toBeInTheDocument();
    expect(within(runs[4]!).getByTestId('chat.test.run.command')).toHaveTextContent('(command not stored)');
    expect(within(runs[4]!).queryByTestId('chat.test.run.no-tail')).toBeNull();
    // a running run without stored tail says nothing about it yet
    expect(within(runs[5]!).queryByTestId('chat.test.run.not-stored')).toBeNull();
    expect(within(runs[5]!).queryByTestId('chat.test.run.no-tail')).toBeNull();
    expect(within(runs[2]!).getByTestId('chat.test.run.reason')).toBeInTheDocument();
    expect(within(runs[3]!).getByTestId('chat.test.run.summary').style.color).toBe('');
    expect(protocol().getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });

  it('draws the dedicated Mac with its box, reservation, runtime and erasure', async () => {
    const t = await tab();
    const mac = (overrides: Record<string, unknown> = {}) => ({
      mac_id: 'mac-0123abcd',
      state: 'assigned',
      scope: 'task',
      purpose: 'Build the iOS app',
      box: 'mini-01',
      model: 'Mac mini (M6)',
      chip: 'Apple M6',
      position: null,
      reason: null,
      until: '2026-11-26T22:00:00.000Z',
      started_at: '2026-11-26T18:00:00.000Z',
      ended_at: null,
      runtime_ms: 0,
      ...overrides,
    });
    put(
      t,
      event(t, 'mac.state', mac()),
      event(
        t,
        'mac.state',
        mac({
          state: 'released',
          reason: 'released',
          until: null,
          runtime_ms: 3_600_000,
          ended_at: '2026-11-26T19:00:00.000Z',
        }),
      ),
      event(
        t,
        'mac.state',
        mac({ state: 'waiting', box: null, model: null, chip: null, position: 2, reason: 'erasing', until: null }),
      ),
      event(t, 'mac.state', mac({ state: 'assigned', box: 'mini-02', model: null, chip: null, until: null })),
      event(t, 'mac.state', null),
    );
    const macs = screen.getAllByTestId('chat.mac.state');
    expect(bullet(macs[0]!)).toBe(rgb(CLAUDE.success));
    expect(macs[0]).toHaveTextContent('mini-01');
    expect(macs[0]).toHaveTextContent('Build the iOS app');
    expect(bullet(macs[1]!)).toBe(rgb(CLAUDE.inactive));
    expect(macs[1]!.textContent).toContain('erased');
    expect(within(macs[2]!).getByTestId('chat.mac.state.title')).toHaveTextContent('place 2');
    expect(macs[3]).toHaveTextContent('mini-02');
    expect(protocol().getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });

  it('draws browser sessions with their page, actions, countdown and "Watch live"', async () => {
    const t = await tab();
    put(
      t,
      event(t, 'browser.state', browserState({ actions: 3 })),
      event(
        t,
        'browser.state',
        browserState({
          browser_id: BROWSER2,
          state: 'starting',
          implicit: true,
          operation_id: null,
          workvm_id: null,
          url: null,
          ready_ms: null,
          opened_at: null,
        }),
        new Date(Date.now() - 1000).toISOString(),
      ),
      event(
        t,
        'browser.state',
        browserState({ browser_id: 'br-0000000000c3', state: 'closed', reason: null, url: '' }),
      ),
      verified(t, 'browser.state', browserState({ browser_id: 'br-0000000000c4' }), { session: '' }),
      event(t, 'browser.state', 'odd'),
    );
    await waitFor(() => expect(screen.getAllByTestId('chat.browser.state')).toHaveLength(4));
    const order = [BROWSER, BROWSER2, 'br-0000000000c3', 'br-0000000000c4'];
    const states = screen
      .getAllByTestId('chat.browser.state')
      .sort((a, b) => order.indexOf(a.dataset.browser!) - order.indexOf(b.dataset.browser!));
    expect(bullet(states[0]!)).toBe(rgb(CLAUDE.success));
    expect(states[0]).toHaveTextContent('Actions: 3');
    expect(within(states[0]!).getByTestId('browser.watch')).toHaveAttribute(
      'href',
      `/o/${t.org}/s/${MAIN}?tab=browser`,
    );
    expect(states[1]).toHaveTextContent('Opened by a browser tool');
    expect(states[1]).toHaveTextContent('Starting for');
    expect(within(states[2]!).getByTestId('browser.record.open')).toBeInTheDocument();
    expect(within(states[3]!).queryByTestId('browser.watch')).toBeNull();
    expect(protocol().getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });

  it("leads into the task's org on the orchestrator page while another org is selected (ADR-763 §3a)", async () => {
    // the real task page at `/orchestrator`: its task's org comes from the page, not from the address or the selection
    const t = await tab({ hostedWhile: '0190f000-0000-7000-8000-0000000000dd' });
    put(t, event(t, 'browser.state', browserState({ actions: 1 })));
    const watch = await screen.findByTestId('browser.watch');
    expect(watch).toHaveAttribute('href', `/o/${t.org}/s/${MAIN}?tab=browser`);
  });
});

describe("the waiting card and the model access notice in Claude Code's manner", () => {
  const OPW = '0193002d-0000-7000-8000-000000000051';
  const waiting = (overrides: Record<string, unknown> = {}) => ({
    state: 'waiting',
    waiting_for: 'github_connection',
    operation_id: OPW,
    operation_type: 'github.list_issues',
    repo: 'example-org/example-repo',
    until: formatTime(Date.now() + 14 * 60_000),
    ...overrides,
  });
  const meta = (t: TaskWorld, author: string) =>
    verified(t, 'task.meta', { title: 'T' }, { author, ts: formatTime(Date.now() - 9000) });

  it("asks its addressee to connect GitHub with the controls of the chat's card, and tells everybody else", async () => {
    const t = await tab();
    put(
      t,
      meta(t, t.me.id),
      verified(t, 'session.status', waiting(), {
        session: MAIN,
        ts: formatTime(Date.now() - 5000),
        author: t.devices[0]!.id,
      }),
    );
    const card = await screen.findByTestId('waiting.card');
    expect(card).toHaveAttribute('data-status', 'open');
    expect(card).toHaveAttribute('data-owner', 'true');
    expect(bullet(card)).toBe(rgb(CLAUDE.warning));
    expect(within(card).getByTestId('waiting.repo')).toHaveTextContent('example-org/example-repo');
    expect(within(card).getByTestId('waiting.until')).toHaveTextContent('14');
    expect(within(card).getByTestId('github.connect')).toBeInTheDocument();
  });

  it('names the addressee for everybody else and turns into a dim line once it is over', async () => {
    const t = await tab({ member: true });
    put(
      t,
      meta(t, t.ada.id),
      verified(t, 'session.status', waiting({ repo: null, operation_id: OPW }), {
        session: MAIN,
        ts: formatTime(Date.now() - 5000),
        author: t.devices[0]!.id,
      }),
      verified(t, 'session.status', waiting({ operation_id: '0193002d-0000-7000-8000-000000000052' }), {
        session: MAIN,
        ts: formatTime(Date.now() - 4000),
        author: t.devices[0]!.id,
      }),
    );
    const card = await screen.findByTestId('waiting.card');
    expect(card).toHaveAttribute('data-owner', 'false');
    expect(within(card).getByTestId('waiting.other')).toBeInTheDocument();
    expect(within(card).queryByTestId('waiting.repo')).not.toBeNull();
    act(() => {
      putOperations(t.store, [
        opRow(t, { operation_id: OPW, type: 'github.list_issues', state: 'succeeded' }),
        opRow(t, {
          operation_id: '0193002d-0000-7000-8000-000000000052',
          type: 'github.list_issues',
          state: 'succeeded',
        }),
      ]);
    });
    await waitFor(() => expect(screen.getByTestId('waiting.card')).toHaveAttribute('data-status', 'done'));
    expect(screen.getByTestId('waiting.card')).toHaveTextContent('✻');
  });

  it('asks the owner for model access with the link to the settings; others see that the owner was asked', async () => {
    await tab({ session: { state: 'failed', state_reason: 'model_access_unavailable' } });
    const notice = await screen.findByTestId('chat.model-access');
    expect(bullet(notice)).toBe(rgb(CLAUDE.warning));
    expect(within(notice).getByTestId('chat.model-access.connect')).toHaveAttribute('href', '/subscriptions/access');
    const other = await tab({
      session: { state: 'failed', state_reason: 'model_access_unavailable' },
      task: { owner_id: 'someone' },
    });
    expect(other).toBeDefined();
    expect(
      within(screen.getAllByTestId('chat.model-access').at(-1)!).queryByTestId('chat.model-access.connect'),
    ).toBeNull();
  });
});

describe('file changes, tool calls and hooks', () => {
  const patch = (rows: number) =>
    `--- a/big.ts\n+++ b/big.ts\n@@ -1,${rows} +1,${rows} @@\n${Array.from({ length: rows }, (_, i) => `-old ${i}\n+new ${i}`).join('\n')}\n`;

  it('draws events stored with a patch as stored: a removal, a long diff folded, a long new file, an empty diff', async () => {
    const t = await tab();
    put(
      t,
      event(t, 'session.file', { path: 'a.ts', op: 'edit', patch: '--- a/a.ts\n+++ b/a.ts\n@@ -3,1 +2,0 @@\n-x\n' }),
      event(t, 'session.output', { text: '1' }),
      event(t, 'session.file', { path: 'big.ts', op: 'edit', patch: patch(30) }),
      event(t, 'session.output', { text: '2' }),
      event(t, 'session.file', {
        path: 'new.md',
        op: 'write',
        patch: `--- /dev/null\n+++ b/new.md\n@@ -0,0 +1,12 @@\n${Array.from({ length: 12 }, (_, i) => `+l${i}`).join('\n')}\n`,
      }),
      event(t, 'session.output', { text: '3' }),
      event(t, 'session.file', { path: 'mode.sh', op: 'edit', patch: '--- a/mode.sh\n+++ b/mode.sh\n' }),
      event(t, 'session.output', { text: '4' }),
      event(t, 'session.file', { path: 'gone.ts', op: 'delete', patch: '--- a/gone.ts\n+++ /dev/null\n' }),
    );
    const files = screen.getAllByTestId('chat.file');
    expect(within(files[0]!).getByTestId('claude.file.summary')).toHaveTextContent('Removed 1 line');
    // 60 rows fold after 50 into Claude Code's "… +10 lines (ctrl+o to expand)", which opens them
    expect(within(files[1]!).getAllByTestId('claude.diff.row')).toHaveLength(50);
    expect(within(files[1]!).getByTestId('claude.file.more')).toHaveTextContent('… +10 lines (ctrl+o to expand)');
    fireEvent.click(within(files[1]!).getByTestId('claude.file.more'));
    expect(within(files[1]!).getAllByTestId('claude.diff.row')).toHaveLength(60);
    expect(files[2]).toHaveTextContent('Write(new.md)');
    expect(within(files[2]!).getByTestId('claude.file.summary')).toHaveTextContent('Wrote 12 lines to new.md');
    expect(within(files[2]!).getAllByTestId('claude.diff.row')).toHaveLength(10);
    expect(files[3]).toHaveTextContent('Updated mode.sh');
    expect(files[4]).toHaveTextContent('Deleted gone.ts');
    expect(within(files[4]!).queryByTestId('claude.diff.row')).toBeNull();
  });

  it('draws a delete, a change, a written file and a stored change with its patch, and groups a run', async () => {
    const t = await tab();
    const file = (path: string, op: string, extra: Record<string, unknown> = {}) =>
      event(t, 'session.file', { path, op, sha256: 'a'.repeat(64), size: 3, ...extra });
    put(
      t,
      event(t, 'session.file', { path: 'gone.ts', op: 'delete', sha256: null, size: null }),
      event(t, 'session.output', { text: '1' }),
      file('blob.bin', 'edit'),
      event(t, 'session.output', { text: '2' }),
      file('new.md', 'write'),
      event(t, 'session.output', { text: '3' }),
      // an event stored before the owner's decision of 2026-12-12 holds a patch: shown as stored
      file('old.ts', 'edit', { patch: '--- a/old.ts\n+++ b/old.ts\n@@ -1 +1 @@\n-stored secret\n+stored code\n' }),
      event(t, 'session.output', { text: '4' }),
      file('x.ts', 'edit'),
      file('y.ts', 'edit'),
      event(t, 'session.file', { op: 7 }),
    );
    const files = screen.getAllByTestId('chat.file');
    expect(files[0]).toHaveTextContent('Delete(gone.ts)');
    expect(files[0]).toHaveTextContent('Deleted gone.ts');
    expect(files[1]).toHaveTextContent('Update(blob.bin)');
    expect(files[1]).toHaveTextContent('Updated blob.bin');
    expect(files[2]).toHaveTextContent('Write(new.md)');
    expect(within(files[2]!).getByTestId('claude.file.summary')).toHaveTextContent('Wrote new.md');
    // the frontend shows what the database holds: the stored patch of the older event, no rows for the new ones
    expect(within(files[3]!).getByTestId('claude.file.summary')).toHaveTextContent('Added 1 line, removed 1 line');
    expect(within(files[3]!).getAllByTestId('claude.diff.row')).toHaveLength(2);
    for (const index of [0, 1, 2]) expect(within(files[index]!).queryByTestId('claude.diff.row')).toBeNull();
    expect(screen.queryByTestId('claude.file.more')).toBeNull();
    // a run of file changes is one call over all its files, the files open below it
    const group = screen.getByTestId('chat.files');
    expect(group).toHaveTextContent('Update(3 files)');
    expect(group).toHaveTextContent('Changed 3 files');
    fireEvent.click(within(group).getByTestId('chat.files.toggle'));
    expect(within(group).getAllByTestId('chat.file')).toHaveLength(3);
    expect(within(group).getAllByTestId('chat.file')[0]).toHaveTextContent('Update()');
    fireEvent.click(within(group).getByTestId('chat.files.toggle'));
    expect(within(group).queryAllByTestId('chat.file')).toHaveLength(0);
  });

  it('leads to every file of a run of a session the store does not know', async () => {
    const t = await tab({ noSession: true });
    const files = Array.from({ length: 11 }, (_, n) => event(t, 'session.file', { path: `f${n}.ts`, op: 'write' }));
    put(t, ...files);
    const group = within(await screen.findByTestId('chat.files'));
    fireEvent.click(group.getByTestId('chat.files.toggle'));
    expect(group.getAllByTestId('chat.file')).toHaveLength(10);
    const [first, last] = [files[0]!, files[10]!];
    const place = (entry: EventEntry) => `${Date.parse(entry.header!.ts as string)}.${entry.scopeSeq}`;
    expect(group.getByTestId('chat.files.show-all')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}/sessions/${MAIN}/files?from=${first.scopeSeq}&to=${last.scopeSeq}` +
        `&first=${place(first)}&last=${place(last)}`,
    );
  });

  it('draws a failed edit on its own, an interrupted one, a standalone denial, long output with "Show more"', async () => {
    const t = await tab();
    const tool = (body: Record<string, unknown>) => ({
      tool_use_id: 'x',
      input_summary: 'a.ts',
      duration_ms: 1,
      is_error: false,
      ...body,
    });
    put(
      t,
      event(
        t,
        'session.tool',
        tool({
          name: 'Edit',
          input: '{"file_path":"a.ts"',
          result_summary: 'Error: String to replace not found',
          is_error: true,
        }),
      ),
      event(t, 'session.output', { text: '1' }),
      event(t, 'session.tool', tool({ name: 'Write', input: '{}', result_summary: 'interrupted', is_error: true })),
      event(t, 'session.output', { text: '2' }),
      event(t, 'session.hook', { event: 'PreToolUse', tool: 'Bash', decision: 'deny' }),
      event(t, 'session.hook', { decision: 'allow' }),
      event(t, 'session.output', { text: '3' }),
      event(t, 'session.tool', tool({ name: 'Read', input: '{"file_path":"/tmp/b"}', result_summary: '' })),
      event(
        t,
        'session.tool',
        tool({ name: 'Bash', input: '{"command":"cat big"}', result_summary: 'x'.repeat(CLIP_CHARS + 10) }),
      ),
      event(t, 'session.tool', tool({ name: 'Grep', input: '{"pattern":"q"}', result_summary: '' })),
      event(t, 'session.tool', 'odd'),
    );
    const tools = screen.getAllByTestId('claude.tool');
    // the failed edit, the interrupted write and the malformed call are drawn on their own, not folded
    expect(tools).toHaveLength(3);
    expect(tools[0]).toHaveTextContent('Update(a.ts)');
    expect(tools[0]).toHaveTextContent('Error: String to replace not found');
    expect(bullet(tools[0]!)).toBe(rgb(CLAUDE.error));
    expect(within(tools[1]!).getByTestId('claude.tool.interrupted')).toHaveTextContent(
      'Interrupted · What should Claude do instead?',
    );
    // a denial outside a run of tool calls, as Claude Code shows it; the allowed decision only in the detailed view
    expect(protocol().getByTestId('claude.denied')).toHaveTextContent('Reason: PreToolUse:Bash hook error');
    expect(protocol().getAllByTestId('chat.hook')).toHaveLength(1);
    const run = items('tool-group')[0]!;
    expect(run).toHaveTextContent('Read 1 file, searched for 1 pattern, ran 1 shell command');
    // while closed the toggle names no list: the list is not on the page
    expect(within(run).getByTestId('claude.tools.summary')).not.toHaveAttribute('aria-controls');
    fireEvent.click(within(run).getByTestId('claude.tools.summary'));
    expect(within(run).getByTestId('claude.tools.summary')).toHaveAttribute('aria-expanded', 'true');
    // the toggle names the list of calls it opened
    const controls = within(run).getByTestId('claude.tools.summary').getAttribute('aria-controls')!;
    expect(document.getElementById(controls)).toContainElement(within(run).getAllByTestId('claude.tool')[0]!);
    expect(run).toHaveTextContent('Read 0 lines');
    expect(run).toHaveTextContent('(No content)');
    expect(within(run).getByTestId('claude.tool.result.more')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    // the detailed view shows every line: the clip of very long text still offers "Show more" and "Download"
    expect(within(items('tool-group')[0]!).getByTestId('claude.tool.result.more')).toBeInTheDocument();
    expect(
      protocol()
        .getAllByTestId('chat.hook')
        .map((hook) => hook.textContent),
    ).toEqual(['PreToolUse:Bash hook: deny', 'action hook: allow']);
  });
});

describe('prompts, sessions and the frame of the tab', () => {
  it('marks a withdrawn prompt, a cut answer, an unverifiable item, and draws the header without model or version', async () => {
    const t = await tab({
      session: { triggered_by: 'someone' },
      sessions: [{ session_id: EARLIER, state: 'failed', state_reason: 'oom', created_at: '2026-11-21T11:00:00.000Z' }],
    });
    const prompt = verified(t, 'prompt', { text: 'Withdrawn one' });
    act(() => {
      putQueue(t.store, TASK, {
        prompts: [],
        next: null,
        total: 0,
        withdrawals: [
          { eventId: prompt.header!.id as string, state: 'withdrawn', requestedAt: '2026-11-21T12:00:06.000Z' },
        ],
      });
      putEvents(t.store, t.wg, [
        prompt,
        event(t, 'session.output', { text: 'cut', truncated: true }),
        event(t, 'session.status', { state: 'suspended' }),
        event(t, 'session.status', { state: 'starting' }),
        event(t, 'session.status', { state: 'failed', details: { local: 'not_adopted', cause: 'timeout' } }),
        event(t, 'session.status', {
          state: 'failed',
          reason: 'sandbox_failed',
          details: { guest_error: 'quota_exceeded', guest_status: 409, step: 'create_session' },
        }),
        event(t, 'session.status', { state: 'failed', reason: 'oom' }),
        {
          ...event(t, 'session.output', null),
          status: 'unverifiable',
          code: 'signature_invalid',
          header: null,
          event: { header: { task: TASK, kind: 'session.output', ts: '2026-11-21T12:00:09.000Z' } },
        },
      ]);
    });
    expect(screen.getByTestId('chat.prompt.withdrawal')).toHaveTextContent('Withdrawn');
    expect(screen.getByTestId('chat.output.truncated')).toBeInTheDocument();
    const states = screen.getAllByTestId('chat.status');
    expect(states.map((state) => state.dataset.state)).toEqual(['suspended', 'starting', 'failed', 'failed', 'failed']);
    expect(states[0]).toHaveTextContent('✻ Session suspended');
    expect(states[1]).toHaveTextContent('✻ Session state: starting');
    expect(states[2]).toHaveTextContent('timeout');
    // the cause of a failed start the runner names: a red `⎿` line below the failure, as the chat's row gives it; a
    // stored local session that was not taken over reads as a failure with its cause (ADR-484); a failure without
    // details has none
    expect(within(states[2]!).getByTestId('chat.status.cause')).toHaveTextContent('timeout');
    const cause = within(states[3]!).getByTestId('chat.status.cause');
    expect(cause).toHaveTextContent(/^⎿.*HTTP 409 quota_exceeded/);
    expect(cause.style.color).toBe(rgb(CLAUDE.error));
    expect(within(states[4]!).queryByTestId('chat.status.cause')).toBeNull();
    expect(items('unverifiable')[0]).toHaveTextContent('signature_invalid');
    // the header of a session without model or version; an earlier start that failed says so
    const headers = screen.getAllByTestId('claude.header');
    const main = headers.find((header) => header.dataset.session === MAIN)!;
    expect(main).toHaveTextContent('Claude Code');
    expect(main).not.toHaveTextContent('v2');
    expect(within(main).getByTestId('claude.header.directory')).toHaveTextContent(`/srv/sessions/${MAIN}/work`);
    const earlier = headers.find((header) => header.dataset.session === EARLIER)!;
    expect(within(earlier).getByTestId('chat.countdown.summary')).toHaveTextContent('could not start');
    // a writer sees the permission mode the platform runs Claude Code in, and the way to the details
    expect(screen.getByTestId('claude.status.mode')).toBeInTheDocument();
    expect(screen.getByTestId('claude.status')).toHaveTextContent(/ctrl\+o to expand$/);
  });

  it('says so when the protocol is empty', async () => {
    await tab({ noSession: true, task: { main_session_id: null } });
    expect(screen.getByTestId('chat.empty')).toHaveTextContent('No messages yet.');
  });

  it('names a model Claude Code does not know by its ID and leaves out an access it does not know', async () => {
    await tab({ session: { model_id: 'deepseek/x', model_access: 'other', agent_version: '2.1.330' } });
    const header = await screen.findByTestId('claude.header');
    expect(within(header).getByTestId('claude.header.model')).toHaveTextContent('deepseek/x');
    expect(within(header).getByTestId('claude.header.model')).not.toHaveTextContent('·');
    expect(within(header).getByTestId('claude.header.name')).toHaveTextContent('Claude Code v2.1.330');
    expect(within(header).getByTestId('claude.header.directory')).toHaveTextContent(`/srv/sessions/${MAIN}/work`);
  });

  it.each(SUBSCRIPTIONS)('draws the logo of $program in three rows of one width', async ({ program, family }) => {
    const combination = {
      agent_program: program,
      provider_family: family,
      access_kind: 'subscription',
      model_id: null,
    };
    await tab({ task: { combination } });
    const rows = (await screen.findByTestId('claude.header')).querySelectorAll('[aria-hidden="true"]');
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(row.textContent.trim()).not.toBe('');
      expect(row.textContent.length).toBeLessThanOrEqual(11);
    }
  });

  it.each([
    ['claude-opus-5-5', undefined, 'Opus 5.5'],
    ['model-x-1', 'Model X 1', 'Model X 1'],
    ['model-x-1', null, 'model-x-1'],
  ])('names the model %s with the label %s of the hub as %s', async (model_id, model_label, shown) => {
    const session = { model_id, ...(model_label !== undefined && { model_label }) };
    await tab({ session });
    expect(within(await screen.findByTestId('claude.header')).getByTestId('claude.header.model')).toHaveTextContent(
      shown,
    );
  });

  it('shows a task of the second agent program in the same tab, under its name', async () => {
    const combination = {
      agent_program: 'codex-app-server',
      provider_family: 'openai',
      access_kind: 'subscription',
      model_id: null,
    };
    const t = await tab({ task: { combination }, session: { agent_version: '0.166.0' } });
    const name = within(await screen.findByTestId('claude.header')).getByTestId('claude.header.name');
    // behind the row of its logo
    expect(name).toHaveTextContent(/Codex v0\.166\.0$/);
    const cut = { name: 'Write', input: '{"file_path":"/srv/sessions/x/work/b.ts"}', is_error: true };
    put(t, event(t, 'session.tool', { ...cut, tool_use_id: 'cut', result_summary: 'interrupted' }));
    expect(await screen.findByText('Interrupted · What should Codex do instead?')).toBeInTheDocument();
    cleanup();
    await tab({ task: { combination }, session: { state: 'vm_ready', agent_version: null } });
    expect(screen.getByTestId('terminal.start.head')).toHaveTextContent('Starting Codex in a VM');
  });

  it.each([
    ['en', 'Agent program', 'the agent'],
    ['de', 'Agentenprogramm', 'der Agent'],
  ] as const)(
    'names no program of a task whose row names none, in the tab, the header and the lines: %s',
    async (locale, name, agent) => {
      // the row of an older hub: neither `agent_program` nor a combination (contracts/changes/TASK-AGENT-PROGRAM.md)
      const t = await tab({ task: { agent_program: undefined }, session: { agent_version: '2.1.330' }, locale });
      expect(t.store.getState().tasks.tasks[TASK]).not.toHaveProperty('combination');
      expect(t.store.getState().tasks.tasks[TASK]?.agent_program).toBeUndefined();
      // the tab keeps its place under the neutral name
      expect(screen.getByTestId('task.tabs.terminal')).toHaveTextContent(new RegExp(`^${name}$`));
      const header = await screen.findByTestId('claude.header');
      expect(within(header).getByTestId('claude.header.name')).toHaveTextContent(new RegExp(`^${name} v2\\.1\\.330$`));
      // no logo column: no program is assumed for it
      expect(header.querySelector('[aria-hidden="true"]')).toBeNull();
      for (const registered of ['Claude Code', 'Codex']) {
        expect(screen.getByTestId('task.tabs')).not.toHaveTextContent(registered);
        expect(header).not.toHaveTextContent(registered);
      }
      // the lines of the protocol speak of "the agent"
      const cut = { name: 'Write', input: '{"file_path":"/srv/sessions/x/work/b.ts"}', is_error: true };
      put(t, event(t, 'session.tool', { ...cut, tool_use_id: 'cut', result_summary: 'interrupted' }));
      expect(await screen.findByText(`Interrupted · What should ${agent} do instead?`)).toBeInTheDocument();
    },
  );

  it("withdraws an own waiting prompt, reports a refusal, and offers no withdrawal of another person's", async () => {
    const t = await tab();
    const mine = verified(t, 'prompt', { text: 'Mine' });
    const theirs = verified(t, 'prompt', { text: 'Theirs' }, { author: 'someone' });
    const queued = (entry: EventEntry, author: string, state = 'waiting') => ({
      event_id: entry.header!.id,
      author_id: author,
      via_agent: author !== t.me.id,
      scope_seq: entry.scopeSeq,
      received_at: '2026-11-21T12:00:06.000Z',
      session_id: MAIN,
      device_id: null,
      state,
    });
    t.client.on(`GET /v1/tasks/${TASK}/queue`, () => ({
      prompts: [
        queued(mine, t.me.id),
        {
          ...queued(theirs, 'someone'),
          undelivered: { since: '2026-11-21T12:05:06.000Z', reason: 'device_offline' },
        },
      ],
      withdrawals: [],
    }));
    t.client.on(`POST /v1/tasks/${TASK}/prompts/${mine.header!.id as string}/withdraw`, () => {
      throw new HubError('peer_outdated', 409);
    });
    put(t, mine, theirs);
    const rows = await screen.findAllByTestId('chat.queue.item');
    expect(rows.map((row) => within(row).getByTestId('chat.queue.text').textContent)).toEqual(['❯ Mine', '❯ Theirs']);
    expect(protocol().queryByText('Mine')).toBeNull();
    expect(within(rows[1]!).queryByTestId('chat.queue.withdraw')).toBeNull();
    // a prompt that has not reached the AI for the hub's fixed period says so and why, in the warning colour
    expect(within(rows[0]!).queryByTestId('chat.queue.undelivered')).toBeNull();
    const undelivered = within(rows[1]!).getByTestId('chat.queue.undelivered');
    expect(undelivered).toHaveAttribute('role', 'status');
    expect(undelivered.style.color).toBe(rgb(CLAUDE.warning));
    expect(undelivered).toHaveTextContent(
      "Not delivered to the AI for over 5 minutes: the session's device is offline.",
    );
    expect(undelivered.querySelector('[data-reason]')).toHaveAttribute('data-reason', 'device_offline');
    fireEvent.click(within(rows[0]!).getByTestId('chat.queue.withdraw'));
    const error = await screen.findByTestId('chat.queue.error');
    expect(error).toHaveAttribute('role', 'alert');
    expect(error.querySelector('[data-code]')).toHaveAttribute('data-code', 'peer_outdated');
    t.client.on(`POST /v1/tasks/${TASK}/prompts/${mine.header!.id as string}/withdraw`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(within(screen.getAllByTestId('chat.queue.item')[0]!).getByTestId('chat.queue.withdraw'));
    await waitFor(() =>
      expect(screen.getByTestId('chat.queue.error').querySelector('[data-code]')).toHaveAttribute(
        'data-code',
        'unavailable',
      ),
    );
  });

  it('leaves a prompt that waits behind the ones read out of the protocol, and links to all of them', async () => {
    const t = await tab();
    const waiting = Array.from({ length: 11 }, (_, n) => verified(t, 'prompt', { text: `Waiting ${n + 1}.` }));
    const taken = verified(t, 'prompt', { text: 'Taken back' });
    // the hub names the ten first waiting prompts and the place behind which the eleventh waits; one was withdrawn
    t.client.on(`GET /v1/tasks/${TASK}/queue`, (_body, target) => {
      const shown = waiting.slice(0, Number(new URL(target, 'https://hub.example').searchParams.get('limit')));
      return {
        prompts: shown.map((entry) => ({
          event_id: entry.header!.id,
          author_id: t.me.id,
          via_agent: false,
          scope_seq: entry.scopeSeq,
          received_at: '2026-11-21T12:00:06.000Z',
          session_id: MAIN,
          device_id: null,
          state: 'waiting_for_device',
        })),
        next_after: shown.length < waiting.length ? shown.at(-1)!.scopeSeq : null,
        total: waiting.length,
        withdrawals: [{ event_id: taken.header!.id, state: 'withdrawn', requested_at: '2026-11-21T12:00:07.000Z' }],
      };
    });
    put(t, ...waiting, taken);
    const all = await screen.findByTestId('chat.queue.show-all');
    expect(screen.getAllByTestId('chat.queue.item')).toHaveLength(10);
    expect(all).toHaveTextContent('Show all 11');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/queue`);
    // in Claude Code's look, as the other controls of the tab
    expect(all.style.color).toBe(rgb(CLAUDE.permission));
    const conversation = screen.getByTestId('task.terminal.protocol');
    expect(conversation).not.toHaveTextContent('Waiting 1.');
    expect(conversation).not.toHaveTextContent('Waiting 11.');
    expect(conversation).toHaveTextContent('Taken back');
    expect(screen.getByTestId('chat.prompt.withdrawal')).toHaveTextContent('Withdrawn');
  });

  it('shows the spinner from 0s while no prompt is known, and follows a session that starts working', async () => {
    const t = await tab({ session: { state: 'working' }, task: { state: 'working' } });
    expect(await screen.findByTestId('claude.spinner')).toHaveTextContent('Working… (0s)');
    act(() => putSession(t.store, sessionRow(t, { state: 'idle' }) as never, [], 0));
    await waitFor(() => expect(screen.queryByTestId('claude.spinner')).toBeNull());
  });

  it('draws a prompt without text, an answer of an unknown session and a test run operation without its run line', async () => {
    const t = await tab();
    act(() => {
      putOperations(t.store, [opRow(t, { type: 'test.run', state: 'succeeded' })]);
      putEvents(t.store, t.wg, [
        verified(t, 'prompt', { files: [] }),
        verified(t, 'session.output', 'odd', { session: '' }),
        ...both(
          t,
          OP,
          'test.run',
          { kind: 'unit', command: 'npm test' },
          {
            run_id: 'tr-0123456789ab',
            state: 'passed',
            exit_code: 0,
            duration_ms: 1000,
            ready_ms: 0,
            summary: { passed: 3, failed: 0, skipped: null, errors: null },
            log: null,
            tail: '',
            reason: null,
          },
        ),
      ]);
    });
    expect(protocol().getByTestId('chat.prompt.text')).toHaveTextContent('❯');
    expect(items('session.output')[0]).toHaveTextContent('●');
    // the run's summary with its log is the run's own item `test.run` (ADR-642 section 3), not a line of its operation
    expect(await screen.findByTestId('operation.state')).toHaveAttribute('data-state', 'succeeded');
    expect(screen.queryByTestId('operation.test-run')).toBeNull();
  });
});

describe('the chat keeps its cards for what the tab draws differently', () => {
  it('shows failed tool calls with their duration and denials with and without reason or tool', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t, { state: 'idle' }),
      sessions: [{ session: sessionRow(t, { state: 'idle' }), transitions: [] }],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=chat`);
    await screen.findByTestId('chat.timeline');
    put(
      t,
      event(t, 'session.tool', { name: 'Bash', input_summary: 'npm test', is_error: true, duration_ms: 1500 }),
      event(t, 'session.hook', { event: 'PreToolUse', tool: 'Bash', decision: 'deny', reason: 'outside' }),
      event(t, 'session.hook', { event: 'PreToolUse', tool: 'Bash', decision: 'deny' }),
      event(t, 'session.hook', { decision: 'deny' }),
      event(t, 'session.hook', 'odd'),
    );
    expect(screen.getByTestId('chat.tool.error')).toHaveTextContent('Error');
    expect(screen.getByTestId('chat.tool')).toHaveTextContent(/1[.,]5 s/);
    expect(oldestFirst(screen.getAllByTestId('chat.hook')).map((hook) => hook.firstChild!.textContent)).toEqual([
      'Blocked: Bash (outside)',
      'Blocked: Bash',
      'Blocked: action',
    ]);
  });
});

describe('every branch of the renderers, rendered on their own', () => {
  const renderer = (kind: string) => claudeItems().get(kind)!.Component;
  const timeline = (kind: string, body: unknown, overrides: Partial<TimelineItem> = {}): TimelineItem => ({
    key: `k-${kind}`,
    kind,
    source: 'event',
    at: Date.parse('2026-11-21T12:00:05.000Z'),
    seq: 1,
    sessionId: MAIN,
    author: null,
    eventId: 'ev-1',
    body,
    code: null,
    subagent: null,
    ...overrides,
  });

  async function show(nodes: ReactNode, setup: (t: TaskWorld) => void = () => undefined, detailed = false) {
    const t = await taskWorld();
    putTasks(t.store, [taskRow(t) as never]);
    putSession(t.store, sessionRow(t, { state: 'idle' }) as never, [], 0);
    setup(t);
    mount(
      t,
      [
        {
          path: '/o/:org/t/:task',
          element: <DetailedContext.Provider value={detailed}>{nodes}</DetailedContext.Provider>,
        },
      ],
      `/o/${t.org}/t/${TASK}`,
    );
    return t;
  }

  it('draws no logo of a program the registry does not name', async () => {
    const Countdown = renderer('countdown');
    const combination = { agent_program: 'future-cli', provider_family: 'x', access_kind: 'api_key', model_id: null };
    await show(<Countdown item={timeline('countdown', { task: TASK })} />, (t) =>
      putTasks(t.store, [taskRow(t, { combination }) as never]),
    );
    expect(screen.getByTestId('claude.header').querySelector('[aria-hidden="true"]')).toBeNull();
  });

  it('leaves out what the store does not hold and draws malformed bodies as neutral text', async () => {
    const Countdown = renderer('countdown');
    const Params = renderer('operation.params');
    const Result = renderer('operation.result');
    const Status = renderer('session.status');
    const GuestError = renderer('session.error');
    const Output = renderer('session.output');
    const Hook = renderer('session.hook');
    await show(
      <>
        <Countdown item={timeline('countdown', { task: 'other-task' })} />
        <Countdown item={timeline('countdown', { task: TASK }, { sessionId: 'gone' })} />
        <Params item={timeline('operation.params', { operation_id: 'not-in-the-store' })} />
        <Result item={timeline('operation.result', { operation_id: 'not-in-the-store', status: 'succeeded' })} />
        <Status item={timeline('session.status', 'odd')} />
        <Status item={timeline('session.status', { state: 'failed', reason: 7, details: 'x' })} />
        <GuestError item={timeline('session.error', { code: 'Not A Code' })} />
        <GuestError item={timeline('session.error', { code: 'brand_new' })} />
        <Output item={timeline('session.output', { text: 'no session' }, { sessionId: null })} />
        <Hook item={timeline('session.hook', { event: 'summary', counts: 'x', tools: null }, { at: 0 })} />
        <Hook item={timeline('session.hook', { event: 'Stop', decision: 'allow' })} />
        <ClaudeLine>{'plain'}</ClaudeLine>
      </>,
      () => undefined,
      true,
    );
    expect(screen.queryByTestId('claude.header')).toBeNull();
    expect(screen.queryByTestId('chat.operation')).toBeNull();
    expect(screen.queryByTestId('chat.operation-result')).toBeNull();
    const states = screen.getAllByTestId('chat.status');
    expect(states[0]).toHaveTextContent('Session state:');
    expect(states[1]).toHaveTextContent('Session failed');
    const errors = screen.getAllByTestId('chat.guest-error');
    expect(errors.map((error) => error.dataset.code)).toEqual(['unknown', 'brand_new']);
    expect(screen.getByTestId('chat.output')).toHaveTextContent('no session');
    const hooks = screen.getAllByTestId('claude.hook');
    expect(hooks[0]).toHaveTextContent('Hooks: 0 routine calls allowed');
    expect(hooks[0]).not.toHaveTextContent('·');
    expect(hooks[1]).toHaveTextContent('Stop hook: allow ·');
    expect(screen.getByText('plain').style.color).toBe('');
  });

  it('gives the fold of a long output and the clip of a long text controls of their own', async () => {
    const long = 'x'.repeat(CLIP_CHARS);
    await show(<FoldedLines lines={[long, long, long, 'd', 'e']} testId="probe" />);
    // the clip of the first three lines offers "Show more", the fold "… +2 lines", each with its own test ID
    expect(screen.getByTestId('probe.more')).toBeInTheDocument();
    expect(screen.getByTestId('probe.expand')).toHaveTextContent('… +2 lines (ctrl+o to expand)');
    fireEvent.click(screen.getByTestId('probe.expand'));
    expect(screen.queryByTestId('probe.expand')).toBeNull();
  });

  it('draws a stored diff with a gap between its hunks, an earlier start that did start and the end of an unknown operation', async () => {
    const File = renderer('session.file');
    const Countdown = renderer('countdown');
    const Result = renderer('operation.result');
    const TestRun = renderer('test.run');
    await show(
      <>
        <File
          item={timeline('session.file', { path: 'g.ts', op: 'edit', patch: '@@ -1 +1 @@\n-a\n+b\n@@ -9 +9 @@\n x\n' })}
        />
        <Countdown item={timeline('countdown', { task: TASK }, { sessionId: EARLIER })} />
        <Result item={timeline('operation.result', { operation_id: OP, status: 'denied' }, { seq: 77 })} />
        <TestRun
          item={timeline('test.run', {
            run_id: 'tr-0123456789ab',
            operation_id: '0190f000-0000-7000-8000-00000000c009',
            kind: 'unit',
            command: 'npm test',
            cwd: '/workspace',
            size: 'large',
            state: 'passed',
            exit_code: 0,
            started_at: '2026-11-21T12:00:00.000Z',
            ended_at: '2026-11-21T12:01:00.000Z',
            duration_ms: 60_000,
            ready_ms: 0,
            summary: null,
            log: null,
            tail: '',
            reason: null,
            resources: {
              declared: { cpus: 8, memory_mib: 16384, disk_gib: null, sources: ['ci.sh:2'] },
              size: 'large',
              reason: 'declared',
              message: 'm',
            },
          })}
        />
      </>,
      (t) => {
        putSession(t.store, sessionRow(t, { session_id: EARLIER, state: 'stopped' }) as never, [], 0);
        putEvents(t.store, t.wg, [
          { ...opEvent(t, 'operation.result', { operation_id: OP, status: 'denied' }), scopeSeq: 77 },
        ]);
      },
    );
    // a stored patch is drawn as stored, with the gap between its hunks
    const rows = screen.getAllByTestId('claude.diff.row');
    expect(rows.map((row) => row.dataset.kind)).toEqual(['remove', 'add', 'gap', 'context']);
    expect(rows[2]).toHaveTextContent('...');
    expect(screen.getAllByTestId('claude.header')[0]).not.toHaveTextContent('could not start');
    await waitFor(() => expect(screen.getByTestId('chat.operation-result')).toHaveTextContent('finished: Denied'));
    expect(screen.getByTestId('chat.workvm.resources').style.color).toBe(rgb(CLAUDE.inactive));
  });

  it('shows the size of a file change of the chat only for a valid size, and a stored patch only on request', async () => {
    const ChatFile = chatItems().get('session.file')!.Component;
    const file = (body: unknown) => <ChatFile item={timeline('session.file', body)} />;
    await show(
      <>
        {file({ path: 'one.ts', op: 'write', size: 1 })}
        {file({ path: 'many.ts', op: 'edit', size: 1234, patch: '-stored\n+patch' })}
        {file({ path: 'half.ts', op: 'edit', size: 1.5 })}
        {file({ path: 'minus.ts', op: 'edit', size: -1 })}
        {file({ path: 'text.ts', op: 'edit', size: '3' })}
        {file({ path: 'gone.ts', op: 'delete', size: 3 })}
        {file('not an object')}
      </>,
    );
    expect(screen.getAllByTestId('chat.file')).toHaveLength(7);
    expect(screen.getAllByTestId('chat.file.size').map((size) => size.textContent)).toEqual(['1 B', '1.2 KiB']);
    // only the stored older event has a patch: one button, its text in the DOM only once opened
    expect(screen.getAllByTestId('chat.file.toggle')).toHaveLength(1);
    expect(screen.queryByTestId('chat.file.patch')).toBeNull();
    fireEvent.click(screen.getByTestId('chat.file.toggle'));
    expect(screen.getByTestId('chat.file.patch')).toHaveTextContent('-stored');
  });

  it('says "Delayed" for a browser past its target, names a failed start without reason and a hook without decision', async () => {
    const Browser = renderer('browser.state');
    const Countdown = renderer('countdown');
    const Hook = renderer('session.hook');
    const starting = browserState({
      state: 'starting',
      implicit: false,
      operation_id: null,
      workvm_id: null,
      url: null,
      ready_ms: null,
      opened_at: null,
    });
    await show(
      <>
        <Browser item={timeline('browser.state', starting, { at: Date.now() - 20_000 })} />
        <Countdown item={timeline('countdown', { task: TASK }, { sessionId: EARLIER })} />
        <Hook item={timeline('session.hook', { event: 'Stop' })} />
      </>,
      (t) =>
        putSession(
          t.store,
          sessionRow(t, { session_id: EARLIER, state: 'failed', state_reason: null }) as never,
          [],
          0,
        ),
      true,
    );
    expect(await screen.findByTestId('chat.browser.state')).toHaveTextContent('Delayed');
    expect(screen.getByTestId('chat.countdown.summary')).toHaveTextContent('could not start');
    expect(screen.getByTestId('chat.hook')).toHaveTextContent('Stop hook: none');
  });

  it('draws the tab of a task whose chat was not loaded yet', async () => {
    const t = await taskWorld();
    putTasks(t.store, [taskRow(t) as never]);
    mount(t, [{ path: '/', element: <TerminalTab orgId={t.org} taskId={TASK} /> }], '/');
    expect(screen.getByTestId('task.terminal.protocol')).toBeInTheDocument();
    expect(screen.queryByTestId('chat.error')).toBeNull();
  });

  it('waits for the start when the main session is not in the store yet', async () => {
    await tab({ task: { main_session_id: '0190f000-0000-7000-8000-0000000000ff' } });
    expect(screen.getByTestId('terminal.start')).toBeInTheDocument();
    expect(screen.queryByTestId('claude.status.mode')).toBeNull();
  });

  it('draws the access card of a waiting operation with its one next step, and asks again for a stale connection', async () => {
    const Status = renderer('session.status');
    const until = Date.now() + 10 * 60_000;
    const card = (reason: 'github_access' | 'github_connection') => ({
      reason,
      forUser: null,
      operationType: 'github.push',
      repo: null,
      until,
      operations: ['0193002d-0000-7000-8000-000000000051', '0193002d-0000-7000-8000-000000000052'],
      next:
        reason === 'github_access'
          ? { action: 'install_app', owner: 'example-org', url: 'https://github.com/apps/x' }
          : null,
    });
    await show(
      <>
        <Status item={{ ...timeline('session.status', {}), waiting: card('github_access') as never }} />
        <Status item={{ ...timeline('session.status', {}), key: 'k2', waiting: card('github_connection') as never }} />
        <Status
          item={{ ...timeline('session.status', {}, { sessionId: 'gone' }), waiting: card('github_access') as never }}
        />
      </>,
      (t) => {
        putEvents(t.store, t.wg, [verified(t, 'task.meta', { title: 'T' }, { author: t.me.id })]);
        setGithub(t.store, { status: 'connected', login: 'octo', createdAt: '2026-11-21T00:00:00.000Z' } as never);
      },
    );
    const cards = await screen.findAllByTestId('waiting.card');
    expect(cards).toHaveLength(2);
    expect(within(cards[0]!).getByTestId('waiting.step')).toHaveAttribute('data-action', 'install_app');
    expect(cards[0]).toHaveTextContent('2 operations wait.');
    expect(within(cards[0]!).queryByTestId('waiting.repo')).toBeNull();
    expect(within(cards[1]!).getByTestId('waiting.reconnect')).toBeInTheDocument();
  });
});
