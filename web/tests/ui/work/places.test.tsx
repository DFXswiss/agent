// U-WEB-work-places (ADR-906 section 2, "Keys everywhere"; WM-06): places of the web client that name a task in their
// own words take its key where it has one while work management is on - the task of a pull request on a repository's
// page and in the answer "Who worked on it", a task of the cost monitoring, the task a working mode was passed on from,
// the alert of the grouping by person, the task a person request captured on its operation card, a task's description
// with a key link - and keep their words otherwise.
import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { TaskCosts } from '../../../src/core/costs/costs';
import type { OperationView } from '../../../src/core/operations/view';
import type { Responsible } from '../../../src/core/pulls/responsible';
import { CardBody, capturedTask } from '../../../src/ui/chat-items/operation/Card';
import { ResponsibleAnswer } from '../../../src/ui/pulls/Responsible';
import { TaskModes } from '../../../src/ui/screens/task/TaskModes';
import { UnresolvedOpeners } from '../../../src/ui/screens/tasks/Grouping';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { RepoTaskName } from '../../../src/ui/screens/repos/repoPulls';
import { TaskName as CostTaskName } from '../../../src/ui/screens/costs/parts';
import { TaskFields } from '../../../src/ui/screens/task/TaskFields';
import { TaskOrg } from '../../../src/ui/task-org';
import { taskRow } from '../../core/tasks/world';
import { names, putSealed, sealed, setSwitch, TOPIC } from '../../core/work/fixtures';
import { selectTitles } from '../../../src/ui/screens/monitoring/view';
import type { MonitoredSession } from '../../../src/core/monitoring/overview';
import { mountWork, workWorld, type WorkWorld } from './world';

const TASK = '0190f000-0000-7000-8000-00000000a001';

function stored(t: WorkWorld, key: boolean) {
  putSealed(t.store, t.org, names(t.org));
  const row = taskRow(t, { task_id: TASK, number: 9, key: key ? { topic_id: TOPIC, number: 12 } : null });
  t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, [TASK]: row } }));
  return row;
}

function titled(t: WorkWorld, meta: Record<string, string>) {
  const event = sealed(t.wg, 1, 'task.meta', 'unused', meta);
  putSealed(t.store, t.wg, [{ ...event, header: { ...event.header!, task: TASK, author: t.me.id } }]);
}

const cost: TaskCosts = { taskId: TASK, number: 9, wgId: '', readable: true, realMicroUsd: 0, computedMicroUsd: 0 };

describe('a place that names a task in its own words', () => {
  it('names the task of a pull request by its key, else by its number', async () => {
    const t = await workWorld();
    stored(t, true);
    const view = mountWork(
      t,
      <>
        <span data-testid="keyed">
          <RepoTaskName task={TASK} number={9} />
        </span>
        <span data-testid="unknown">
          <RepoTaskName task="other" number={null} />
        </span>
      </>,
    );
    expect(screen.getByTestId('keyed')).toHaveTextContent('Task SEC-12');
    expect(screen.getByTestId('unknown')).not.toHaveTextContent('SEC');
    view.unmount();
    const off = await workWorld(false);
    stored(off, true);
    mountWork(off, <RepoTaskName task={TASK} number={9} />);
    expect(screen.queryByText(/SEC-12/)).toBeNull();
  });

  it('names a task of the cost monitoring by its key before its title', async () => {
    const t = await workWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: stored(t, true), sessions: [] }));
    stored(t, true);
    const view = mountWork(t, <CostTaskName task={cost} org={t.org} />);
    // the title not read yet: the key alone
    expect(screen.getByTestId('costs.task.link')).toHaveTextContent(/^SEC-12$/);
    view.unmount();
    titled(t, { title: 'Fix the login' });
    mountWork(t, <CostTaskName task={cost} org={t.org} />);
    expect(screen.getByTestId('costs.task.link')).toHaveTextContent(/^SEC-12 Fix the login$/);
  });

  it('keeps the number of a cost task without a key', async () => {
    const t = await workWorld();
    stored(t, false);
    titled(t, { title: 'Fix the login' });
    mountWork(t, <CostTaskName task={cost} org={t.org} />);
    expect(screen.getByTestId('costs.task.link')).not.toHaveTextContent('SEC');
    expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Fix the login');
  });

  it('names a session of the monitoring by the key of its task, read again when the rows or the switch change', async () => {
    const t = await workWorld(false);
    titled(t, { title: 'Fix the login' });
    const select = selectTitles([{ wg_id: t.wg, task_id: TASK } as unknown as MonitoredSession]);
    const first = select(t.store.getState());
    expect(first.get(TASK)).toBe('Fix the login');
    expect(select(t.store.getState())).toBe(first);
    stored(t, true);
    expect(select(t.store.getState()).get(TASK)).toBe('Fix the login');
    setSwitch(t.store, true);
    expect(select(t.store.getState()).get(TASK)).toBe('SEC-12 Fix the login');
    // the reader's log goes and comes back (verified late): the key follows it, by the handle meanwhile
    const orgs = t.store.getState().orgs;
    const { [t.org]: _gone, ...rest } = orgs.byId;
    t.store.update('orgs', () => ({ ...orgs, byId: rest }));
    expect(select(t.store.getState()).get(TASK)).toBe('#9 Fix the login');
    t.store.update('orgs', () => orgs);
    expect(select(t.store.getState()).get(TASK)).toBe('SEC-12 Fix the login');
  });

  it('names the responsible task of a pull request by its key before its title, else by its number', async () => {
    const PULL = { repo: 'Org/App', number: 7 };
    const found = (t: WorkWorld): Responsible => ({
      linked: true,
      task: {
        taskId: TASK,
        orgId: t.org,
        wgId: t.wg,
        number: 9,
        title: 'Fix the login',
        person: null,
        personError: 'older_hub',
      },
      others: { tasks: [], total: 0, next: null, truncated: false },
      unverified: 0,
    });
    const t = await workWorld();
    stored(t, true);
    const view = mountWork(t, <ResponsibleAnswer pull={PULL} org={t.org} wg={t.wg} found={found(t)} />);
    expect(screen.getByTestId('pulls.responsible.link')).toHaveTextContent(/^SEC-12 Fix the login$/);
    view.unmount();
    const off = await workWorld(false);
    stored(off, true);
    mountWork(off, <ResponsibleAnswer pull={PULL} org={off.org} wg={off.wg} found={found(off)} />);
    expect(screen.getByTestId('pulls.responsible.link')).toHaveTextContent(/^#9 Fix the login$/);
  });

  it('names the task a working mode was passed on from by its key, else by its number', async () => {
    const inherited = (t: WorkWorld) =>
      taskRow(t, {
        task_id: '0190f000-0000-7000-8000-00000000a002',
        modes: [
          {
            mode: 'test',
            version: 1,
            chosen_by: t.me.id,
            way: 'inherited',
            origin_task: TASK,
            changed_at: '2026-11-26T10:00:00.000Z',
          },
        ],
      });
    const title = () => screen.getByTestId('task.modes.title').getAttribute('title');
    const t = await workWorld();
    t.client.on('GET /v1/modes', () => ({ modes: [] }));
    stored(t, true);
    const view = mountWork(t, <TaskModes row={inherited(t)} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(title()).toContain('passed on from task SEC-12'));
    view.unmount();
    const off = await workWorld(false);
    off.client.on('GET /v1/modes', () => ({ modes: [] }));
    stored(off, true);
    mountWork(off, <TaskModes row={inherited(off)} writer={false} directory={EMPTY_DIRECTORY} />);
    await waitFor(() => expect(title()).toContain('passed on from task #9'));
  });

  it('names a task whose opener is unknown by its key in the alert of the grouping by person', async () => {
    const t = await workWorld();
    const row = stored(t, true);
    const plain = taskRow(t, { task_id: '0190f000-0000-7000-8000-00000000a003', number: 10, key: null });
    const view = mountWork(t, <UnresolvedOpeners rows={[row, plain]} />);
    expect(screen.getByTestId('tasks.group.person.unresolved')).toHaveTextContent('SEC-12, #10');
    view.unmount();
    const off = await workWorld(false);
    mountWork(off, <UnresolvedOpeners rows={[stored(off, true), plain]} />);
    expect(screen.getByTestId('tasks.group.person.unresolved')).toHaveTextContent('#9, #10');
  });

  it('names the task a person request captured by its key on the operation card, else by its title', async () => {
    const view: OperationView = {
      id: 'op1',
      type: 'person.request',
      state: 'succeeded',
      errorCode: null,
      errorMessage: null,
      duplicateOf: null,
      sessionId: null,
      createdAt: null,
      row: null,
      params: { status: 'missing' },
      result: {
        status: 'verified',
        at: '2026-11-26T10:00:00.000Z',
        value: { status: 'succeeded', result: { task_id: TASK }, error: null },
      },
      subject: 'Release window',
      facts: [],
      listing: null,
      issue: null,
      testRun: null,
    };
    const t = await workWorld();
    stored(t, true);
    const card = mountWork(t, <CardBody view={view} org={t.org} wg={t.wg} task="t1" />);
    expect(screen.getByTestId('operation.subject')).toHaveTextContent(/^SEC-12 Release window$/);
    card.unmount();
    // another type, or a request whose result is not verified, names no task
    expect(capturedTask({ ...view, type: 'human.question' })).toBe('');
    expect(capturedTask({ ...view, result: { status: 'missing' } })).toBe('');
    expect(
      capturedTask({
        ...view,
        result: { status: 'verified', at: '', value: { status: 'failed', result: null, error: null } },
      }),
    ).toBe('');
    const off = await workWorld(false);
    stored(off, true);
    mountWork(off, <CardBody view={view} org={off.org} wg={off.wg} task="t1" />);
    expect(screen.getByTestId('operation.subject')).toHaveTextContent(/^Release window$/);
  });

  it('links a key in the description of a task', async () => {
    const t = await workWorld();
    const row = stored(t, true);
    titled(t, { title: 'Fix the login', description: 'Blocked by SEC-3.' });
    mountWork(t, <TaskFields row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('Blocked by SEC-3.');
    expect(screen.getByTestId('work.keyref')).toHaveAttribute('data-key', 'SEC-3');
  });

  it("links a key in the task's org on a page whose address names none (the hosted orchestrator, ADR-763 §3a)", async () => {
    const t = await workWorld();
    const row = stored(t, true);
    titled(t, { title: 'Fix the login', description: 'Blocked by SEC-3.' });
    const fields = <TaskFields row={row} writer={false} directory={EMPTY_DIRECTORY} />;
    // inside the task page (its org provided) at `/orchestrator`: the key links
    const view = mountWork(t, <TaskOrg.Provider value={t.org}>{fields}</TaskOrg.Provider>, { at: '/orchestrator' });
    expect(screen.getByTestId('work.keyref')).toHaveAttribute('data-key', 'SEC-3');
    view.unmount();
    // the same text there without a task page names no org: it stays plain
    mountWork(t, fields, { at: '/orchestrator' });
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('Blocked by SEC-3.');
    expect(screen.queryByTestId('work.keyref')).toBeNull();
  });
});
