// Conflict auto-fix in jsdom (ADR-1088 sections 7, 8, 10 and 13, calm row C6): the list reads the auto-fix of its
// pull requests from the hub by repository and number with every load (one request for the rows); on the row's second
// line only the one-line state "Conflict auto-fix: <state>" as the hub decided it and when it last fired; in the row's
// "Details" a blocked state's reason and the step that unblocks it with the hub's install link (https only), and the
// switch of a writer or an admin, sent by owner, name and number (none for a reader, an ended link or a pull request
// the hub does not hold); nothing while the hub has the feature `auto_fix_conflicts` off, and every reason and state in both
// languages.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import de from '../../src/core/i18n/lazy/pulls.de.json';
import en from '../../src/core/i18n/lazy/pulls.en.json';
import { HubError } from '../../src/core/net/signedFetch';
import { AUTO_FIX_REASONS, AUTO_FIX_STATES } from '../../src/core/pulls/autoFix';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { TaskPullsScreen } from '../../src/ui/screens/task/TaskPullsScreen';
import { PullsTab } from '../../src/ui/task-tabs/pulls/PullsTab';
import { idOf } from '../core/log/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn } from './reach';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ORDER = '0190f000-0000-7000-8000-0000000000f1';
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

const READ = (t: TaskWorld) => `GET /v1/orgs/${t.org}/pulls/auto-fix`;
const asked = (target: string): string[] => new URLSearchParams(target.split('?')[1]).getAll('pull');

/** The hub's read by repository and number: each asked pull request in order, null for one it does not hold. */
function hub(t: TaskWorld, held: Readonly<Record<string, unknown>>) {
  t.client.on(READ(t), (_body, target) => ({
    items: asked(target).map((pull) => ({ pull: pull.toLowerCase(), auto_fix: held[pull.toLowerCase()] ?? null })),
  }));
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

/** Opens the dialog of every listed row of a list (the design): the auto-merge and auto-fix lines stand there. */
function openAll(): void {
  for (const toggle of screen.queryAllByTestId('pulls.details.toggle')) {
    const item = toggle.closest('[data-testid="pulls.item"]');
    if (item !== null && item.querySelector('[role="dialog"]') === null) fireEvent.click(toggle);
  }
}
const opened = () => {
  openAll();
  return screen;
};

describe('the conflict auto-fix of a linked pull request', () => {
  it('shows the hub’s state on one line, and a writer switches it off and on in the details', async () => {
    const t = await taskWorld();
    feature(t, true);
    const row = await sealedRow(t, { task: TASK, ref: REF });
    const fired = {
      ...FIX,
      state: 'handed',
      last_ordered_at: '2026-12-14T10:02:00.000Z',
      order: { id: ORDER, state: 'handed', at: '2026-12-14T10:02:00.000Z' },
    };
    hub(t, { 'org/app#7': fired });
    await tab(t, [row]);
    const line = await waitFor(() => opened().getByTestId('pulls.auto-fix'));
    expect(line).toHaveTextContent('Conflict auto-fix: instruction handed to the session');
    expect(opened().getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'busy');
    expect(opened().getByTestId('pulls.auto-fix.last')).toHaveTextContent('last sent');
    // the exact time on demand, never the hub's text
    expect(opened().getByTestId('pulls.auto-fix.last')).not.toHaveTextContent('2026-12-14T10:02');
    // the line and the switch stand in the row's dialog (the design: the row keeps its cells)
    const panel = details();
    expect(within((openAll(), panel)).queryByTestId('pulls.auto-fix.blocked')).toBeNull();
    const toggle = within((openAll(), panel)).getByTestId('pulls.auto-fix.switch');
    expect(toggle).toHaveAttribute('role', 'switch');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(toggle).toHaveTextContent('Switch conflict auto-fix off');
    const route = `PUT /v1/orgs/${t.org}/pulls/Org/App/7/auto-fix`;
    t.client.on(route, (body) => ({ ...fired, setting: (body as { setting: string }).setting, effective: false }));
    fireEvent.click(toggle);
    await waitFor(() => expect(opened().getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: off'));
    expect(t.client.of(route)[0]!.body).toEqual({ setting: 'off' });
    expect(opened().getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'neutral');
    expect(opened().getByTestId('pulls.auto-fix.switch')).toHaveAttribute('aria-checked', 'false');
    expect(opened().getByTestId('pulls.auto-fix.switch')).toHaveTextContent('Switch conflict auto-fix on');
    // the hub's answer, not the click, decides the line: on but not in effect
    t.client.on(route, () => ({ ...FIX, effective: false }));
    fireEvent.click(opened().getByTestId('pulls.auto-fix.switch'));
    await waitFor(() =>
      expect(opened().getByTestId('pulls.auto-fix')).toHaveTextContent('on, not in effect for this pull request now'),
    );
    expect(t.client.of(route)[1]!.body).toEqual({ setting: 'on' });
    // a refusal is shown in words and the line stays the hub's last answer
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(opened().getByTestId('pulls.auto-fix.switch'));
    const failed = await waitFor(() => opened().getByTestId('pulls.auto-fix.failed'));
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed.textContent).not.toContain('forbidden');
    expect(opened().getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-state', 'not-effective');
    // the rows' auto-fix was read once, with the load
    expect(t.client.of(READ(t))).toHaveLength(1);
  });

  it('reads every row’s pull request in one request and shows each its own state; a blocked one explains itself in the details', async () => {
    const t = await taskWorld();
    feature(t, true);
    const https = await sealedRow(t, { task: TASK, ref: REF });
    const http = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Http', number: 2 } });
    const none = await sealedRow(t, { task: TASK, ref: { repo: 'Org/None', number: 3 } });
    const noTask = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Task', number: 4 } });
    const taken = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Taken', number: 5 } });
    hub(t, {
      'org/app#7': BLOCKED,
      'org/http#2': { ...BLOCKED, step: { reason: 'fork_unwritable', url: 'http://github.com/apps/dfx-agent' } },
      'org/none#3': { ...BLOCKED, step: null },
      'org/task#4': { ...BLOCKED, reason: 'no_task', step: { reason: 'no_task', url: null } },
      // a reason the hub still names beside another state shows no blocked step
      'org/taken#5': {
        ...FIX,
        state: 'taken',
        reason: 'fork_unwritable',
        last_ordered_at: '2026-12-14T10:05:00.000Z',
        order: { id: ORDER, state: 'taken', at: '2026-12-14T10:05:00.000Z' },
      },
    });
    await tab(t, [https, http, none, noTask, taken]);
    await waitFor(() => expect(opened().getAllByTestId('pulls.auto-fix')).toHaveLength(5));
    const calls = t.client.of(READ(t));
    expect(calls).toHaveLength(1);
    expect([...asked(calls[0]!.target)].sort()).toEqual(
      ['Org/App#7', 'Org/Http#2', 'Org/None#3', 'Org/Task#4', 'Org/Taken#5'].sort(),
    );
    const row = (pull: string) => screen.getAllByTestId('pulls.item').find((item) => item.dataset.pull === pull)!;
    // calm row: the blocked state on one line, no explanation on the lines
    expect(within((openAll(), row('Org/App#7'))).getByTestId('pulls.auto-fix')).toHaveTextContent(
      'Conflict auto-fix: blocked',
    );
    expect(within((openAll(), row('Org/App#7'))).getByTestId('pulls.auto-fix.state')).toHaveAttribute(
      'data-tone',
      'bad',
    );
    const blocked = within(details(row('Org/App#7'))).getByTestId('pulls.auto-fix.blocked');
    expect(blocked).toHaveAttribute('data-reason', 'fork_unwritable');
    expect(within((openAll(), blocked)).getByTestId('pulls.auto-fix.reason')).toHaveTextContent(
      'cannot write the branch in the fork',
    );
    expect(within((openAll(), blocked)).getByTestId('pulls.auto-fix.step')).toHaveTextContent(
      "Install the platform's GitHub App",
    );
    const install = within((openAll(), blocked)).getByTestId('pulls.auto-fix.step.link');
    expect(install).toHaveAttribute('href', INSTALL);
    expect(install).toHaveAttribute('target', '_blank');
    expect(install).toHaveAttribute('rel', 'noopener noreferrer');
    expect(install).toHaveTextContent("Install the platform's GitHub App on the fork's owner");
    expect(within((openAll(), row('Org/App#7'))).queryByTestId('pulls.auto-fix.last')).toBeNull();
    // a step link that is not https is no link, and a blocked state without the hub's step still names its step
    for (const pull of ['Org/Http#2', 'Org/None#3']) {
      const panel = details(row(pull));
      expect(within((openAll(), panel)).getByTestId('pulls.auto-fix.step')).toHaveTextContent(
        "Install the platform's GitHub App",
      );
      expect(within((openAll(), panel)).queryByTestId('pulls.auto-fix.step.link')).toBeNull();
    }
    // another reason has its own step
    expect(within(details(row('Org/Task#4'))).getByTestId('pulls.auto-fix.step')).toHaveTextContent(
      'Link the pull request to an open task',
    );
    const took = row('Org/Taken#5');
    expect(within((openAll(), took)).getByTestId('pulls.auto-fix')).toHaveTextContent(
      'Conflict auto-fix: the session took the instruction',
    );
    expect(within((openAll(), took)).getByTestId('pulls.auto-fix.state')).toHaveAttribute('data-tone', 'good');
    expect(within((openAll(), took)).getByTestId('pulls.auto-fix.last')).toBeVisible();
    expect(within((openAll(), details(took))).queryByTestId('pulls.auto-fix.blocked')).toBeNull();
  });

  it('reads and shows nothing while the hub has the feature off, and reads the list anew when it is switched on', async () => {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: REF });
    const plain = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Lib', number: 8 } });
    hub(t, { 'org/app#7': BLOCKED });
    await tab(t, [row, plain]);
    expect(t.client.of(READ(t))).toHaveLength(0);
    expect(opened().queryByTestId('pulls.auto-fix')).toBeNull();
    const [first, second] = screen.getAllByTestId('pulls.item');
    expect(within((openAll(), details(first))).queryByTestId('pulls.auto-fix.details')).toBeNull();
    feature(t, true);
    await waitFor(() =>
      expect(within((openAll(), first!)).getByTestId('pulls.auto-fix')).toHaveTextContent('Conflict auto-fix: blocked'),
    );
    expect(t.client.of(READ(t))).toHaveLength(1);
    expect(within((openAll(), first!)).getByTestId('pulls.auto-fix.details')).toBeVisible();
    // a pull request the hub does not hold shows nothing of auto-fix and offers no switch
    expect(within((openAll(), second!)).queryByTestId('pulls.auto-fix')).toBeNull();
    expect(within((openAll(), details(second))).queryByTestId('pulls.auto-fix.details')).toBeNull();
    feature(t, false);
    await waitFor(() => expect(opened().queryByTestId('pulls.auto-fix')).toBeNull());
    expect(opened().queryByTestId('pulls.auto-fix.details')).toBeNull();
  });

  it('reads the next page’s pull requests on the list page, and shows nothing for a link without its address', async () => {
    const t = await taskWorld();
    feature(t, true);
    const first = await sealedRow(t, { task: TASK, ref: REF });
    const legacy = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Old', number: 1 } });
    const next = await sealedRow(t, { task: TASK, ref: { repo: 'Org/Next', number: 9 } });
    hub(t, { 'org/app#7': FIX, 'org/old#1': BLOCKED, 'org/next#9': BLOCKED });
    base(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('cursor=')
        ? { items: [next], next_cursor: null }
        : { items: [first, { ...legacy, sealed: null }], next_cursor: 'page-2' },
    );
    mount(
      t,
      [{ path: '/o/:org/t/:task/pulls/linked', element: <TaskPullsScreen /> }],
      `/o/${t.org}/t/${TASK}/pulls/linked`,
    );
    await waitFor(() => expect(opened().getAllByTestId('pulls.auto-fix')).toHaveLength(1));
    // the link whose body is missing names no pull request: it is not asked for and shows nothing
    expect(asked(t.client.of(READ(t))[0]!.target)).toEqual(['Org/App#7']);
    const legacyRow = screen.getAllByTestId('pulls.item').find((item) => item.dataset.pull === '')!;
    expect(within((openAll(), legacyRow)).queryByTestId('pulls.auto-fix')).toBeNull();
    readOn('task.pulls.page.rows');
    await waitFor(() => expect(opened().getAllByTestId('pulls.auto-fix')).toHaveLength(2));
    const calls = t.client.of(READ(t));
    expect(calls).toHaveLength(2);
    expect(asked(calls[1]!.target)).toEqual(['Org/Next#9']);
  });

  it('shows nothing when the read fails', async () => {
    const t = await taskWorld();
    feature(t, true);
    const row = await sealedRow(t, { task: TASK, ref: REF });
    t.client.on(READ(t), () => {
      throw new HubError('unavailable', 503);
    });
    await tab(t, [row]);
    await waitFor(() => expect(t.client.of(READ(t))).toHaveLength(1));
    expect(opened().queryByTestId('pulls.auto-fix')).toBeNull();
    expect(within((openAll(), details())).queryByTestId('pulls.auto-fix.details')).toBeNull();
  });

  it('offers no switch for an ended link, which still shows its line', async () => {
    const t = await taskWorld();
    feature(t, true);
    const ended = await sealedRow(t, { task: TASK, ref: REF, outcome: 'merged' });
    hub(t, { 'org/app#7': { ...FIX, effective: false } });
    await tab(t, [ended]);
    const row = screen.getByTestId('pulls.item');
    expect(await waitFor(() => within((openAll(), row)).getByTestId('pulls.auto-fix'))).toBeVisible();
    const panel = details(row);
    expect(within((openAll(), panel)).queryByTestId('pulls.auto-fix.switch')).toBeNull();
    // nothing to say in the details: neither blocked nor switchable
    expect(within((openAll(), panel)).queryByTestId('pulls.auto-fix.details')).toBeNull();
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
    hub(r, { 'org/app#7': BLOCKED });
    await tab(r, [row], one);
    const reader = screen.getByTestId('pulls.item');
    // the pull request is opened and the hub answered for it (a writer would get the switch), the reader sees the step
    expect(within(reader).getByTestId('pulls.name')).toHaveTextContent('Org/App#7');
    await waitFor(() => within((openAll(), reader)).getByTestId('pulls.auto-fix'));
    const panel = details(reader);
    expect(within((openAll(), panel)).getByTestId('pulls.auto-fix.step.link')).toHaveAttribute('href', INSTALL);
    expect(within((openAll(), panel)).queryByTestId('pulls.auto-fix.switch')).toBeNull();
  });

  it('offers an admin the switch without write access of their own, until the workgroup is archived', async () => {
    const t = await taskWorld({ member: true });
    feature(t, true);
    const one = await idOf('wg auto-fix admin');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: one, access: 'read' }]);
    await t.world.batch(t.ada, [{ type: 'role', subject: t.me.id, role: 'admin' }]);
    act(() => {
      setLog(t.store, t.org, t.world.log!);
      addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    });
    expect(t.world.state.canWriteWg(t.me.id, one)).toBe(false);
    const row = await sealedRow(t, { task: TASK, ref: REF, linkedBy: t.ada.id, wg: one });
    hub(t, { 'org/app#7': BLOCKED });
    await tab(t, [row], one);
    await waitFor(() => opened().getByTestId('pulls.auto-fix'));
    const panel = details();
    expect(within((openAll(), panel)).getByTestId('pulls.auto-fix.switch')).toBeVisible();
    await t.world.batch(t.ada, [{ type: 'wg_archive', wg: one }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    await waitFor(() => expect(opened().queryByTestId('pulls.auto-fix.switch')).toBeNull());
    // the step stays in sight: the archive alone took the switch away
    expect(opened().getByTestId('pulls.auto-fix.step.link')).toHaveAttribute('href', INSTALL);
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
