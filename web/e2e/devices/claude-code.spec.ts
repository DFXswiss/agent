// The task tab "Claude Code" (KONZEPT E-43 and E-46, ADR-105) against the real hub and the device double, on the
// desktop and both phones:
//
// - Look: the page is the task's text protocol over the whole window (one slim bar) in Claude Code's look – dark, in a
//   terminal font – with the prompt, the outputs, the tool calls and the file changes of the session as text, and one
//   input docked at the bottom; no terminal screen, no recording (E-46); no layout, touch-target or accessibility
//   problem, no runtime <style> (CSP fixture).
// - Use: Enter sends a signed prompt (it appears in the protocol and the chat), Shift+Enter starts a line, Esc
//   interrupts the turn (`interrupt` control); a failed send and being offline are lines above the input (the browser
//   half of the merged coverage, decision WEB-03 section 18c).
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { contrastRatio } from '../helpers/contrast.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

async function openTask(page: Page, baseURL: string) {
  await page.addInitScript({
    content: `new MutationObserver((records) => {
      for (const record of records) for (const node of record.addedNodes) {
        if (node.nodeName === 'STYLE' && node.isConnected) document.documentElement.dataset.styleInjections = '1';
      }
    }).observe(document, { childList: true, subtree: true });`,
  });
  const user = await freshUser(page, baseURL, { poolReady: 2 });
  const task = await sendPrompt(page, 'Sessions that expire during a request are still accepted.', 'terminal');
  const session = (await mainSession(task)).session_id;
  // the start shows as lines of the TUI, the input waits below
  await expect(page.getByTestId('terminal.start')).toBeVisible();
  await expect(page.getByTestId('terminal.input')).toBeVisible();
  await walk(session, [...START_STEPS, 'working'], { intervalMs: 20 });
  await expect(page.getByTestId('terminal.start')).toHaveCount(0);
  await sessionEvents(session, [
    { kind: 'session.output', body: { text: 'Reading the expiry check.' } },
    { kind: 'session.tool', body: { name: 'Bash', input_summary: 'npm test' } },
    { kind: 'session.file', body: { path: 'src/session.ts', op: 'edit' } },
  ]);
  return { user, task, session };
}

test('looks like Claude Code: the text protocol over the whole window and one docked input', async ({
  page,
  baseURL,
}) => {
  await openTask(page, baseURL!);
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal');
  const protocol = page.getByTestId('task.terminal.protocol');
  await expect(protocol).toContainText('Sessions that expire during a request are still accepted.');
  await expect(protocol).toContainText('Reading the expiry check.');
  await expect(protocol).toContainText('npm test');
  await expect(protocol).toContainText('src/session.ts');
  // no terminal screen of any kind, one input on the whole page
  await expect(page.locator('.xterm, canvas')).toHaveCount(0);
  await expect(page.locator('textarea')).toHaveCount(1);
  await expect(page.getByTestId('terminal.input.marker')).toHaveText('❯');
  const look = await page.evaluate(() => {
    const tab = document.querySelector('[data-testid="task.terminal"]')!;
    const field = document.querySelector('[data-testid="chat.composer.prompt"]')!.getBoundingClientRect();
    return {
      background: getComputedStyle(tab).backgroundColor,
      fontFamily: getComputedStyle(tab).fontFamily,
      field: { bottom: field.bottom, height: field.height },
      viewport: { width: innerWidth, height: innerHeight },
      scrollWidth: document.documentElement.scrollWidth,
    };
  });
  expect(look.background).toBe('rgb(30, 30, 30)');
  expect(look.fontFamily).toContain('DejaVu Sans Mono');
  // the input is at the bottom of the window, a touch target, and the page never scrolls sideways
  expect(look.field.bottom).toBeLessThanOrEqual(look.viewport.height + 1);
  expect(look.field.height).toBeGreaterThanOrEqual(44);
  expect(look.scrollWidth).toBeLessThanOrEqual(look.viewport.width);
  const darkCountdown = protocol.getByTestId('countdown.summary');
  await expect(darkCountdown).toBeVisible();
  await expect(async () => {
    expect(await contrastRatio(darkCountdown)).toBeGreaterThanOrEqual(4.5);
  }).toPass({ timeout: 5000 });
  expect(await layoutProblems(page)).toEqual([]);
  expect(await page.locator('html').getAttribute('data-style-injections')).toBeNull();

  await page.getByTestId('task.tabs.chat').click();
  const lightCountdown = page.getByTestId('countdown.summary');
  await expect(lightCountdown).toBeVisible();
  await expect(async () => {
    expect(await contrastRatio(lightCountdown)).toBeGreaterThanOrEqual(4.5);
  }).toPass({ timeout: 5000 });
});

test('is used like Claude Code: Enter sends, Shift+Enter starts a line, Esc interrupts', async ({ page, baseURL }) => {
  const { session } = await openTask(page, baseURL!);
  const field = page.getByTestId('chat.composer.prompt');
  await expect(field).toBeFocused();
  await field.pressSequentially('Also cover the boundary');
  await field.press('Shift+Enter');
  await field.pressSequentially('with a test');
  await expect(field).toHaveValue('Also cover the boundary\nwith a test');
  await expect(page.getByTestId('terminal.input')).toHaveAttribute('data-rows', '2');
  const sent = page.waitForRequest(
    (request) => request.method() === 'POST' && /\/v1\/tasks\/[^/]+\/prompts$/.test(request.url()),
  );
  await field.press('Enter');
  await sent;
  await expect(field).toHaveValue('');
  await expect(page.getByTestId('task.terminal.protocol')).toContainText('Also cover the boundary');
  // Esc interrupts the working session, wherever the focus is
  const interrupted = page.waitForRequest(
    (request) => request.method() === 'POST' && request.url().endsWith(`/v1/sessions/${session}/control`),
  );
  await page.getByTestId('task.title').click();
  await page.keyboard.press('Escape');
  expect((await interrupted).postDataJSON()).toEqual({ action: 'interrupt' });
  // the prompt is a signed prompt of the task, as from the chat
  await page.getByTestId('task.tabs.chat').click();
  await expect(page.getByTestId('chat.prompt.text').last()).toHaveText('Also cover the boundary with a test');
});

test('shows a send that failed and being offline as lines of the TUI above the input', async ({
  page,
  context,
  baseURL,
}) => {
  await openTask(page, baseURL!);
  const field = page.getByTestId('chat.composer.prompt');
  const prompts = /\/v1\/tasks\/[^/]+\/prompts$/;
  await page.route(prompts, (route) => route.abort());
  await field.pressSequentially('This one does not arrive');
  await field.press('Enter');
  const failure = page.getByTestId('terminal.input.failure');
  await expect(failure).toHaveAttribute('role', 'alert');
  await expect(failure).toContainText('⎿');
  await page.unroute(prompts);
  // offline: a quiet line of its own, no alert; it goes when the browser is back online
  await context.setOffline(true);
  const offline = page.getByTestId('terminal.input.offline');
  await expect(offline).toContainText('⎿');
  await expect(offline).not.toHaveAttribute('role');
  await expect(offline).not.toHaveAttribute('data-code');
  await context.setOffline(false);
  await expect(offline).toHaveCount(0);
});

test('shows a finite protocol load failure, then reloads the real decrypted protocol', async ({ page, baseURL }) => {
  const { task } = await openTask(page, baseURL!);
  const taskEvents = (url: URL) =>
    /^\/v1\/scopes\/[^/]+\/events$/.test(url.pathname) &&
    url.searchParams.has('before') &&
    url.searchParams.get('task') === task &&
    url.searchParams.get('kinds')?.split(',').includes('session.output') === true;
  await page.route(
    taskEvents,
    (route) => {
      expect(route.request().method()).toBe('GET');
      return route.fulfill({ status: 503, json: { error: 'unavailable' } });
    },
    { times: 1 },
  );

  await page.reload();
  await page.getByTestId('login.submit').click();
  const failure = page.getByTestId('chat.error');
  await expect(failure).toHaveAttribute('role', 'alert');
  await expect(failure).toHaveAttribute('data-code', 'unavailable');
  await page.getByTestId('chat.reload').click();
  await expect(failure).toHaveCount(0);
  await expect(page.getByTestId('task.terminal.protocol')).toContainText('Reading the expiry check.');
});
