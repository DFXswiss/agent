// U-WEB-ui-ci-waits (contracts/changes/CI-WAITS.md): the tab "CI" of a task names its checks that wait for a device -
// why, since when and what each device lacks -, reads the list again at the live frame and after a reconnect, keeps it
// over a failed read, says when it does not show every one, and shows at the address of a run only its own.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useParams } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import answer from '../../../contracts/fixtures/api/task-ci-runs.response/valid/waiting.json';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { putTasks } from '../../src/core/store/slices/tasks';
import { CiTab } from '../../src/ui/task-tabs/ci/CiTab';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ROUTE = `GET /v1/tasks/${TASK}/ci-runs`;
const [lint, unit] = answer.waiting;
const OTHER = '01930045-0000-7000-8000-000000000045';

function Tab() {
  const { org, task } = useParams() as { readonly org: string; readonly task: string };
  return <CiTab orgId={org} taskId={task} />;
}

type Json = Record<string, unknown>;

/** The tab over a hub whose list of waiting checks is `waits()`; the reads of the runs find none. */
async function show(waits: () => Json, search = '?tab=ci') {
  const t: TaskWorld = await taskWorld();
  putTasks(t.store, [taskRow(t)]);
  const none = { runs: [], next_before: null, total: 0, waiting: [], waiting_total: 0 };
  t.client.on(ROUTE, (_body, target) => (target.includes('?limit=1&') ? { ...none, ...waits() } : none));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  mount(t, [{ path: '/o/:org/t/:task', element: <Tab /> }], `/o/${t.org}/t/${TASK}${search}`);
  return t;
}

const list = (waiting: readonly unknown[], total = waiting.length): Json => ({ waiting, waiting_total: total });
const frame = (t: TaskWorld) =>
  act(() => void applyFrame(t.store, 'ci_waits', { org_id: t.org, wg_id: t.wg, task_id: TASK }, 0));
const entries = () =>
  screen.queryAllByTestId('ci.wait').map((row) => [
    row.dataset.run,
    row.dataset.why,
    within(row).getByTestId('ci.wait.checks').textContent,
  ]);

describe('the checks that wait for a device', () => {
  it('stand above the runs with their reason and what each device lacks', async () => {
    await show(() => list([lint, unit]));
    await waitFor(() =>
      expect(entries()).toEqual([
        [lint!.run, 'room', 'lint (2 CPU)'],
        [lint!.run, 'none', 'unit (4 CPU)'],
      ]),
    );
    const [first, second] = screen.getAllByTestId('ci.wait');
    expect(within(first!).getByTestId('ci.wait.head')).toHaveTextContent('example-org/example-repo #7 at aaaaaaaaaaaa');
    expect(within(first!).getByTestId('ci.wait.why')).toHaveTextContent('No device can take it, judged at');
    expect(within(first!).getByTestId('ci.wait.why').querySelector('time')).toHaveAttribute('datetime', lint!.since);
    expect(
      within(first!)
        .getAllByTestId('ci.wait.devices')
        .map((line) => [line.dataset.reason, line.textContent]),
    ).toEqual([
      ['paused', 'Closed for new work: Device without a name'],
      ['memory', 'Not enough free memory: Device without a name'],
    ]);
    // never the ID of a device
    expect(screen.getByTestId('ci.waits')).not.toHaveTextContent(lint!.devices[0]!.device_id);
    expect(within(second!).getByTestId('ci.wait.why')).toHaveTextContent('The hub has judged no device for it yet');
    expect(within(second!).getByTestId('ci.wait.why').querySelector('time')).toBeNull();
    expect(screen.queryByTestId('ci.waits.cut')).toBeNull();
  });

  it('are read again at the live frame and after a reconnect, and a failed read keeps them', async () => {
    let waits: () => Json = () => list([lint]);
    const t = await show(() => waits());
    await waitFor(() => expect(entries()).toHaveLength(1));
    waits = () => list([{ ...lint, why: 'queue', devices: [] }]);
    frame(t);
    await waitFor(() => expect(entries()).toEqual([[lint!.run, 'queue', 'lint (2 CPU)']]));
    waits = () => {
      throw new HubError('unavailable', 503);
    };
    frame(t);
    expect(await screen.findByTestId('ci.waits.failed')).toBeInTheDocument();
    expect(entries()).toHaveLength(1);
    waits = () => list([{ ...lint, why: 'busy', devices: [] }]);
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(entries()).toEqual([[lint!.run, 'busy', 'lint (2 CPU)']]));
    expect(screen.queryByTestId('ci.waits.failed')).toBeNull();
    waits = () => list([]);
    act(() => t.store.update('connection', (state) => ({ ...state, round: state.round + 1 })));
    await waitFor(() => expect(screen.queryByTestId('ci.waits')).toBeNull());
  });

  it('say how many of them are shown when it is not every one', async () => {
    const heads = Array.from({ length: 12 }, (_, n) => ({
      ...lint,
      run: `01930045-0000-7000-8000-0000000000${String(n).padStart(2, '0')}`,
    }));
    await show(() => list(heads, 57));
    await waitFor(() => expect(entries()).toHaveLength(10));
    expect(screen.getByTestId('ci.waits.cut')).toHaveTextContent('Shows 10 of 57 waiting checks');
  });

  it('are those of the run alone at its address, in place of "not known"', async () => {
    let own = true;
    const t = await show(() => list(own ? [lint, { ...lint, run: OTHER }] : [lint]), `?tab=ci&run=${OTHER}`);
    await waitFor(() => expect(entries()).toEqual([[OTHER, 'room', 'lint (2 CPU)']]));
    await waitFor(() => expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'ready'));
    expect(screen.queryByTestId('ci.empty')).toBeNull();
    expect(screen.queryByTestId('ci.waits.cut')).toBeNull();
    own = false;
    frame(t);
    expect(await screen.findByTestId('ci.empty')).toHaveTextContent('This run of the CI checks is not known');
    expect(entries()).toEqual([]);
  });

  it('say at the address of a run that their read failed, and read them again with the run', async () => {
    let fail = true;
    await show(
      () => {
        if (fail) throw new HubError('unavailable', 503);
        return list([{ ...lint, run: OTHER }]);
      },
      `?tab=ci&run=${OTHER}`,
    );
    expect(await screen.findByTestId('ci.waits.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(entries()).toEqual([[OTHER, 'room', 'lint (2 CPU)']]));
  });
});
