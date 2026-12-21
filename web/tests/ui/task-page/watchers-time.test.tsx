// U-WEB-task-watchers-time (ADR-906 sections 9 and 10; WM-17): the watchers and the time of the detail column and the
// notification preferences - the hub's state shown, never the click; a failed read said as a failure, never as nothing
// there; the focus kept on the control an action came from and given back to the opener of a closed form, never to the
// body; a repeated identical action said again; a log sent again after a failure with the same ID; voided and replaced
// logs kept and marked.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putReaders } from '../../../src/core/store/slices/readers';
import { setProfile } from '../../../src/core/store/slices/me';
import type { WorkRow } from '../../../src/core/work/naming';
import { TimeSection } from '../../../src/ui/screens/task/work/TimeField';
import { WatchersSection } from '../../../src/ui/screens/task/work/WatchersField';
import { WorkNotificationsSection } from '../../../src/ui/settings/sections/work-notifications';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld } from '../work/world';
import { chooseLogAction, heard, held, named, stored, TASK } from './kit';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const ME_LOG = '0190f000-0000-7000-8000-00000000b001';
const OLD = '0190f000-0000-7000-8000-00000000b002';
const GONE = '0190f000-0000-7000-8000-00000000b003';

async function world(fields: Record<string, unknown> = {}) {
  const t = await workWorld();
  named(t);
  const row = stored(t, { topic_id: TOPIC, ...fields }) as WorkRow;
  // the notes of the logs: none in this world
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return { t, row };
}

const log = (id: string, user: string, over: Record<string, unknown> = {}) => ({
  worklog_id: id,
  user_id: user,
  started_at: '2026-12-14T08:00:00.000Z',
  seconds: 3600,
  created_at: '2026-12-14T10:00:00.000Z',
  created_by: user,
  voided_at: null,
  voided_by: null,
  replaces_id: null,
  ...over,
});

describe('the watchers of the task', () => {
  it('shows the hub state, pending until it answers, and says every change, also a repeated one', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: true }]);
    let watching = true;
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({
      watchers: watching ? [{ user_id: t.me.id, since: '2026-12-11T10:00:00.000Z', source: 'creator' }] : [],
      next_before: null,
      total: watching ? 1 : 0,
    }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, reader: { task_id: TASK, watching } }));
    const answer = held<unknown>();
    t.client.on(`DELETE /v1/tasks/${TASK}/watch`, async () => {
      await answer.promise;
      watching = false;
      return { task_id: TASK, watching: false };
    });
    t.client.on(`PUT /v1/tasks/${TASK}/watch`, () => {
      watching = true;
      return { task_id: TASK, watching: true };
    });
    mountWork(t, <WatchersSection row={row} writer directory={EMPTY_DIRECTORY} />);
    const toggle = await screen.findByTestId('task.watchers.toggle');
    await waitFor(() => expect(screen.getByTestId('task.watchers.count')).toHaveTextContent('Watchers: 1'));
    // the label names what the button does; a label that changes carries no pressed state beside it
    expect(toggle).toHaveAccessibleName('Stop watching');
    expect(toggle).not.toHaveAttribute('aria-pressed');
    const said = heard(screen.getByTestId('task.watchers.live'));
    toggle.focus();
    fireEvent.click(toggle);
    // pending: the hub's state stays, the mark says it waits
    expect(screen.getByTestId('task.watchers.pending')).toBeInTheDocument();
    expect(toggle).toHaveAccessibleName('Stop watching');
    await act(async () => answer.resolve(null));
    await waitFor(() => expect(screen.getByTestId('task.watchers.toggle')).toHaveAccessibleName('Watch'));
    await waitFor(() => expect(screen.getByTestId('task.watchers.count')).toHaveTextContent('Nobody watches'));
    // the reader is stale and read again (through the client's throttle): meanwhile the button keeps its place, the
    // hub's answer and the focus, marked pending; the reader's answer ends the mark
    expect(t.store.getState().readers.stale[TASK]).toBe(true);
    expect(screen.getByTestId('task.watchers.toggle')).toHaveFocus();
    expect(screen.getByTestId('task.watchers.pending')).toBeInTheDocument();
    const answerReader = () => act(() => putReaders(t.store, [{ task_id: TASK, watching }]));
    answerReader();
    expect(screen.queryByTestId('task.watchers.pending')).toBeNull();
    // watch again and stop again: the same sentence is said a second time
    fireEvent.click(screen.getByTestId('task.watchers.toggle'));
    await waitFor(() => expect(screen.getByTestId('task.watchers.toggle')).toHaveAccessibleName('Stop watching'));
    answerReader();
    fireEvent.click(screen.getByTestId('task.watchers.toggle'));
    await waitFor(() => expect(screen.getByTestId('task.watchers.toggle')).toHaveAccessibleName('Watch'));
    answerReader();
    expect(screen.getByTestId('task.watchers.toggle')).toHaveFocus();
    said.stop();
    const stopped = said.texts.filter((text) => text === 'You no longer watch #9 Fix the login.');
    expect(stopped).toHaveLength(2);
    expect(document.activeElement).not.toBe(document.body);
  });

  it('says a failed read of the watchers as a failure, never as nobody, and reads again on request', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { watchers: [], next_before: null, total: 0 };
    });
    mountWork(t, <WatchersSection row={row} writer directory={EMPTY_DIRECTORY} />);
    await screen.findByTestId('task.watchers.failed');
    expect(screen.queryByTestId('task.watchers.count')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('task.watchers.retry'));
    await waitFor(() => expect(screen.getByTestId('task.watchers.count')).toHaveTextContent('Nobody watches'));
    expect(document.activeElement).not.toBe(document.body);
  });

  it('keeps the state and says a refusal of the hub in words', async () => {
    const { t, row } = await world();
    putReaders(t.store, [{ task_id: TASK, watching: false }]);
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    t.client.on(`PUT /v1/tasks/${TASK}/watch`, () => {
      throw new HubError('forbidden', 403);
    });
    mountWork(t, <WatchersSection row={row} writer directory={EMPTY_DIRECTORY} />);
    const toggle = await screen.findByTestId('task.watchers.toggle');
    fireEvent.click(toggle);
    await screen.findByTestId('task.watchers.refused');
    expect(toggle).toHaveAccessibleName('Watch');
    expect(toggle).toHaveFocus();
    fireEvent.click(screen.getByTestId('task.watchers.refused.dismiss'));
    expect(toggle).toHaveFocus();
  });
});

describe('the time of the task', () => {
  const time = { original: 28800, remaining: 21600, spent: 3600 };

  it('shows the hub figures and every log - live, replaced and voided - marked, none dropped', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({
      worklogs: [
        log(ME_LOG, t.me.id, { replaces_id: OLD }),
        log(OLD, t.me.id, { voided_at: '2026-12-14T10:00:00.000Z', voided_by: t.me.id }),
        log(GONE, t.me.id, { voided_at: '2026-12-14T10:00:00.000Z', voided_by: t.me.id }),
      ],
      next_before: null,
      time,
    }));
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.time.original')).toHaveTextContent('1d');
    expect(screen.getByTestId('task.time.remaining')).toHaveTextContent('6h');
    expect(screen.getByTestId('task.time.spent')).toHaveTextContent('1h');
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(3));
    expect(screen.getAllByTestId('task.time.log.item').map((item) => item.dataset.state)).toEqual([
      'live',
      'replaced',
      'voided',
    ]);
    // only the live log has a menu to correct or void it; the others say their state with the calm state label
    expect(screen.getAllByTestId('task.time.log.menu.more')).toHaveLength(1);
    expect(screen.getAllByTestId('task.time.log.state').map((label) => label.dataset.state)).toEqual([
      'replaced',
      'voided',
    ]);
    // the start of each log with the calm time label: relative, the exact local time on demand (C7)
    const when = screen.getAllByTestId('task.time.log.when')[0]!;
    expect(when).toHaveAttribute('data-variant', 'relative');
    expect(within(when).getByTestId('task.time.log.when.exact')).not.toBeVisible();
    fireEvent.click(within(when).getByTestId('task.time.log.when.toggle'));
    expect(within(when).getByTestId('task.time.log.when.exact')).toBeVisible();
  });

  it('says a failed read of the logs as a failure, never as no time logged', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => {
      throw new HubError('unavailable', 503);
    });
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    await screen.findByTestId('task.time.logs.failed');
    expect(screen.queryByTestId('task.time.logs.empty')).toBeNull();
  });

  it('keeps saying a failed read of the logs, with Read again and the full list, once a log is stored here', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      const sent = body as { worklog_id: string; seconds: number };
      return { worklog: log(sent.worklog_id, t.me.id, { seconds: sent.seconds }), time };
    });
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    await screen.findByTestId('task.time.logs.failed');
    fireEvent.click(screen.getByTestId('task.time.log.open'));
    fireEvent.change(await screen.findByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(1));
    // the log stored here is not the hub's list: the failure, "Read again" and the way to the full list stay
    expect(screen.getByTestId('task.time.logs.failed')).toHaveTextContent('Service unavailable');
    expect(screen.getByTestId('task.time.logs.retry')).toBeInTheDocument();
    expect(screen.getByTestId('task.time.logs.all')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/worklogs`);
  });

  it('shows a log once that was stored here while the first page, which holds it, was read', async () => {
    const { t, row } = await world({ time });
    const page = held<void>();
    let saved: ReturnType<typeof log> | null = null;
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, async () => {
      await page.promise;
      return { worklogs: [saved!, log(OLD, t.me.id)], next_before: null, time };
    });
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      const sent = body as { worklog_id: string; seconds: number };
      saved = log(sent.worklog_id, t.me.id, { seconds: sent.seconds });
      return { worklog: saved, time };
    });
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    await screen.findByTestId('task.time.logs.loading');
    fireEvent.click(screen.getByTestId('task.time.log.open'));
    fireEvent.change(await screen.findByTestId('task.time.log.form.duration'), { target: { value: '1h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(1));
    await act(async () => page.resolve());
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item')).toHaveLength(2));
    expect(screen.getAllByTestId('task.time.log.item').map((item) => item.dataset.worklog)).toEqual([
      saved!.worklog_id,
      OLD,
    ]);
  });

  it('shows nothing while the hub sends no time (the switch off, an older hub)', async () => {
    const { t, row } = await world();
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    expect(screen.queryByTestId('task.time')).toBeNull();
    expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`)).toHaveLength(0);
  });

  it('logs time through a form that gives the focus back to its opener, and sends a log again with the same ID', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    let fail = true;
    t.client.on(`POST /v1/tasks/${TASK}/worklogs`, (body) => {
      if (fail) throw new HubError('unavailable', 503);
      const sent = body as { worklog_id: string; seconds: number };
      return {
        worklog: log(sent.worklog_id, t.me.id, { seconds: sent.seconds }),
        // "auto", as the hub takes it: the remaining estimate lowered by the logged time
        time: { ...time, remaining: time.remaining - sent.seconds, spent: time.spent + sent.seconds },
      };
    });
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    await screen.findByTestId('task.time.logs.empty');
    const opener = screen.getByTestId('task.time.log.open');
    opener.focus();
    fireEvent.click(opener);
    const duration = await screen.findByTestId('task.time.log.form.duration');
    await waitFor(() => expect(duration).toHaveFocus());
    // Escape closes it, the opener takes the focus
    fireEvent.keyDown(duration, { key: 'Escape' });
    await waitFor(() => expect(screen.getByTestId('task.time.log.open')).toHaveFocus());
    fireEvent.click(screen.getByTestId('task.time.log.open'));
    fireEvent.change(await screen.findByTestId('task.time.log.form.duration'), { target: { value: '1h 30m' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await screen.findByTestId('task.time.log.form.refused');
    expect(screen.getByTestId('task.time.log.form.duration')).toHaveFocus();
    fail = false;
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    await waitFor(() => expect(screen.getByTestId('task.time.log.open')).toHaveFocus());
    const sent = t.client.of(`POST /v1/tasks/${TASK}/worklogs`).map((call) => call.body as { worklog_id: string });
    expect(sent).toHaveLength(2);
    expect(sent[1]!.worklog_id).toBe(sent[0]!.worklog_id);
    expect(sent[0]).toMatchObject({ seconds: 5400, adjust: 'auto' });
    expect(screen.getByTestId('task.time.log.live')).toHaveTextContent('1h 30m logged on #9 Fix the login.');
  });

  it('refuses a log out of its bounds in words before anything is sent', async () => {
    const { t, row } = await world({ time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    fireEvent.click(await screen.findByTestId('task.time.log.open'));
    fireEvent.change(await screen.findByTestId('task.time.log.form.duration'), { target: { value: '200h' } });
    fireEvent.click(screen.getByTestId('task.time.log.form.save'));
    expect(screen.getByTestId('task.time.log.form.problem')).toHaveTextContent('between 1m and 168h');
    expect(t.client.of(`POST /v1/tasks/${TASK}/worklogs`)).toHaveLength(0);
  });

  it('voids a log through the hub and keeps it in the list, marked', async () => {
    const { t, row } = await world({ time });
    let voided = false;
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({
      worklogs: [log(ME_LOG, t.me.id, voided ? { voided_at: '2026-12-14T11:00:00.000Z', voided_by: t.me.id } : {})],
      next_before: null,
      time: { ...time, spent: voided ? 0 : 3600 },
    }));
    t.client.on(`POST /v1/tasks/${TASK}/worklogs/${ME_LOG}/void`, () => {
      voided = true;
      return {
        worklog: log(ME_LOG, t.me.id, { voided_at: '2026-12-14T11:00:00.000Z', voided_by: t.me.id }),
        time: { ...time, spent: 0 },
      };
    });
    mountWork(t, <TimeSection row={row} writer directory={EMPTY_DIRECTORY} />);
    chooseLogAction(await screen.findByTestId('task.time.log.item'), 'void');
    fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    await waitFor(() => expect(screen.getByTestId('task.time.log.item')).toHaveAttribute('data-state', 'voided'));
    expect(within(screen.getByTestId('task.time.log.item')).getByTestId('task.time.log.state')).toHaveTextContent(
      'Voided – counts nowhere',
    );
    expect(t.store.getState().tasks.tasks[TASK]).toMatchObject({ time: { spent: 0 } });
    expect(document.activeElement).not.toBe(document.body);
  });
});

describe('the notification preferences', () => {
  it('shows the hub stored value, writes only the changed key, and keeps the focus on the switch', async () => {
    const t = await workWorld();
    setProfile(t.store, {
      ...t.store.getState().me.profile,
      settings: {
        model_access: 'auto',
        model_id: null,
        locale: 'en',
        work_notifications: { assigned: true, mentioned: true, status: true, changed: true, due: true, sprint: true },
      },
    });
    t.client.on('GET /v1/me', () => ({ settings: { model_access: 'auto', model_id: null, locale: 'en' } }));
    let refuse = false;
    const kept: Record<string, boolean> = {
      assigned: true,
      mentioned: true,
      status: true,
      changed: true,
      due: true,
      sprint: true,
    };
    t.client.on('PUT /v1/me/settings', (body) => {
      if (refuse) throw new HubError('forbidden', 403);
      Object.assign(kept, (body as { work_notifications: Record<string, boolean> }).work_notifications);
      return { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { ...kept } };
    });
    mountWork(t, <WorkNotificationsSection />);
    const said = heard(screen.getByTestId('settings.work-notifications.live'));
    const mentioned = screen.getByTestId('settings.work-notifications.mentioned.switch');
    const due = screen.getByTestId('settings.work-notifications.due.switch');
    expect(mentioned).toHaveAttribute('aria-checked', 'true');
    mentioned.focus();
    fireEvent.click(mentioned);
    expect(screen.getByTestId('settings.work-notifications.mentioned.pending')).toHaveTextContent('Saving');
    // while it is saved, a change of another switch waits in line with its mark and is said - never dropped
    act(() => due.focus());
    fireEvent.click(due);
    expect(screen.getByTestId('settings.work-notifications.due.queued')).toHaveTextContent('Waits to be saved');
    expect(due).toHaveAttribute('aria-disabled', 'true');
    expect(due).toHaveAttribute('aria-checked', 'true');
    // a second click on a switch that is saved or waits asks for nothing more
    fireEvent.click(due);
    fireEvent.click(mentioned);
    await waitFor(() => expect(due).toHaveAttribute('aria-checked', 'false'));
    expect(mentioned).toHaveAttribute('aria-checked', 'false');
    expect(screen.queryByTestId('settings.work-notifications.due.queued')).toBeNull();
    expect(t.client.of('PUT /v1/me/settings').map((call) => call.body)).toEqual([
      { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { mentioned: false } },
      { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { due: false } },
    ]);
    // the switch of the last change keeps the focus
    expect(due).toHaveFocus();
    // a refusal keeps the hub's value, says it in words, and the switch keeps the focus
    refuse = true;
    act(() => mentioned.focus());
    fireEvent.click(mentioned);
    await screen.findByTestId('settings.work-notifications.mentioned.error');
    expect(mentioned).toHaveAttribute('aria-checked', 'false');
    expect(mentioned).toHaveFocus();
    said.stop();
    expect(said.texts).toEqual([
      'Saving …',
      'A task of mine is due: Waits to be saved',
      'Someone mentioned me: Saved',
      'A task of mine is due: Saved',
      'Saving …',
      expect.stringMatching(/^Someone mentioned me: /),
    ]);
  });

  it('keeps a refusal of one switch while the change of another that waited is saved', async () => {
    const t = await workWorld();
    setProfile(t.store, {
      ...t.store.getState().me.profile,
      settings: { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { due: true, sprint: true } },
    });
    t.client.on('GET /v1/me', () => ({ settings: { model_access: 'auto', model_id: null, locale: 'en' } }));
    const kept: Record<string, boolean> = { due: true, sprint: true };
    t.client.on('PUT /v1/me/settings', (body) => {
      const wanted = (body as { work_notifications: Record<string, boolean> }).work_notifications;
      if ('due' in wanted) throw new HubError('forbidden', 403);
      Object.assign(kept, wanted);
      return { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { ...kept } };
    });
    mountWork(t, <WorkNotificationsSection />);
    fireEvent.click(screen.getByTestId('settings.work-notifications.due.switch'));
    fireEvent.click(screen.getByTestId('settings.work-notifications.sprint.switch'));
    fireEvent.click(screen.getByTestId('settings.work-notifications.assigned.switch'));
    // the line keeps its order: sprint first, assigned waits on
    await waitFor(() =>
      expect(screen.getByTestId('settings.work-notifications.sprint.switch')).toHaveAttribute('aria-checked', 'false'),
    );
    await waitFor(() =>
      expect(screen.getByTestId('settings.work-notifications.assigned.switch')).toHaveAttribute(
        'aria-checked',
        'false',
      ),
    );
    expect(
      t.client
        .of('PUT /v1/me/settings')
        .map((call) => Object.keys((call.body as { work_notifications: object }).work_notifications)),
    ).toEqual([['due'], ['sprint'], ['assigned']]);
    expect(screen.getByTestId('settings.work-notifications.due.error')).toBeInTheDocument();
    // the focus sat on the body: the switch of the last change takes it
    expect(screen.getByTestId('settings.work-notifications.assigned.switch')).toHaveFocus();
  });

  it('leaves the focus where the person moved it while the line was saved', async () => {
    const t = await workWorld();
    setProfile(t.store, {
      ...t.store.getState().me.profile,
      settings: { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { due: true, sprint: true } },
    });
    t.client.on('GET /v1/me', () => ({ settings: { model_access: 'auto', model_id: null, locale: 'en' } }));
    const kept: Record<string, boolean> = { due: true, sprint: true };
    t.client.on('PUT /v1/me/settings', (body) => {
      Object.assign(kept, (body as { work_notifications: Record<string, boolean> }).work_notifications);
      return { model_access: 'auto', model_id: null, locale: 'en', work_notifications: { ...kept } };
    });
    mountWork(t, <WorkNotificationsSection />);
    const due = screen.getByTestId('settings.work-notifications.due.switch');
    const sprint = screen.getByTestId('settings.work-notifications.sprint.switch');
    const status = screen.getByTestId('settings.work-notifications.status.switch');
    act(() => due.focus());
    fireEvent.click(due);
    act(() => sprint.focus());
    fireEvent.click(sprint);
    // the person moved on to another control while the line is saved
    act(() => status.focus());
    await waitFor(() => expect(sprint).toHaveAttribute('aria-checked', 'false'));
    expect(due).toHaveAttribute('aria-checked', 'false');
    expect(status).toHaveFocus();
    expect(t.client.of('PUT /v1/me/settings')).toHaveLength(2);
  });

  it('shows no value while the hub answered none', async () => {
    const t = await workWorld();
    mountWork(t, <WorkNotificationsSection />);
    expect(screen.getByTestId('settings.work-notifications.unread')).toBeInTheDocument();
    expect(screen.queryByRole('switch')).toBeNull();
  });
});
