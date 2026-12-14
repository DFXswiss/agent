// Conflict auto-fix in jsdom (ADR-1088 sections 7, 8 and 10, calm row C6): on the row's second line only the one-line
// state "Conflict auto-fix: <state>" of the link's pull request as the hub decided it and when it last fired; in the
// row's "Details" a blocked state's reason and the step that unblocks it with the hub's install link (https only), and
// the switch of a writer per pull request (none for a reader, an ended link or a link the hub has not mapped); the
// `pr_watch` frame updating the row, nothing while the hub has the feature `auto_fix_conflicts` off, and every reason
// and state in both languages.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import de from '../../src/core/i18n/lazy/pulls.de.json';
import en from '../../src/core/i18n/lazy/pulls.en.json';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { AUTO_FIX_REASONS, AUTO_FIX_STATES } from '../../src/core/pulls/autoFix';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { PullsTab } from '../../src/ui/task-tabs/pulls/PullsTab';
import { idOf } from '../core/log/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ORDER = '0190f000-0000-7000-8000-0000000000f1';
const PULL = '0190f000-0000-7000-8000-0000000000e1';
const INSTALL = 'https://github.com/apps/dfx-agent/installations/new/permissions?target_id=4711';
const REF = { repo: 'Org/App', number: 7 };
const FIX = {
  setting: 'on',
  effective: true,
  state: 'idle',
  reason: null,
  last_ordered_at: null,
  order: null,
  step: null,
};
const BLOCKED = {
  ...FIX,
  state: 'blocked',
  reason: 'fork_unwritable',
  step: { reason: 'fork_unwritable', url: INSTALL },
};

function feature(t: TaskWorld, on: boolean) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { auto_fix_conflicts: on } } as never,
    })),
  );
}

function base(t: TaskWorld, wg = t.wg) {
  const row = taskRow(t, { task_id: TASK, wg_id: wg }) as TaskRow;
  putTasks(t.store, [row]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
}

async function tab(t: TaskWorld, links: unknown[], wg = t.wg) {
  base(t, wg);
  t.client.on(`GET /v1/workgroups/${wg}/pr-links`, () => ({ items: links, next_cursor: null }));
  mount(t, [{ path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> }], `/o/${t.org}/t/${TASK}`);
  await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(links.length));
}

/** Opens the row's "Details" (C6: closed until asked for). */
function details(row: HTMLElement = screen.getByTestId('pulls.item')): HTMLElement {
  fireEvent.click(within(row).getByTestId('pulls.details.toggle'));
  return within(row).getByTestId('pulls.details.panel');
}

describe('the conflict auto-fix of a linked pull request', () => {
  it('shows the hub’s state on one line, and a writer switches it off and on in the details', async () => {
    const t = await taskWorld();
    feature(t, true);
    const row = await sealedRow(t, { task: TASK, ref: REF });
    const fired = { ...FIX, state: 'handed', last_ordered_at: '2026-12-14T10:02:00.000Z' };
    await tab(t, [
      {
        ...row,
        pull_id: PULL,
        auto_fix: { ...fired, order: { id: ORDER, state: 'handed', at: fired.last_ordered_at } },
      },
    ]);
    const line = screen.getByTestId('pulls.auto-fix');
    expect(line).toHaveTextContent('Conflict auto-fix: instruction handed to the session');
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'busy');
    expect(screen.getByTestId('pulls.auto-fix.last')).toHaveTextContent('last sent');
    // the exact time on demand, never the hub's text
    expect(screen.getByTestId('pulls.auto-fix.last')).not.toHaveTextContent('2026-12-14T10:02');
    // the switch is not on the row's lines: only in its details
    expect(screen.queryByTestId('pulls.auto-fix.switch')).toBeNull();
    const panel = details();
    expect(within(panel).queryByTestId('pulls.auto-fix.blocked')).toBeNull();
    const toggle = within(panel).getByTestId('pulls.auto-fix.switch');
    expect(toggle).toHaveAttribute('role', 'switch');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(toggle).toHaveTextContent('Switch conflict auto-fix off');
    const route = `PUT /v1/orgs/${t.org}/pulls/${PULL}/auto-fix`;
    t.client.on(route, (body) => ({ ...fired, setting: (body as { setting: string }).setting, effective: false }));
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: off'));
    expect(t.client.of(route)[0]!.body).toEqual({ setting: 'off' });
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'neutral');
    expect(screen.getByTestId('pulls.auto-fix.switch')).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByTestId('pulls.auto-fix.switch')).toHaveTextContent('Switch conflict auto-fix on');
    // the hub's answer, not the click, decides the line: on but not in effect
    t.client.on(route, () => ({ ...FIX, effective: false }));
    fireEvent.click(screen.getByTestId('pulls.auto-fix.switch'));
    await waitFor(() =>
      expect(screen.getByTestId('pulls.auto-fix')).toHaveTextContent('on, not in effect for this pull request now'),
    );
    expect(t.client.of(route)[1]!.body).toEqual({ setting: 'on' });
    // a refusal is shown in words and the line stays the hub's last answer
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('pulls.auto-fix.switch'));
    const failed = await screen.findByTestId('pulls.auto-fix.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed.textContent).not.toContain('forbidden');
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-state', 'not-effective');
  });

  it('shows a blocked state in one line, its reason, step and install link in the details, and follows the frame', async () => {
    const t = await taskWorld();
    feature(t, true);
    const row = await sealedRow(t, { task: TASK, ref: REF });
    await tab(t, [{ ...row, pull_id: PULL, auto_fix: BLOCKED }]);
    expect(screen.getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: blocked');
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'bad');
    // calm row: no explanation on the lines
    expect(screen.queryByTestId('pulls.auto-fix.blocked')).toBeNull();
    const panel = details();
    const blocked = within(panel).getByTestId('pulls.auto-fix.blocked');
    expect(blocked).toHaveAttribute('data-reason', 'fork_unwritable');
    expect(within(blocked).getByTestId('pulls.auto-fix.reason')).toHaveTextContent(
      'cannot write the branch in the fork',
    );
    expect(within(blocked).getByTestId('pulls.auto-fix.step')).toHaveTextContent("Install the platform's GitHub App");
    const install = within(blocked).getByTestId('pulls.auto-fix.step.link');
    expect(install).toHaveAttribute('href', INSTALL);
    expect(install).toHaveAttribute('target', '_blank');
    expect(install).toHaveAttribute('rel', 'noopener noreferrer');
    expect(install).toHaveTextContent("Install the platform's GitHub App on the fork's owner");
    expect(screen.queryByTestId('pulls.auto-fix.last')).toBeNull();
    // a step link that is not https is no link
    const frame = {
      wg_id: t.wg,
      epoch: 1,
      tag: row.tag,
      watch: { state: 'conflict', checked_at: '2026-12-14T10:05:00.000Z', current: true },
    };
    const http = { reason: 'fork_unwritable', url: 'http://github.com/apps/dfx-agent/installations/new' };
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, auto_fix: { ...BLOCKED, step: http } }, 0));
    await waitFor(() => expect(screen.queryByTestId('pulls.auto-fix.step.link')).toBeNull());
    expect(screen.getByTestId('pulls.auto-fix.step')).toHaveTextContent("Install the platform's GitHub App");
    // a blocked state without the hub's step still names the step of its reason, without a link
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, auto_fix: { ...BLOCKED, step: null } }, 0));
    expect(screen.getByTestId('pulls.auto-fix.step')).toHaveTextContent("Install the platform's GitHub App");
    expect(screen.queryByTestId('pulls.auto-fix.step.link')).toBeNull();
    // another reason has its own step
    const step = { reason: 'no_task', url: null };
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, auto_fix: { ...BLOCKED, reason: 'no_task', step } }, 0));
    await waitFor(() =>
      expect(screen.getByTestId('pulls.auto-fix.step')).toHaveTextContent('Link the pull request to an open task'),
    );
    // the session took the instruction: the row changes without a reload
    act(
      () =>
        void applyFrame(
          t.store,
          'pr_watch',
          {
            ...frame,
            auto_fix: {
              ...FIX,
              state: 'taken',
              // a reason the hub still names beside another state shows no blocked step
              reason: 'fork_unwritable',
              last_ordered_at: '2026-12-14T10:05:00.000Z',
              order: { id: ORDER, state: 'taken', at: '2026-12-14T10:05:00.000Z' },
            },
          },
          0,
        ),
    );
    await waitFor(() =>
      expect(screen.getByTestId('pulls.auto-fix')).toHaveTextContent(
        'Conflict auto-fix: the session took the instruction',
      ),
    );
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'good');
    expect(screen.queryByTestId('pulls.auto-fix.blocked')).toBeNull();
    expect(screen.getByTestId('pulls.auto-fix.last')).toBeVisible();
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, auto_fix: { ...FIX, state: 'ordered' } }, 0));
    await waitFor(() => expect(screen.getByTestId('pulls.auto-fix')).toHaveTextContent('instruction ordered'));
  });

  it('shows nothing while the hub has the feature off, and nothing for a link without auto_fix', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: REF });
    const plain = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    await tab(t, [{ ...row, pull_id: PULL, auto_fix: BLOCKED }, plain]);
    expect(screen.queryByTestId('pulls.auto-fix')).toBeNull();
    const [first, second] = screen.getAllByTestId('pulls.item');
    expect(within(details(first)).queryByTestId('pulls.auto-fix.details')).toBeNull();
    feature(t, true);
    await waitFor(() =>
      expect(within(first!).getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: blocked'),
    );
    expect(within(first!).getByTestId('pulls.auto-fix.details')).toBeVisible();
    expect(within(second!).queryByTestId('pulls.auto-fix')).toBeNull();
    expect(within(details(second)).queryByTestId('pulls.auto-fix.details')).toBeNull();
    feature(t, false);
    await waitFor(() => expect(screen.queryByTestId('pulls.auto-fix')).toBeNull());
    expect(screen.queryByTestId('pulls.auto-fix.details')).toBeNull();
  });

  it('offers no switch for an ended link nor for a link the hub has not mapped to its pull request', async () => {
    const t = await taskWorld();
    feature(t, true);
    const ended = await sealedRow(t, { task: TASK, ref: REF, outcome: 'merged' });
    const unmapped = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    await tab(t, [
      { ...ended, pull_id: PULL, auto_fix: { ...FIX, effective: false } },
      { ...unmapped, auto_fix: FIX },
    ]);
    for (const row of screen.getAllByTestId('pulls.item')) {
      expect(within(row).getByTestId('pulls.auto-fix')).toBeVisible();
      const panel = details(row);
      expect(within(panel).queryByTestId('pulls.auto-fix.switch')).toBeNull();
      // nothing to say in the details: neither blocked nor switchable
      expect(within(panel).queryByTestId('pulls.auto-fix.details')).toBeNull();
    }
  });

  it('offers no switch for a reader, who still sees the step', async () => {
    const r = await taskWorld({ member: true });
    feature(r, true);
    const one = await idOf('wg auto-fix read');
    await r.world.batch(r.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await r.world.batch(r.ada, [{ type: 'grant', subject: r.me.id, wg: one, access: 'read' }]);
    act(() => {
      setLog(r.store, r.org, r.world.log!);
      addKeys(r.store, r.org, r.world.held.get(r.me.id)!);
    });
    const row = await sealedRow(r, { task: TASK, ref: REF, linkedBy: r.ada.id, wg: one });
    await tab(r, [{ ...row, pull_id: PULL, auto_fix: BLOCKED }], one);
    const reader = screen.getByTestId('pulls.item');
    // the pull request is opened and mapped (a switch would be offered to a writer), the reader sees the step only
    expect(within(reader).getByTestId('pulls.name')).toHaveTextContent('Org/App#7');
    const panel = details(reader);
    expect(within(panel).getByTestId('pulls.auto-fix.step.link')).toHaveAttribute('href', INSTALL);
    expect(within(panel).queryByTestId('pulls.auto-fix.switch')).toBeNull();
  });

  it('has a text for every reason, step and state in both languages', () => {
    const catalogs = [en, de] as Record<string, string>[];
    for (const catalog of catalogs) {
      for (const reason of AUTO_FIX_REASONS) {
        expect(catalog[`auto-fix.reason.${reason}`], reason).toBeTruthy();
        expect(catalog[`auto-fix.step.${reason}`], reason).toBeTruthy();
      }
      for (const state of [...AUTO_FIX_STATES, 'off', 'not-effective']) {
        expect(catalog[`auto-fix.state.${state}`], state).toBeTruthy();
      }
      expect(catalog['auto-fix.step.link']).toBeTruthy();
    }
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
    // the German texts say "Task", never "Aufgabe"
    for (const [key, text] of Object.entries(de as Record<string, string>)) {
      if (key.startsWith('auto-fix.')) expect(text, key).not.toMatch(/Aufgabe/);
    }
  });
});
