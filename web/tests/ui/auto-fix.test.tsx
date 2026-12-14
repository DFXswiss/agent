// Conflict auto-fix in jsdom (ADR-1088 sections 7, 8 and 10): the line "Conflict auto-fix: <state>" of a linked pull
// request as the hub decided it, when it last fired, a blocked state with its reason and the step that unblocks it,
// the switch of a writer (none for a reader or an ended link), the `pr_watch` frame updating the row, nothing while
// the hub has the feature `auto_fix_conflicts` off, and every reason and state in both languages.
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
const REF = { repo: 'Org/App', number: 7 };
const FIX = {
  setting: 'on',
  effective: true,
  state: 'idle',
  reason: null,
  last_ordered_at: null,
  order: null,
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

describe('the conflict auto-fix of a linked pull request', () => {
  it('shows the hub’s state, and a writer switches it off and on', async () => {
    const t = await taskWorld();
    feature(t, true);
    const row = await sealedRow(t, { task: TASK, ref: REF });
    const fired = { ...FIX, state: 'handed', last_ordered_at: '2026-12-14T10:02:00.000Z' };
    await tab(t, [
      { ...row, auto_fix: { ...fired, order: { id: ORDER, state: 'handed', at: fired.last_ordered_at } } },
    ]);
    const line = screen.getByTestId('pulls.auto-fix');
    expect(line).toHaveTextContent('Conflict auto-fix: instruction handed to the session');
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'busy');
    expect(screen.getByTestId('pulls.auto-fix.last')).toHaveTextContent('last sent');
    // the exact time on demand, never the hub's text
    expect(screen.getByTestId('pulls.auto-fix.last')).not.toHaveTextContent('2026-12-14T10:02');
    expect(screen.queryByTestId('pulls.auto-fix.blocked')).toBeNull();
    const toggle = screen.getByTestId('pulls.auto-fix.switch');
    expect(toggle).toHaveAttribute('role', 'switch');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(toggle).toHaveTextContent('Switch conflict auto-fix off');
    const route = `PUT /v1/workgroups/${t.wg}/pr-links/1/${row.tag}/auto-fix`;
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

  it('shows a blocked state with its reason and the step that unblocks it, and follows the pr_watch frame', async () => {
    const t = await taskWorld();
    feature(t, true);
    const row = await sealedRow(t, { task: TASK, ref: REF });
    await tab(t, [{ ...row, auto_fix: { ...FIX, state: 'blocked', reason: 'fork_unwritable' } }]);
    expect(screen.getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: blocked');
    expect(screen.getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'bad');
    const blocked = screen.getByTestId('pulls.auto-fix.blocked');
    expect(blocked).toHaveAttribute('data-reason', 'fork_unwritable');
    expect(within(blocked).getByTestId('pulls.auto-fix.reason')).toHaveTextContent(
      'cannot write the branch in the fork',
    );
    expect(within(blocked).getByTestId('pulls.auto-fix.step')).toHaveTextContent("Install the platform's GitHub App");
    expect(screen.queryByTestId('pulls.auto-fix.last')).toBeNull();
    // the device's report arrives: the row changes without a reload
    const frame = {
      wg_id: t.wg,
      epoch: 1,
      tag: row.tag,
      watch: { state: 'conflict', checked_at: '2026-12-14T10:05:00.000Z', current: true },
      auto_fix: {
        ...FIX,
        state: 'taken',
        // a reason the hub still names beside another state shows no blocked step
        reason: 'fork_unwritable',
        last_ordered_at: '2026-12-14T10:05:00.000Z',
        order: { id: ORDER, state: 'taken', at: '2026-12-14T10:05:00.000Z' },
      },
    };
    act(() => void applyFrame(t.store, 'pr_watch', frame, 0));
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
    await tab(t, [{ ...row, auto_fix: FIX }, plain]);
    expect(screen.queryByTestId('pulls.auto-fix')).toBeNull();
    expect(screen.queryByTestId('pulls.auto-fix.switch')).toBeNull();
    feature(t, true);
    const [first, second] = screen.getAllByTestId('pulls.item');
    await waitFor(() =>
      expect(within(first!).getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: on'),
    );
    expect(within(second!).queryByTestId('pulls.auto-fix')).toBeNull();
    feature(t, false);
    await waitFor(() => expect(screen.queryByTestId('pulls.auto-fix')).toBeNull());
  });

  it('offers no switch for an ended link', async () => {
    const t = await taskWorld();
    feature(t, true);
    const ended = await sealedRow(t, { task: TASK, ref: REF, outcome: 'merged' });
    await tab(t, [{ ...ended, auto_fix: { ...FIX, effective: false } }]);
    expect(screen.getByTestId('pulls.auto-fix')).toBeVisible();
    expect(screen.queryByTestId('pulls.auto-fix.switch')).toBeNull();
  });

  it('offers no switch for a reader', async () => {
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
    await tab(r, [{ ...row, auto_fix: { ...FIX, state: 'blocked', reason: 'no_task' } }], one);
    const reader = screen.getByTestId('pulls.item');
    // the pull request is opened (a switch would be offered to a writer), the reader sees the line only
    expect(within(reader).getByTestId('pulls.name')).toHaveTextContent('Org/App#7');
    expect(within(reader).getByTestId('pulls.auto-fix.step')).toHaveTextContent(
      'Link the pull request to an open task',
    );
    expect(within(reader).queryByTestId('pulls.auto-fix.switch')).toBeNull();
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
    }
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
  });
});
