// The task tab "Claude Code" (KONZEPT E-43 and E-46, ADR-105) against the real hub and the device double, on the
// desktop and both phones:
//
// - Look: the page is the task's text protocol in the app's page frame (one slim bar; the app's header and navigation
//   stay, pull request #1014), drawn the way Claude Code draws a conversation – dark, in a terminal font, its header,
//   prompts, answers, a folded run of tool calls and a file change, one input docked at the bottom of the window and
//   the status line below it; no terminal screen, no recording (E-46); no layout, touch-target or accessibility
//   problem on the desktop and both phones, no runtime <style> (CSP fixture).
// - Place (pull request #1014): it opens at the newest line and follows new lines; scrolled up it stays put and offers
//   "Jump to the latest item"; older lines keep the visible ones in place; "Full screen" lays it over the whole
//   window, and the same button or Esc brings it back (Esc then interrupts nothing).
// - Use: Enter sends a signed prompt (it appears in the protocol and the chat), Shift+Enter starts a line, Esc
//   interrupts the turn (`interrupt` control); a failed send and being offline are lines above the input (the browser
//   half of the merged line coverage, decision WEB-03 section 18).
// - Queue: a prompt sent while the session works is Claude Code's queued message above the input; a click on its text
//   reaches the prompt bar drawn over the touch target of "Withdraw" below it, never the button.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { outputEvent, sessionEvents } from '../helpers/sessions.ts';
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
    // a command keeps its program name only (owner decision of 2026-12-12): `npm test` becomes `npm`
    { kind: 'session.tool', body: { name: 'Bash', input_summary: 'npm', input: '{"command":"npm test"}' } },
    { kind: 'session.file', body: { path: 'src/session.ts', op: 'edit', sha256: 'a'.repeat(64), size: 9 } },
  ]);
  return { user, task, session };
}

/** Whether the point at the middle of `testId`'s element shows that element (nothing lies over it). */
async function shown(page: Page, testId: string): Promise<boolean> {
  return page.evaluate((id) => {
    const element = document.querySelector(`[data-testid="${id}"]`);
    if (element === null) return false;
    const box = element.getBoundingClientRect();
    return element.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
  }, testId);
}

/** How far the protocol is scrolled from its end (CSS pixels). */
async function fromEnd(page: Page): Promise<number> {
  return page
    .getByTestId('task.terminal.protocol')
    .evaluate((box) => Math.round(box.scrollHeight - box.scrollTop - box.clientHeight));
}

/** The first row whose top edge is inside the protocol's box, with its distance from the box's top. */
async function firstVisibleRow(page: Page): Promise<{ key: string; offset: number }> {
  return page.getByTestId('task.terminal.protocol').evaluate((box) => {
    const top = box.getBoundingClientRect().top;
    const row = [...box.querySelectorAll<HTMLElement>('[data-key]')].find(
      (item) => item.getBoundingClientRect().top >= top,
    )!;
    return { key: row.dataset.key!, offset: Math.round(row.getBoundingClientRect().top - top) };
  });
}

/** The distance of the row `key` from the protocol's top. */
async function rowOffset(page: Page, key: string): Promise<number> {
  return page.getByTestId('task.terminal.protocol').evaluate((box, wanted) => {
    const row = [...box.querySelectorAll<HTMLElement>('[data-key]')].find((item) => item.dataset.key === wanted)!;
    return Math.round(row.getBoundingClientRect().top - box.getBoundingClientRect().top);
  }, key);
}

const lines = (from: number, count: number) =>
  Array.from({ length: count }, (_, index) => outputEvent(`Line ${from + index}`));

test('looks like Claude Code: the text protocol in the page frame and one docked input', async ({ page, baseURL }) => {
  await openTask(page, baseURL!);
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal');
  // in the page frame like every other tab: the app's header and navigation stay in view
  await expect(page.getByTestId('task.screen')).toHaveAttribute('data-frame', 'framed');
  expect(await shown(page, 'shell.header')).toBe(true);
  expect(await page.getByTestId('task.screen').evaluate((node) => getComputedStyle(node).position)).not.toBe('fixed');
  const protocol = page.getByTestId('task.terminal.protocol');
  await expect(protocol).toContainText('Sessions that expire during a request are still accepted.');
  await expect(protocol).toContainText('Reading the expiry check.');
  // drawn as Claude Code draws it (ADR-105 addendum of 2026-12-02): its header, `❯` prompts, `●` answers, a run of
  // tool calls folded into one line that opens on a click, a file change as `Update(path)`
  await expect(protocol.getByTestId('claude.header')).toContainText('Claude Code');
  await expect(protocol.getByTestId('chat.prompt.text').first()).toContainText('❯');
  await expect(protocol.getByTestId('claude.tools.summary')).toHaveText('Ran 1 shell command');
  await protocol.getByTestId('claude.tools.summary').click();
  await expect(protocol).toContainText('Bash(npm)');
  await expect(protocol).not.toContainText('npm test');
  await expect(protocol).toContainText('Update(src/session.ts)');
  await expect(page.getByTestId('claude.status')).toContainText("don't ask on");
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
  // the input is at the bottom of the window, above a bottom navigation, a touch target, and the page never scrolls
  // sideways; the page fills the height below the header and does not grow with the protocol
  expect(look.field.bottom).toBeLessThanOrEqual(look.viewport.height + 1);
  expect(await shown(page, 'chat.composer.prompt')).toBe(true);
  expect(look.field.height).toBeGreaterThanOrEqual(44);
  // it ends at the bottom of the window, above the shell's bottom padding (the bottom navigation of a phone), also with
  // only a few lines in the protocol
  const end = await page.getByTestId('task.screen').evaluate((node) => {
    const shell = document.querySelector<HTMLElement>('[data-testid="shell.layout"]')!;
    return {
      bottom: node.getBoundingClientRect().bottom + scrollY,
      limit: innerHeight - parseFloat(getComputedStyle(shell).paddingBottom),
    };
  });
  expect(Math.abs(end.bottom - end.limit)).toBeLessThanOrEqual(1);
  expect(look.scrollWidth).toBeLessThanOrEqual(look.viewport.width);
  expect(await layoutProblems(page)).toEqual([]);
  // a prompt bar is positioned, so it is drawn over the touch target of a line button below it (`PromptBar`,
  // `LINE_BUTTON`); a click on a queued message's bar is checked in the test of queued messages below
  const bar = protocol.getByTestId('chat.prompt.text').first();
  expect(await bar.evaluate((node) => getComputedStyle(node).position)).toBe('relative');
  expect(await page.locator('html').getAttribute('data-style-injections')).toBeNull();
});

test('opens at the newest line, follows it, stays put when scrolled up, and older lines keep the place', async ({
  page,
  baseURL,
}) => {
  const { session } = await openTask(page, baseURL!);
  // more lines than one page of the protocol (200 events): opened again, the oldest are read at the start of the protocol
  await sessionEvents(session, lines(0, 260));
  await page.reload();
  await page.getByTestId('login.submit').click();
  const protocol = page.getByTestId('task.terminal.protocol');
  await expect(protocol).toContainText('Line 259');
  // as in Safari before 27, which has no scroll anchoring: the client keeps the lines in place itself (`ScrollKeeper`,
  // `useFollowEnd`)
  await protocol.evaluate((box) => {
    (box as HTMLElement).style.overflowAnchor = 'none';
  });
  await expect.poll(() => fromEnd(page)).toBeLessThanOrEqual(1);
  await expect(protocol).toHaveAttribute('data-follow', 'end');
  await expect(page.getByTestId('task.terminal.newest')).toHaveCount(0);
  // new lines: still at the newest
  await sessionEvents(session, lines(260, 5));
  await expect(protocol).toContainText('Line 264');
  await expect.poll(() => fromEnd(page)).toBeLessThanOrEqual(1);
  // scrolled up: new lines move nothing, the way back is offered
  await protocol.evaluate((box) => {
    box.scrollTop = Math.round((box.scrollHeight - box.clientHeight) / 2);
  });
  await expect(page.getByTestId('task.terminal.newest')).toBeVisible();
  await expect(protocol).toHaveAttribute('data-follow', 'away');
  const before = await firstVisibleRow(page);
  await sessionEvents(session, lines(265, 3));
  await expect(protocol).toContainText('Line 267');
  expect(Math.abs((await rowOffset(page, before.key)) - before.offset)).toBeLessThanOrEqual(2);
  expect(await fromEnd(page)).toBeGreaterThan(24);
  // the way back: at the newest line and following again
  await page.getByTestId('task.terminal.newest').click();
  await expect.poll(() => fromEnd(page)).toBeLessThanOrEqual(1);
  await expect(page.getByTestId('task.terminal.newest')).toHaveCount(0);
  await sessionEvents(session, lines(268, 2));
  await expect(protocol).toContainText('Line 269');
  await expect.poll(() => fromEnd(page)).toBeLessThanOrEqual(1);
  // scrolled towards the start, older lines come by themselves, those of the hub too, and the lines in view stay where
  // they are; no control asks for them
  const timeline = protocol.getByTestId('chat.timeline');
  const total = Number(await timeline.getAttribute('data-total'));
  const loaded = async () => Number(await timeline.getAttribute('data-total'));
  const firstShown = () => timeline.locator('[data-key]').first().getAttribute('data-key');
  let kept = await firstVisibleRow(page);
  for (let step = 0; step < 12 && (await loaded()) === total; step += 1) {
    const start = await firstShown();
    // near the start (`NEAR_END_MARGIN`: within half the height of the box), but not at it
    await protocol.evaluate((box) => {
      box.scrollTop = Math.round(box.clientHeight / 4);
    });
    kept = await firstVisibleRow(page);
    await expect.poll(async () => (await loaded()) > total || (await firstShown()) !== start).toBe(true);
  }
  await expect(protocol).toHaveAttribute('data-follow', 'away');
  expect(await loaded()).toBeGreaterThan(total);
  await expect.poll(async () => Math.abs((await rowOffset(page, kept.key)) - kept.offset)).toBeLessThanOrEqual(2);
});

test('goes full screen on request and comes back with the button or Esc, which then interrupts nothing', async ({
  page,
  baseURL,
}) => {
  const { session } = await openTask(page, baseURL!);
  const controls: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith(`/v1/sessions/${session}/control`))
      controls.push(request.url());
  });
  const screenPage = page.getByTestId('task.screen');
  const button = page.getByTestId('task.fullscreen');
  await expect(button).toHaveText('Full screen');
  await button.click();
  await expect(screenPage).toHaveAttribute('data-frame', 'full');
  await expect(button).toHaveText('Exit full screen');
  const viewport = page.viewportSize()!;
  expect(await screenPage.boundingBox()).toEqual({ x: 0, y: 0, width: viewport.width, height: viewport.height });
  await expect.poll(() => shown(page, 'shell.header')).toBe(false);
  // over the whole window no theme is applied to the document
  expect(await page.locator('html').getAttribute('data-theme')).toBeNull();
  // Esc leaves full screen and does not interrupt the working session
  await page.getByTestId('chat.composer.prompt').press('Escape');
  await expect(screenPage).toHaveAttribute('data-frame', 'framed');
  // once the frame has settled, the app's header is in view again
  await expect.poll(() => shown(page, 'shell.header')).toBe(true);
  // the same button leaves it too
  await button.click();
  await expect(screenPage).toHaveAttribute('data-frame', 'full');
  await button.click();
  await expect(screenPage).toHaveAttribute('data-frame', 'framed');
  await expect.poll(() => shown(page, 'shell.header')).toBe(true);
  expect(controls).toEqual([]);
  expect(await layoutProblems(page)).toEqual([]);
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
  // the chat shows the newest item first (the DFX Work design, #1608)
  await expect(page.getByTestId('chat.prompt.text').first()).toHaveText('Also cover the boundary with a test');
});

test('draws a queued message as Claude Code does, and a click on its text never withdraws it', async ({
  page,
  baseURL,
}) => {
  await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Long running work', 'terminal');
  await walk((await mainSession(task)).session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await expect(page.getByTestId('claude.spinner')).toBeVisible();
  const queued = page.waitForResponse(
    (response) =>
      response.request().method() === 'POST' && new URL(response.url()).pathname === `/v1/tasks/${task}/prompts`,
  );
  const field = page.getByTestId('chat.composer.prompt');
  await field.fill('And now the tests');
  await field.press('Enter');
  expect((await queued).ok()).toBe(true);
  // `❯ text` on the bar and `⎿ Queued · You · Waiting · Withdraw` below it, above the input
  const row = page.getByTestId('claude.above-input').getByTestId('chat.queue.item').last();
  await expect(row).toHaveAttribute('data-state', 'waiting');
  const text = row.getByTestId('chat.queue.text');
  await expect(text).toContainText('And now the tests');
  await expect(row.getByTestId('chat.queue.author')).toHaveText('You');
  const withdraw = row.getByTestId('chat.queue.withdraw');
  await expect(withdraw).toBeVisible();
  const withdrawals: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/withdraw')) withdrawals.push(request.url());
  });
  // a click on the bar right above "Withdraw", inside the button's touch target, reaches the bar
  const bar = (await text.boundingBox())!;
  const button = (await withdraw.boundingBox())!;
  const point = { x: button.x + button.width / 2, y: bar.y + bar.height - 2 };
  expect(point.y).toBeGreaterThan(button.y);
  expect(await text.evaluate((node, at) => node.contains(document.elementFromPoint(at.x, at.y)), point)).toBe(true);
  await page.mouse.click(point.x, point.y);
  // "Withdraw" itself withdraws (the device double cannot decide it, so the hub refuses with its reason)
  await withdraw.click();
  await expect(row.getByTestId('chat.queue.error')).toBeVisible();
  expect(withdrawals).toHaveLength(1);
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
