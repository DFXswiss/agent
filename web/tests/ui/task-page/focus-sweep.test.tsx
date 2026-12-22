// U-WEB-focus-sweep (ADR-906 sections 9, 10 and 13; WM-17; 06-web.md: a control that reads again keeps the focus
// while it reads or hands it on before it goes): every control of the package that goes on its own use or on a change
// of state - open, cancel, save, dismiss, read again, the row menu's "Correct" and "Void", the dialog's buttons, the
// watchers' picker and its choice, the mention picker and its notice, the sub-pages' "Read again" and "Try again" - is
// used with the focus on it, as by keyboard, every request it starts held. The focus is on an element of the page,
// never on the body, at three moments: right after the use while the requests are held, and once they are answered -
// each case runs twice, its requests failing (503) and answered.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putReaders } from '../../../src/core/store/slices/readers';
import { selectDirectory } from '../../../src/core/tasks/directory';
import { mentionText } from '../../../src/core/work/watchers';
import type { WorkLog } from '../../../src/core/work/worklogs';
import type { WorkRow } from '../../../src/core/work/naming';
import { I18nProvider } from '../../../src/ui/i18n';
import { TimeSection } from '../../../src/ui/screens/task/work/TimeField';
import { WatchersSection } from '../../../src/ui/screens/task/work/WatchersField';
import { ChildrenScreen } from '../../../src/ui/screens/task/work/ChildrenScreen';
import { WatchersScreen } from '../../../src/ui/screens/task/work/WatchersScreen';
import { WorkLogsScreen } from '../../../src/ui/screens/task/work/WorkLogsScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { ChatComposer } from '../../../src/ui/task-tabs/chat/ChatComposer';
import { setSwitch, TOPIC } from '../../core/work/fixtures';
import { taskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { mountWork, type WorkWorld } from '../work/world';
import { logMenu, named, stored, TASK } from './kit';

/** People a case adds to those who read the workgroup. */
const more = vi.hoisted(() => ({ people: [] as string[] }));

vi.mock('../../../src/core/work/watchers', async (original) => {
  const real = await original<typeof import('../../../src/core/work/watchers')>();
  return {
    ...real,
    nameable: (...args: Parameters<typeof real.nameable>) => [...real.nameable(...args), ...more.people],
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  more.people = [];
});

type Request = WorkWorld['client']['request'];

/** The requests of the client double: passed on, or held until `use` lets them go, answered or failing. */
const gate = {
  holding: false,
  held: [] as { readonly go: () => void; readonly fail: () => void }[],
  /** How the held requests of the current run end. */
  outcome: 'answered' as 'answered' | 'failed',
};

function gated(t: WorkWorld): void {
  const real: Request = t.client.request.bind(t.client);
  (t.client as { request: Request }).request = (method, target, options) => {
    if (!gate.holding) return real(method, target, options);
    return new Promise((resolve, reject) => {
      gate.held.push({
        go: () => void real(method, target, options).then(resolve, reject),
        fail: () => reject(new HubError('unavailable', 503)),
      });
    });
  };
}

/** Lets the work of the page run: answers, effects and timers of zero. */
async function settle(): Promise<void> {
  await act(async () => {
    for (let round = 0; round < 10; round += 1) await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** The run ends here when its requests failed: what follows waits for the answered page. */
class Failed extends Error {}

const notOnBody = (moment: string) =>
  expect(document.activeElement === document.body || document.activeElement === null, moment).toBe(false);

/**
 * Uses the control of a case (by default a click with the focus on it) with every request it starts held: the focus is
 * checked at once, then the held requests end as the run says - and so do those they start - and it is checked again.
 */
async function operate(control: HTMLElement, action: () => void = () => fireEvent.click(control)): Promise<void> {
  act(() => control.focus());
  gate.holding = true;
  action();
  notOnBody('right after the use, its requests held');
  gate.holding = gate.outcome === 'failed';
  for (let round = 0; round < 5 && gate.held.length > 0; round += 1) {
    const held = gate.held.splice(0);
    for (const request of held) (gate.outcome === 'failed' ? request.fail : request.go)();
    await settle();
  }
  gate.holding = false;
  await settle();
  await waitFor(() => notOnBody(`once the requests were ${gate.outcome}`));
  if (gate.outcome === 'failed') throw new Failed();
}

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const time = { original: 28800, remaining: 21600, spent: 3600 };

/** A member (Bob) beside the organization's admin (Ada), work management on, the task in the store. */
async function world(fields: Record<string, unknown> = { time }) {
  const base = await taskWorld({ member: true });
  setSwitch(base.store, true);
  const t: WorkWorld = { ...base, app: appStandIn({ store: base.store, tasks: base.context }) };
  named(t);
  gated(t);
  const row = stored(t, { topic_id: TOPIC, ...fields }) as WorkRow;
  const admin = [...t.store.getState().orgs.byId[t.org]!.log!.state.principals.keys()].find((key) => key !== t.me.id)!;
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
  t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
  return { t, row, admin };
}

const log = (t: WorkWorld, n: number, over: Partial<WorkLog> = {}): WorkLog => ({
  worklog_id: id(n),
  user_id: t.me.id,
  started_at: '2026-12-14T08:00:00.000Z',
  seconds: 3600,
  created_at: '2026-12-14T10:00:00.000Z',
  created_by: t.me.id,
  voided_at: null,
  voided_by: null,
  replaces_id: null,
  ...over,
});

const directory = (t: WorkWorld) => selectDirectory(t.org)(t.store.getState());
const showTime = (t: WorkWorld, row: WorkRow) =>
  mountWork(t, <TimeSection row={row} writer directory={directory(t)} />);
const showWatchers = (t: WorkWorld, row: WorkRow, writer = true) =>
  mountWork(t, <WatchersSection row={row} writer={writer} directory={directory(t)} />);

/** Uses `control` with the focus on it, as a person does by keyboard. */
function press(control: HTMLElement): void {
  act(() => control.focus());
  fireEvent.click(control);
}

const byId = (testId: string) => screen.findByTestId(testId);
const gone = (testId: string) => waitFor(() => expect(screen.queryByTestId(testId)).toBeNull());

/** One log of the time section and its row. */
async function oneLog() {
  const { t, row } = await world();
  t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
  showTime(t, row);
  const item = await byId('task.time.log.item');
  return { t, item };
}

async function openEstimates(refuse = false, measure = false) {
  const { t, row } = await world();
  t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
    if (refuse) throw new HubError('forbidden', 403);
    return { task: row };
  });
  showTime(t, row);
  const opener = await byId('task.time.estimate.open');
  if (measure) await operate(opener);
  else press(opener);
  await byId('task.time.estimate.form');
}

async function openLog(answers: { log?: 'refuse' | 'ok'; note?: 'fail' | 'fail-once' } = {}, measure = false) {
  const { t, row } = await world();
  t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
    if (answers.log === 'refuse') throw new HubError('forbidden', 403);
    return { worklog: { ...log(t, 3), worklog_id: (body as { worklog_id: string }).worklog_id }, time };
  });
  let notes = 0;
  t.client.on('POST /v1/events', () => {
    notes += 1;
    if (answers.note === 'fail' || (answers.note === 'fail-once' && notes === 1)) {
      throw new HubError('unavailable', 503);
    }
    return { results: [{ id: `n${notes}`, scope_id: t.wg, scope_seq: 900 + notes }] };
  });
  showTime(t, row);
  const opener = await byId('task.time.log.open');
  if (measure) await operate(opener);
  else press(opener);
  await byId('task.time.log.form');
  fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
}

async function keptNote(note: 'fail' | 'fail-once') {
  await openLog({ log: 'ok', note });
  fireEvent.change(screen.getByTestId('task.time.log.form.note'), { target: { value: 'kept apart' } });
  fireEvent.click(screen.getByTestId('task.time.log.form.save'));
  await byId('task.time.log.form.note-kept');
}

async function openPicker(answer: 'ok' | 'refuse' = 'ok', measure = false) {
  const { t, row, admin } = await world({});
  putReaders(t.store, [{ task_id: TASK, watching: false }]);
  t.client.on(`POST /v1/tasks/${TASK}/watchers`, (body) => {
    if (answer === 'refuse') throw new HubError('forbidden', 403);
    return { task_id: TASK, user_id: (body as { user_id: string }).user_id, watching: true };
  });
  showWatchers(t, row);
  const opener = await byId('task.watchers.add.open');
  if (measure) await operate(opener);
  else press(opener);
  await byId('task.watchers.add.panel');
  return { t, admin };
}

async function composer(mentions: 'ok' | 'fail-once' = 'ok') {
  const { t, row, admin } = await world({});
  let seq = 10;
  t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ scope_seq: (seq += 1), session_id: 's1' }));
  let calls = 0;
  t.client.on(`POST /v1/tasks/${TASK}/mentions`, () => {
    calls += 1;
    if (mentions === 'fail-once' && calls === 1) throw new HubError('unavailable', 503);
    return { mentioned: [admin], skipped: [] };
  });
  mountWork(t, <ChatComposer task={row} main={null} />);
  return { t, admin };
}

async function openMentions(measure = false) {
  await composer();
  const opener = screen.getByTestId('chat.mention.open');
  if (measure) await operate(opener);
  else press(opener);
  await byId('chat.mention.search');
}

async function subPage(page: 'watchers' | 'worklogs' | 'children', fail: 'task' | 'list') {
  const t = (await world({})).t;
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
  let failing = true;
  const list = page === 'watchers' ? 'watchers' : 'worklogs';
  if (fail === 'task') {
    // the page opened directly: its task is not in the store yet
    t.store.update('tasks', (tasks) => {
      const { [TASK]: _gone, ...rest } = tasks.tasks;
      return { ...tasks, tasks: rest };
    });
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      if (failing) throw new HubError('unavailable', 503);
      return { task: stored(t, { time }) };
    });
  } else {
    const answer = t.client.routes.get(`GET /v1/tasks/${TASK}/${list}`)!;
    t.client.on(`GET /v1/tasks/${TASK}/${list}`, (body, target) => {
      if (failing) throw new HubError('unavailable', 503);
      return answer(body, target);
    });
  }
  const router = createMemoryRouter(
    [
      { path: '/o/:org/t/:task/watchers', element: <WatchersScreen /> },
      { path: '/o/:org/t/:task/worklogs', element: <WorkLogsScreen /> },
      { path: '/o/:org/t/:task/children', element: <ChildrenScreen /> },
    ],
    { initialEntries: [`/o/${t.org}/t/${TASK}/${page}`] },
  );
  render(
    <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  const retry =
    fail === 'task'
      ? within(await byId(`task.${page}.page.error`)).getByRole('button')
      : await byId(`task.${page}.page.failed.retry`);
  failing = false;
  await operate(retry);
  await byId(`task.${page}.page.empty`);
}

/** Each case uses its control and waits until the page has settled. */
const cases: readonly (readonly [string, () => Promise<void>])[] = [
  ['the estimates: open', async () => openEstimates(false, true)],
  [
    'the estimates: cancel',
    async () => {
      await openEstimates();
      await operate(screen.getByTestId('task.time.estimate.cancel'));
      await byId('task.time.estimate.open');
    },
  ],
  [
    'the estimates: save without a change',
    async () => {
      await openEstimates();
      await operate(screen.getByTestId('task.time.estimate.save'));
      await byId('task.time.estimate.open');
    },
  ],
  [
    'the estimates: save',
    async () => {
      await openEstimates();
      fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '2h' } });
      await operate(screen.getByTestId('task.time.estimate.save'));
      await byId('task.time.estimate.open');
    },
  ],
  [
    'the estimates: dismiss a refusal',
    async () => {
      await openEstimates(true);
      fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '2h' } });
      fireEvent.click(screen.getByTestId('task.time.estimate.save'));
      await operate(within(await byId('task.time.estimate.refused')).getByTestId('task.time.estimate.refused.dismiss'));
      await gone('task.time.estimate.refused');
    },
  ],
  ['a log: open', async () => openLog({}, true)],
  [
    'a log: cancel',
    async () => {
      await openLog();
      await operate(screen.getByTestId('task.time.log.form.cancel'));
      await byId('task.time.log.open');
    },
  ],
  [
    'a log: save',
    async () => {
      await openLog({ log: 'ok' });
      await operate(screen.getByTestId('task.time.log.form.save'));
      await byId('task.time.log.open');
    },
  ],
  [
    'a log: dismiss a refusal',
    async () => {
      await openLog({ log: 'refuse' });
      fireEvent.click(screen.getByTestId('task.time.log.form.save'));
      await operate(within(await byId('task.time.log.form.refused')).getByTestId('task.time.log.form.refused.dismiss'));
      await gone('task.time.log.form.refused');
    },
  ],
  [
    'a log: close with a note that could not be stored',
    async () => {
      await keptNote('fail');
      await operate(screen.getByTestId('task.time.log.form.note-kept.close'));
      await byId('task.time.log.open');
    },
  ],
  [
    'a log: save a kept note again',
    async () => {
      await keptNote('fail-once');
      await operate(screen.getByTestId('task.time.log.form.note-kept.retry'));
      await byId('task.time.log.open');
    },
  ],
  [
    'the row menu: Correct',
    async () => {
      const { item } = await oneLog();
      press(logMenu(item));
      await operate(within(item).getByTestId('task.time.log.correct'));
      await byId('task.time.correct.form');
    },
  ],
  [
    'a correction: cancel',
    async () => {
      const { item } = await oneLog();
      press(logMenu(item));
      press(within(item).getByTestId('task.time.log.correct'));
      await operate(await byId('task.time.correct.form.cancel'));
      await gone('task.time.correct.form');
    },
  ],
  [
    'a correction: save',
    async () => {
      const { t, item } = await oneLog();
      t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => ({
        worklog: { ...log(t, 2, { replaces_id: id(1) }), worklog_id: (body as { worklog_id: string }).worklog_id },
        time,
      }));
      press(logMenu(item));
      press(within(item).getByTestId('task.time.log.correct'));
      await operate(await byId('task.time.correct.form.save'));
      await gone('task.time.correct.form');
    },
  ],
  [
    'the row menu: Void',
    async () => {
      const { item } = await oneLog();
      press(logMenu(item));
      await operate(within(item).getByTestId('task.time.log.void'));
      await byId('task.time.void');
    },
  ],
  [
    'the void: cancel',
    async () => {
      const { item } = await oneLog();
      press(logMenu(item));
      press(within(item).getByTestId('task.time.log.void'));
      await operate(await byId('task.time.void.cancel'));
      await gone('task.time.void');
    },
  ],
  [
    'the void: confirm',
    async () => {
      const { t, item } = await oneLog();
      t.client.on(`POST /v1/tasks/${TASK}/worklogs/${id(1)}/void`, () => ({
        worklog: log(t, 1, { voided_at: '2026-12-14T11:00:00.000Z', voided_by: t.me.id }),
        time,
      }));
      press(logMenu(item));
      press(within(item).getByTestId('task.time.log.void'));
      await operate(await byId('task.time.void.confirm'));
      await waitFor(() => expect(screen.getByTestId('task.time.log.item')).toHaveAttribute('data-state', 'voided'));
      await gone('task.time.void');
    },
  ],
  [
    'the logs: read again',
    async () => {
      const { t, row } = await world();
      let fail = true;
      t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => {
        if (fail) throw new HubError('unavailable', 503);
        return { worklogs: [], next_before: null, time };
      });
      showTime(t, row);
      const retry = await byId('task.time.logs.retry');
      fail = false;
      await operate(retry);
      await byId('task.time.logs.empty');
    },
  ],
  [
    'a note: read again',
    async () => {
      const { t, row } = await world();
      let fail = true;
      t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
        if (fail) throw new HubError('unavailable', 503);
        return { events: [], next_before: null, head: 0 };
      });
      t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t, 1)], next_before: null, time }));
      showTime(t, row);
      const retry = await byId('task.time.log.note.retry');
      fail = false;
      await operate(retry);
      await gone('task.time.log.note');
    },
  ],
  [
    'watching: dismiss a refusal',
    async () => {
      const { t, row } = await world({});
      putReaders(t.store, [{ task_id: TASK, watching: false }]);
      t.client.on(`PUT /v1/tasks/${TASK}/watch`, () => {
        throw new HubError('forbidden', 403);
      });
      showWatchers(t, row);
      press(await byId('task.watchers.toggle'));
      await operate(within(await byId('task.watchers.refused')).getByTestId('task.watchers.refused.dismiss'));
      await gone('task.watchers.refused');
    },
  ],
  [
    'watching: watch',
    async () => {
      const { t, row } = await world({});
      putReaders(t.store, [{ task_id: TASK, watching: false }]);
      t.client.on(`PUT /v1/tasks/${TASK}/watch`, () => ({ task_id: TASK, watching: true }));
      t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: stored(t, { topic_id: TOPIC }) }));
      showWatchers(t, row);
      await operate(await byId('task.watchers.toggle'));
      await waitFor(() => expect(screen.getByTestId('task.watchers.toggle')).toHaveAttribute('data-watching', 'true'));
    },
  ],
  [
    'the watchers: read again',
    async () => {
      const { t, row } = await world({});
      t.client.on(`GET /v1/tasks/${TASK}`, () => {
        throw new HubError('unavailable', 503);
      });
      let fail = true;
      t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => {
        if (fail) throw new HubError('unavailable', 503);
        return { watchers: [], next_before: null, total: 0 };
      });
      showWatchers(t, row, false);
      const retry = await byId('task.watchers.retry');
      fail = false;
      await operate(retry);
      await byId('task.watchers.count');
    },
  ],
  ['adding a watcher: open', async () => void (await openPicker('ok', true))],
  [
    'adding a watcher: cancel',
    async () => {
      await openPicker();
      await operate(screen.getByTestId('task.watchers.add.cancel'));
      await byId('task.watchers.add.open');
    },
  ],
  [
    'adding a watcher: add',
    async () => {
      await openPicker();
      fireEvent.click(screen.getByTestId('task.watchers.add.person.choice'));
      await operate(screen.getByTestId('task.watchers.add.submit'));
      await byId('task.watchers.add.open');
    },
  ],
  [
    'adding a watcher: dismiss a refusal',
    async () => {
      await openPicker('refuse');
      fireEvent.click(screen.getByTestId('task.watchers.add.person.choice'));
      fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
      await operate(within(await byId('task.watchers.add.refused')).getByTestId('task.watchers.add.refused.dismiss'));
      await gone('task.watchers.add.refused');
    },
  ],
  [
    'adding a watcher: the chosen person stops reading the workgroup',
    async () => {
      more.people = [id(901)];
      const { t } = await openPicker();
      const choice = screen
        .getAllByTestId('task.watchers.add.person.choice')
        .find((item) => (item.closest('label')?.textContent ?? '').includes(id(901)))!;
      press(choice);
      more.people = [];
      await operate(choice, () => act(() => putReaders(t.store, [{ task_id: TASK, watching: true }])));
      await byId('task.watchers.add.gone');
    },
  ],
  ['the mention picker: open', async () => openMentions(true)],
  [
    'the mention picker: choose a person',
    async () => {
      await openMentions();
      await operate(screen.getByTestId('chat.mention.person'));
      await gone('chat.mention.panel');
    },
  ],
  [
    'the mention picker: Escape',
    async () => {
      await openMentions();
      const search = screen.getByTestId('chat.mention.search');
      await operate(search, () => fireEvent.keyDown(search, { key: 'Escape' }));
      await gone('chat.mention.panel');
    },
  ],
  [
    'the mentions of a prompt: try again',
    async () => {
      const { admin } = await composer('fail-once');
      fireEvent.change(screen.getByTestId('chat.composer.prompt'), {
        target: { value: `Ask ${mentionText('Ada', admin)}` },
      });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      await operate(await byId('chat.mention.retry'));
      await byId('chat.mention.answered');
    },
  ],
  ['the watchers page: read again', async () => subPage('watchers', 'list')],
  ['the work logs page: read again', async () => subPage('worklogs', 'list')],
  ['the watchers page: try again to read its task', async () => subPage('watchers', 'task')],
  ['the work logs page: try again to read its task', async () => subPage('worklogs', 'task')],
  ['the children page: try again to read its task', async () => subPage('children', 'task')],
];

const runs = cases.flatMap(([name, run]) =>
  (['failed', 'answered'] as const).map((outcome) => [name, outcome, run] as const),
);

describe('the focus after a control of the package goes', () => {
  afterEach(() => {
    gate.holding = false;
    gate.held = [];
  });

  it.each(runs)('%s, its requests %s: the focus stays on the page, never on the body', async (_name, outcome, run) => {
    gate.outcome = outcome;
    try {
      await run();
    } catch (thrown) {
      // a failed run ends in `use`, after its checks
      if (!(thrown instanceof Failed)) throw thrown;
      return;
    }
    await waitFor(() => notOnBody('once the page has settled'));
  });
});
