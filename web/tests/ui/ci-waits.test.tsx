// U-WEB-ui-ci-waits (contracts/changes/CI-WAITS.md): the tab "CI" of a task names its checks that wait for a device -
// why, since when and what each device lacks -, reads the list again at the live frame and after a reconnect, keeps it
// over a failed read, shows the first ten with the way to the list page of them all, and at the address of a run only its
// own; the list page brings them page by page.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useParams } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import answer from '../../../contracts/fixtures/api/task-ci-runs.response/valid/waiting.json';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { putTasks } from '../../src/core/store/slices/tasks';
import { CiWaitingScreen } from '../../src/ui/screens/task/CiScreen';
import { CiTab } from '../../src/ui/task-tabs/ci/CiTab';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn } from './reach';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ROUTE = `GET /v1/tasks/${TASK}/ci-runs`;
const [lint, unit] = answer.waiting;
const OTHER = '01930045-0000-7000-8000-000000000045';

function Tab() {
  const { org, task } = useParams() as { readonly org: string; readonly task: string };
  return <CiTab orgId={org} taskId={task} />;
}

type Json = Record<string, unknown>;

const PATHS = [
  { path: '/o/:org/t/:task', element: <Tab /> },
  { path: '/o/:org/t/:task/ci/waiting', element: <CiWaitingScreen /> },
];

/** The tab, or the page at `place`, over a hub that answers `waits` for what is asked of the list of waiting checks; the
 *  reads of the runs find none. */
async function show(waits: (asked: URLSearchParams) => Json | Promise<Json>, place = '?tab=ci') {
  const t: TaskWorld = await taskWorld();
  putTasks(t.store, [taskRow(t)]);
  const none = { runs: [], next_before: null, total: 0, ...list([]) };
  t.client.on(ROUTE, async (_body, target) => {
    const asked = new URL(target, 'https://hub.example').searchParams;
    return asked.get('limit') === '1' ? { ...none, ...(await waits(asked)) } : none;
  });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  mount(t, PATHS, `/o/${t.org}/t/${TASK}${place}`);
  return t;
}

const NEXT = answer.waiting_next_before;
/** The first page of a longer list: ten checks of as many runs. */
const TEN = Array.from({ length: 10 }, (_, n) => ({ ...lint, run: `01930045-0000-7000-8000-00000000000${n}` }));
const list = (waiting: readonly unknown[], next: string | null = null): Json => ({
  waiting,
  waiting_next_before: next,
});
const frame = (t: TaskWorld) =>
  act(() => void applyFrame(t.store, 'ci_waits', { org_id: t.org, wg_id: t.wg, task_id: TASK }, 0));
const entries = () =>
  screen
    .queryAllByTestId('ci.wait')
    .map((row) => [row.dataset.run, row.dataset.why, within(row).getByTestId('ci.wait.checks').textContent]);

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
    expect(within(first!).getByTestId('ci.wait.why')).toHaveTextContent(
      'Last stored judgement: no device could take it, at',
    );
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
    expect(within(second!).getByTestId('ci.wait.why')).toHaveTextContent('No judgement of the devices is stored');
    expect(within(second!).getByTestId('ci.wait.why').querySelector('time')).toBeNull();
    expect(screen.queryByTestId('ci.waits.overview.show-all')).toBeNull();
  });

  it('are read again at the live frame and after a reconnect, and a failed read keeps them', async () => {
    let waits: () => Json = () => list([lint]);
    const t = await show(() => waits());
    await waitFor(() => expect(entries()).toHaveLength(1));
    waits = () => list([{ ...lint, why: 'queue', devices: [] }]);
    frame(t);
    await waitFor(() => expect(entries()).toEqual([[lint!.run, 'queue', 'lint (2 CPU)']]));
    // the device refused the VM of this check or any other VM, or was lost before it took this one: words true for each
    const refused = lint!.devices.map(({ device_id }) => ({ device_id, reason: 'refused' }));
    waits = () => list([{ ...lint, devices: refused }]);
    frame(t);
    await waitFor(() =>
      expect(screen.getByTestId('ci.wait.devices')).toHaveTextContent(/^Had not taken a VM shortly before: /),
    );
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

  it('are the first ten, with the way to every one of them that keeps the run', async () => {
    const t = await show(() => list(TEN, NEXT));
    await waitFor(() => expect(entries()).toHaveLength(10));
    const all = (org: string) => `/o/${org}/t/${TASK}/ci/waiting`;
    expect(screen.getByTestId('ci.waits.overview.show-all')).toHaveTextContent(/^Show all$/);
    expect(screen.getByTestId('ci.waits.overview.show-all')).toHaveAttribute('href', all(t.org));
    cleanup();
    const { org } = await show(() => list(TEN, NEXT), `?tab=ci&run=${OTHER}`);
    const link = await screen.findByTestId('ci.waits.overview.show-all');
    expect(link).toHaveAttribute('href', `${all(org)}?run=${OTHER}`);
  });

  it('are those of the run alone at its address, in place of "not known"', async () => {
    let own = true;
    const t = await show(
      (asked) => list(own && asked.get('waiting_run') === OTHER ? [{ ...lint, run: OTHER }] : []),
      `?tab=ci&run=${OTHER}`,
    );
    await waitFor(() => expect(entries()).toEqual([[OTHER, 'room', 'lint (2 CPU)']]));
    await waitFor(() => expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'ready'));
    expect(screen.queryByTestId('ci.empty')).toBeNull();
    expect(screen.queryByTestId('ci.waits.overview.show-all')).toBeNull();
    own = false;
    frame(t);
    expect(await screen.findByTestId('ci.empty')).toHaveTextContent('This run of the CI checks is not known');
    expect(entries()).toEqual([]);
  });

  it('leave the run of an address unjudged until they are read', async () => {
    let settle: (found: Json) => void = () => undefined;
    const held = new Promise<Json>((resolve) => (settle = resolve));
    await show(() => held, `?tab=ci&run=${OTHER}`);
    await waitFor(() => expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'ready'));
    expect(screen.getByTestId('ci.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('ci.empty')).toBeNull();
    await act(async () => settle(list([])));
    expect(await screen.findByTestId('ci.empty')).toBeInTheDocument();
  });

  it('say at the address of a run that their read failed, and read them again with the run', async () => {
    let fail = true;
    let waits = [{ ...lint, run: OTHER }];
    const t = await show(() => {
      if (fail) throw new HubError('unavailable', 503);
      return list(waits);
    }, `?tab=ci&run=${OTHER}`);
    expect(await screen.findByTestId('ci.waits.failed')).toBeInTheDocument();
    // the run may be one whose checks all wait, so it is not called unknown
    await waitFor(() => expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'ready'));
    expect(screen.queryByTestId('ci.empty')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(entries()).toEqual([[OTHER, 'room', 'lint (2 CPU)']]));
    // the same holds for a list that was read as empty before
    waits = [];
    frame(t);
    expect(await screen.findByTestId('ci.empty')).toBeInTheDocument();
    fail = true;
    frame(t);
    expect(await screen.findByTestId('ci.waits.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('ci.empty')).toBeNull();
  });
});

describe('the list page of the checks that wait', () => {
  it('has a row for every check, page by page, those of the run of its address alone', async () => {
    const cursors: (string | null)[] = [];
    // an address may still name the order by name this page does not have
    const t = await show((asked) => {
      if (asked.get('waiting_run') !== OTHER) return list([]);
      cursors.push(asked.get('waiting_before'));
      return asked.get('waiting_before') === NEXT ? list([lint, unit]) : list(TEN, NEXT);
    }, `/ci/waiting?run=${OTHER}&sort=name`);
    await waitFor(() => expect(entries()).toHaveLength(10));
    // the order is the hub's alone: nothing reads the whole list to sort it here (E-101)
    expect(screen.queryByTestId('ci.waiting.all.sort')).toBeNull();
    expect(screen.queryByTestId('ci.waiting.all.reading')).toBeNull();
    expect(cursors).not.toContain(NEXT);
    expect(screen.getByTestId('ci.waiting.all.title')).toHaveTextContent('that wait for a device');
    const back = `/o/${t.org}/t/${TASK}?tab=ci&run=${OTHER}`;
    expect(screen.getByTestId('ci.waiting.all.back')).toHaveAttribute('href', back);
    readOn('ci.waiting.all.rows');
    await waitFor(() => expect(entries()).toHaveLength(12));
    // one row per check, also of two with the same run and reason
    expect(entries().slice(10)).toEqual([
      [lint!.run, 'room', 'lint (2 CPU)'],
      [lint!.run, 'none', 'unit (4 CPU)'],
    ]);
    // the hub stores no number of them, so the page states none
    expect(screen.queryByTestId('ci.waiting.all.count')).toBeNull();
  });

  it('says that none waits, or that the read failed, and keeps the rows over a later failure', async () => {
    let waits: () => Json = () => {
      throw new HubError('unavailable', 503);
    };
    const t = await show(() => waits(), '/ci/waiting');
    expect(await screen.findByTestId('ci.failed')).toBeInTheDocument();
    expect(screen.getByTestId('ci.waiting.all.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=ci`);
    waits = () => list([lint]);
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(entries()).toHaveLength(1));
    waits = () => {
      throw new HubError('unavailable', 503);
    };
    frame(t);
    expect(await screen.findByTestId('ci.waits.failed')).toBeInTheDocument();
    expect(entries()).toHaveLength(1);
    waits = () => list([]);
    frame(t);
    expect(await screen.findByTestId('ci.empty')).toHaveTextContent('No check waits for a device.');
    expect(screen.queryByTestId('ci.waits.failed')).toBeNull();
  });
});
