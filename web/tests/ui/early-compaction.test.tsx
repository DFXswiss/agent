// The earlier compaction of a task's conversation in the web client (ADR-5798, 06-web.md section 8.6) in jsdom against the
// core task world: the choice in the form "New task" and in "Capture task" (ticked; only switched off it goes with the
// request, also in a kept one), the line for a task that opens with an orchestrator, the one fixed sentence on agent
// programs without a setting for it, and what the tab "Details" shows of the hub's answer - earlier, every reason
// against it, the subagents of an orchestrator, and nothing for an older hub.
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import basic from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { compactionField, taskCompaction } from '../../src/core/tasks/compaction';
import { Composer } from '../../src/ui/composer/Composer';
import { CaptureForm } from '../../src/ui/screens/tasks/CaptureForm';
import { DetailsTab } from '../../src/ui/task-tabs/details/DetailsTab';
import { MODELS } from '../core/tasks/models-fixtures';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';
import { explained } from './explained';
import { mount as mountKit } from './ticketing-kit';

const ON = { ...basic, features: { task_handling: true } } as unknown as PlatformConfig;
const SETTINGS = {
  orchestrator_model: 'claude-fable-5-2',
  executor_model: 'claude-opus-5-5',
  session_model: 'claude-opus-5-5',
  default_handling: 'session',
  default_modes: [] as string[],
};
/** The mode as the hub's catalogue lists it (the fields the web uses). */
const COORDINATOR = {
  name: 'coordinator',
  version: 1,
  title: { de: 'Koordinator', en: 'Coordinator' },
  summary: { de: 'Der Hub führt.', en: 'The hub leads.' },
  needs_all: [],
};
const SENTENCE = /^An agent program without a setting for it ignores the choice\./;
const answer = (t: TaskWorld, body: unknown) => {
  const { task_id, events } = body as { task_id: string; events: unknown[] };
  return {
    task: taskRow(t, { task_id, ...(events.length === 1 && { main_session_id: null, handling: 'todo' }) }),
    session: events.length === 1 ? null : { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
    events: [],
  };
};
const posted = (t: TaskWorld) => t.client.of('POST /v1/tasks').map((call) => call.body as Record<string, unknown>);

async function world(defaults: Partial<typeof SETTINGS> = {}) {
  const t = await taskWorld();
  setConfig(t.store, ON);
  t.client.on('GET /v1/modes', () => ({ modes: [COORDINATOR] }));
  t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
  t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => ({
    settings: { ...SETTINGS, ...defaults },
    defaults: SETTINGS,
    stored: false,
    set_at: null,
  }));
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on('POST /v1/tasks', (body) => answer(t, body));
  return t;
}

describe('the choice of a new task', () => {
  async function composer(defaults?: Partial<typeof SETTINGS>) {
    const t = await world(defaults);
    mount(
      t,
      [
        { path: '/', element: <Composer org={t.org} wg={t.wg} /> },
        { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
      ],
      '/',
    );
    await screen.findByTestId('composer.model');
    return t;
  }
  const check = () => screen.getByTestId('composer.compaction.check');
  const send = () => {
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build it' } });
    fireEvent.click(screen.getByTestId('composer.send'));
  };

  it('is on, and a request then names nothing: on is the default of the hub', async () => {
    const t = await composer();
    expect(check()).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Compact the conversation earlier' })).toBe(check());
    expect(explained('composer.compaction.info')).toContain('Off: only when the agent program does it by itself.');
    expect(screen.queryByTestId('composer.compaction.orchestrator')).toBeNull();
    expect(screen.getByTestId('composer.compaction.program')).toHaveTextContent(SENTENCE);
    send();
    await screen.findByTestId('task.page');
    expect(posted(t)[0]).not.toHaveProperty('early_compaction');
  });

  it('goes with the request when it is switched off, for an agent and for a to-do', async () => {
    for (const handling of ['session', 'todo']) {
      const t = await composer();
      fireEvent.click(await screen.findByTestId(`composer.handling.${handling}`));
      fireEvent.click(check());
      send();
      await screen.findByTestId('task.page');
      expect(posted(t)[0]).toMatchObject({ early_compaction: false, handling });
      cleanup();
    }
  });

  it('prepares a kept request anew when the choice changed', async () => {
    const t = await composer();
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return answer(t, body);
    });
    send();
    await screen.findByTestId('composer.error');
    await waitFor(() => expect(check()).toBeEnabled());
    fireEvent.click(check());
    fail = false;
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [first, second] = posted(t);
    expect(first).not.toHaveProperty('early_compaction');
    expect(second).toMatchObject({ early_compaction: false });
    expect(second!.task_id).not.toBe(first!.task_id);
  });

  it('says for an orchestrator that it is always off, and holds for the subagents', async () => {
    const t = await composer();
    fireEvent.click(await screen.findByTestId('composer.handling.orchestrator'));
    expect(screen.getByTestId('composer.compaction.orchestrator')).toHaveTextContent(
      /^Always off for the orchestrator itself/,
    );
    expect(screen.getByRole('checkbox', { name: 'Subagents compact their conversation earlier' })).toBe(check());
    fireEvent.click(screen.getByTestId('composer.handling.session'));
    expect(screen.queryByTestId('composer.compaction.orchestrator')).toBeNull();
    // the hub refuses a named "on" for an orchestrator, so the form never names it
    fireEvent.click(screen.getByTestId('composer.handling.orchestrator'));
    send();
    await screen.findByTestId('task.page');
    expect(posted(t)[0]).not.toHaveProperty('early_compaction');
  });

  it('says the same for a task that opens in the mode of a coordinator', async () => {
    await composer({ default_modes: ['coordinator'] });
    expect(await screen.findByTestId('composer.compaction.orchestrator')).toBeVisible();
  });
});

describe('the choice in "Capture task"', () => {
  it.each([true, false])('keeps the choice %s with the to-do', async (early) => {
    const t = await world({ default_handling: 'todo' });
    mountKit(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    const check = screen.getByTestId('tickets.capture.compaction.check');
    expect(check).toBeChecked();
    expect(screen.getByTestId('tickets.capture.compaction.program')).toHaveTextContent(SENTENCE);
    if (!early) fireEvent.click(check);
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Rotate keys' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(posted(t)[0]!.early_compaction).toBe(early ? undefined : false);
  });
});

describe('the tab "Details"', () => {
  async function details(compaction: unknown) {
    const t = await world();
    putTasks(t.store, [taskRow(t, { state: 'idle', handling: 'session', compaction }) as TaskRow]);
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 0, next_before: null }));
    mount(t, [{ path: '/', element: <DetailsTab orgId={t.org} taskId={TASK} /> }], '/');
    await screen.findByTestId('task.model');
  }
  const late = (reason: string | null, chosen = true) => ({ chosen, early: false, tokens: null, reason });
  const LATE = 'Only when the agent program does it by itself';

  it.each([
    [{ chosen: true, early: true, tokens: 217_000, reason: null }, /^Earlier, at about 217.000 tokens$/, null],
    [late('choice', false), `${LATE}: switched off when the task was opened`, null],
    [late('window'), `${LATE}: the window of its model is not larger than the earlier limit`, null],
    [late('handling'), `${LATE}: always so for an orchestrator`, 'Its subagents: earlier'],
    [late('mode'), `${LATE}: always so for an orchestrator`, 'Its subagents: earlier'],
    [
      late('hosted', false),
      `${LATE}: always so for an orchestrator`,
      /^Its subagents: only when the agent program does it by itself/,
    ],
    [late('program'), 'No effect: this agent program has no setting for it', null],
    [late('a-later-reason'), LATE, null],
  ])('shows %o', async (compaction, effect, subagents) => {
    await details(compaction);
    expect(screen.getByTestId('task.compaction.effect')).toHaveTextContent(effect);
    if (subagents === null) expect(screen.queryByTestId('task.compaction.subagents')).toBeNull();
    else expect(screen.getByTestId('task.compaction.subagents')).toHaveTextContent(subagents);
    expect(explained('task.compaction.info')).toContain('this applies from the next start of its session');
  });

  it.each([
    [late('program'), 'Chosen when the task was opened: earlier'],
    [late('program', false), 'Chosen when the task was opened: not earlier'],
  ])('shows the stored choice beside a program without a setting: %o', async (compaction, chosen) => {
    await details(compaction);
    expect(screen.getByTestId('task.compaction.effect')).toHaveTextContent(/^No effect: this agent program/);
    expect(screen.getByTestId('task.compaction.chosen')).toHaveTextContent(new RegExp(`^${chosen}$`));
  });

  it('shows nothing of it for a row of an older hub', async () => {
    await details(undefined);
    expect(screen.queryByTestId('task.compaction')).toBeNull();
  });
});

describe('the fields of the contract', () => {
  it('names only a switched-off choice', () => {
    expect([compactionField(true), compactionField(false)]).toEqual([{}, { early_compaction: false }]);
  });

  it('reads no answer that is none', () => {
    const read = (compaction: unknown) => taskCompaction({ compaction } as unknown as TaskRow);
    expect([read(undefined), read(null), read({}), read({ chosen: 'yes' })]).toEqual([null, null, null, null]);
    expect(read({ chosen: true, tokens: 'many', reason: 'choice' })).toEqual({
      chosen: true,
      tokens: null,
      reason: 'choice',
    });
  });
});
