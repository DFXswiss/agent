// U-WEB-task-refusals (ADR-906 sections 9 and 10; WM-17): every refusal the hub answers a write of the watchers and of
// the time - Watch, Add a watcher, the estimates, Log time, a correction, Void - is said in a sentence of its own job,
// never in another part's words: the hub's bound of open watches (`agent_hub/watchers/store.py`, 413) and of live logs
// (`agent_hub/worklogs/store.py`, 413) in their own sentences, never the children's; a log the task no longer holds as
// the log's, never as the task's. The codes are those of the hub's routes of watchers, work logs and task fields and of
// its pipeline (400 request_invalid, 403 forbidden, 404 not_found, 409 conflict and id_conflict, 413 quota_exceeded,
// 429 rate_limited); a code a route never answers is left out of its row (the void: no 413, the estimates: no 413).
import { cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putReaders } from '../../../src/core/store/slices/readers';
import { selectDirectory } from '../../../src/core/tasks/directory';
import type { WorkLog } from '../../../src/core/work/worklogs';
import type { WorkRow } from '../../../src/core/work/naming';
import { TimeSection } from '../../../src/ui/screens/task/work/TimeField';
import { WatchersSection } from '../../../src/ui/screens/task/work/WatchersField';
import { setSwitch, TOPIC } from '../../core/work/fixtures';
import { taskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { mountWork, type WorkWorld } from '../work/world';
import { chooseLogAction, named, stored, TASK } from './kit';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const time = { original: 28800, remaining: 21600, spent: 3600 };
const T = '#9 Fix the login';

async function world() {
  const base = await taskWorld({ member: true });
  setSwitch(base.store, true);
  const t: WorkWorld = { ...base, app: appStandIn({ store: base.store, tasks: base.context }) };
  named(t);
  const row = stored(t, { topic_id: TOPIC, time }) as WorkRow;
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [log(t)], next_before: null, time }));
  putReaders(t.store, [{ task_id: TASK, watching: false }]);
  return { t, row, directory: selectDirectory(t.org)(t.store.getState()) };
}

const log = (t: WorkWorld): WorkLog => ({
  worklog_id: id(1),
  user_id: t.me.id,
  started_at: '2026-12-14T08:00:00.000Z',
  seconds: 3600,
  created_at: '2026-12-14T10:00:00.000Z',
  created_by: t.me.id,
  voided_at: null,
  voided_by: null,
  replaces_id: null,
});

/** The refusals the hub answers, by their code. */
const ERRORS: Record<string, () => HubError> = {
  request_invalid: () => new HubError('request_invalid', 400, { pointers: ['/seconds'] }),
  forbidden: () => new HubError('forbidden', 403),
  not_found: () => new HubError('not_found', 404),
  conflict: () => new HubError('conflict', 409, { reason: 'voided' }),
  id_conflict: () => new HubError('id_conflict', 409),
  quota_exceeded: () => new HubError('quota_exceeded', 413, { quota: { scope: 'task', limit: 200, used: 200 } }),
  rate_limited: () => new HubError('rate_limited', 429),
};

/** Each place: the route it writes, how a person writes there, and where the refusal stands. */
const PLACES = {
  watch: {
    route: `PUT /v1/tasks/${TASK}/watch`,
    run: async () => fireEvent.click(await screen.findByTestId('task.watchers.toggle')),
    box: 'task.watchers.refused',
    section: 'watchers',
  },
  add: {
    route: `POST /v1/tasks/${TASK}/watchers`,
    run: async () => {
      fireEvent.click(await screen.findByTestId('task.watchers.add.open'));
      fireEvent.click(await screen.findByTestId('task.watchers.add.person.choice'));
      fireEvent.click(screen.getByTestId('task.watchers.add.submit'));
    },
    box: 'task.watchers.add.refused',
    section: 'watchers',
  },
  estimates: {
    route: `PUT /v1/tasks/${TASK}/fields`,
    run: async () => {
      fireEvent.click(await screen.findByTestId('task.time.estimate.open'));
      fireEvent.change(screen.getByTestId('task.time.estimate.original'), { target: { value: '2h' } });
      fireEvent.click(screen.getByTestId('task.time.estimate.save'));
    },
    box: 'task.time.estimate.refused',
    section: 'time',
  },
  log: {
    route: `POST /v1/tasks/${TASK}/worklogs`,
    run: async () => {
      fireEvent.click(await screen.findByTestId('task.time.log.open'));
      fireEvent.change(screen.getByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
      fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    },
    box: 'task.time.log.form.refused',
    section: 'time',
  },
  correction: {
    route: `POST /v1/tasks/${TASK}/worklogs`,
    run: async () => {
      chooseLogAction(await screen.findByTestId('task.time.log.item'), 'correct');
      fireEvent.click(screen.getByTestId('task.time.correct.form.save'));
    },
    box: 'task.time.correct.form.refused',
    section: 'time',
  },
  void: {
    route: `POST /v1/tasks/${TASK}/worklogs/${id(1)}/void`,
    run: async () => {
      chooseLogAction(await screen.findByTestId('task.time.log.item'), 'void');
      fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    },
    box: 'task.time.void.error',
    section: 'time',
  },
} as const;

const INVALID = `${T} was not changed: the hub did not take the value.`;
const FORBIDDEN = `${T} was not changed: you may not change it.`;
const NOT_FOUND = `${T} was not changed: it no longer exists or you can no longer read it.`;
const CHANGED = `${T} was not changed: it changed meanwhile. Look at it again and try once more.`;
const FAILED = `${T} was not changed: the change could not be saved. Try again.`;
const VOIDED = `${T}: this log was voided or corrected meanwhile and stays as it is.`;
const WATCHERS_FULL = `${T} already has the most watchers it can take.`;
const LOGS_FULL = `${T} already holds the most time logs it can take.`;

/** place -> code -> the sentence (absent: the route never answers that code). */
const TABLE: Record<keyof typeof PLACES, Partial<Record<keyof typeof ERRORS, string>>> = {
  watch: {
    request_invalid: INVALID,
    forbidden: FORBIDDEN,
    not_found: NOT_FOUND,
    conflict: CHANGED,
    id_conflict: FAILED,
    quota_exceeded: WATCHERS_FULL,
    rate_limited: FAILED,
  },
  add: {
    request_invalid: INVALID,
    forbidden: FORBIDDEN,
    not_found: NOT_FOUND,
    conflict: CHANGED,
    id_conflict: FAILED,
    quota_exceeded: WATCHERS_FULL,
    rate_limited: FAILED,
  },
  estimates: {
    request_invalid: INVALID,
    forbidden: FORBIDDEN,
    not_found: NOT_FOUND,
    conflict: CHANGED,
    id_conflict: FAILED,
    rate_limited: FAILED,
  },
  log: {
    request_invalid: INVALID,
    forbidden: FORBIDDEN,
    not_found: NOT_FOUND,
    conflict: VOIDED,
    id_conflict: FAILED,
    quota_exceeded: LOGS_FULL,
    rate_limited: FAILED,
  },
  correction: {
    request_invalid: INVALID,
    forbidden: FORBIDDEN,
    not_found: NOT_FOUND,
    conflict: VOIDED,
    id_conflict: FAILED,
    quota_exceeded: LOGS_FULL,
    rate_limited: FAILED,
  },
  void: {
    request_invalid: INVALID,
    forbidden: FORBIDDEN,
    not_found: `${T}: this log no longer exists.`,
    conflict: VOIDED,
    id_conflict: FAILED,
    rate_limited: FAILED,
  },
};

const CASES = Object.entries(TABLE).flatMap(([place, codes]) =>
  Object.entries(codes).map(([code, sentence]) => [place as keyof typeof PLACES, code, sentence!] as const),
);

describe('a refusal of the hub in the watchers and the time', () => {
  it.each(CASES)('%s, %s: says its own sentence', async (place, code, sentence) => {
    const { t, row, directory } = await world();
    const where = PLACES[place];
    t.client.on(where.route, () => {
      throw ERRORS[code]!();
    });
    mountWork(
      t,
      where.section === 'watchers' ? (
        <WatchersSection row={row} writer directory={directory} />
      ) : (
        <TimeSection row={row} writer directory={directory} />
      ),
    );
    await where.run();
    const box = await screen.findByTestId(where.box);
    expect(box).toHaveTextContent(sentence);
    // never the children's words
    expect(box).not.toHaveTextContent(/children|parent/);
  });

  it('names the person of a refused addition before the sentence', async () => {
    const { t, row, directory } = await world();
    t.client.on(PLACES.add.route, () => {
      throw ERRORS.quota_exceeded!();
    });
    mountWork(t, <WatchersSection row={row} writer directory={directory} />);
    await PLACES.add.run();
    const box = await screen.findByTestId('task.watchers.add.refused');
    expect(within(box).getByText(new RegExp(`was not added\\. ${WATCHERS_FULL}`))).toBeInTheDocument();
  });

  it('says the two bounds in German without the children’s words', async () => {
    const { t, row, directory } = await world();
    t.client.on(PLACES.watch.route, () => {
      throw ERRORS.quota_exceeded!();
    });
    t.client.on(PLACES.log.route, () => {
      throw ERRORS.quota_exceeded!();
    });
    mountWork(
      t,
      <>
        <WatchersSection row={row} writer directory={directory} />
        <TimeSection row={row} writer directory={directory} />
      </>,
      { locale: 'de' },
    );
    await PLACES.watch.run();
    expect(await screen.findByTestId('task.watchers.refused')).toHaveTextContent(
      `${T} hat bereits so viele Beobachter, wie der Task aufnehmen kann.`,
    );
    await PLACES.log.run();
    expect(await screen.findByTestId('task.time.log.form.refused')).toHaveTextContent(
      `${T} hat bereits so viele Zeiteinträge, wie der Task aufnehmen kann.`,
    );
  });
});
