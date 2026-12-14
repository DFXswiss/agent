// U-WEB-work-places (ADR-906 section 2, "Keys everywhere"; WM-06): places of the web client that name a task in their
// own words take its key where it has one while work management is on - the task of a pull request on a repository's
// page, a task of the cost monitoring, a task's description with a key link - and keep their words otherwise.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { TaskCosts } from '../../../src/core/costs/costs';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { RepoTaskName } from '../../../src/ui/screens/repos/RepoScreen';
import { TaskName as CostTaskName } from '../../../src/ui/screens/costs/parts';
import { TaskFields } from '../../../src/ui/screens/task/TaskFields';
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
  });

  it('links a key in the description of a task', async () => {
    const t = await workWorld();
    const row = stored(t, true);
    titled(t, { title: 'Fix the login', description: 'Blocked by SEC-3.' });
    mountWork(t, <TaskFields row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('Blocked by SEC-3.');
    expect(screen.getByTestId('work.keyref')).toHaveAttribute('data-key', 'SEC-3');
  });
});
