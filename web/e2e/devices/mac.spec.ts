// Dedicated Mac state cards through the real compiled web client and local Hub: the device double signs the same
// workgroup events as a runner, including the production no-box waiting shape and a released assigned Mac.
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

test('shows waiting and released dedicated Mac states from signed session events', async ({ page, baseURL }) => {
  await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Build the desktop release');
  const session = await mainSession(task);
  await walk(session.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });

  await sessionEvents(session.session_id, [
    {
      kind: 'mac.state',
      body: {
        mac_id: 'mac-0123abcd',
        state: 'waiting',
        scope: 'session',
        purpose: 'Build the desktop release',
        box: null,
        model: null,
        chip: null,
        position: 2,
        reason: 'erasing',
        until: null,
        started_at: '2026-11-26T18:00:00.000Z',
        ended_at: null,
        runtime_ms: 0,
      },
    },
    {
      kind: 'mac.state',
      body: {
        mac_id: 'mac-0123abcd',
        state: 'released',
        scope: 'session',
        purpose: 'Build the desktop release',
        box: 'mac-studio-01',
        model: 'Mac Studio',
        chip: 'Apple M5 Ultra',
        position: null,
        reason: 'released',
        until: '2026-11-26T22:00:00.000Z',
        started_at: '2026-11-26T18:00:00.000Z',
        ended_at: '2026-11-26T19:00:00.000Z',
        runtime_ms: 3_600_000,
      },
    },
  ]);

  const waiting = page.locator('[data-testid="chat.mac.state"][data-state="waiting"]');
  await expect(waiting.getByTestId('chat.mac.state.title')).toHaveText(/(Waiting|Wartet).*(place|Platz) 2/);
  await expect(waiting.getByTestId('chat.mac.state.box')).toHaveCount(0);
  await expect(waiting.getByTestId('chat.mac.state.runtime')).toHaveCount(0);

  const released = page.locator('[data-testid="chat.mac.state"][data-state="released"]');
  await expect(released.getByTestId('chat.mac.state.box')).toHaveText('mac-studio-01: Mac Studio, Apple M5 Ultra');
  await expect(released.getByTestId('chat.mac.state.runtime')).toHaveText(/^(Runtime|Laufzeit) 1 h$/);
  await expect(released.getByTestId('chat.mac.state.erase')).toHaveText(/(erased completely|vollständig gelöscht)/);
});
