// The platform browser in the web (06-web.md section 5.4b, ADR-085) against the real hub, on the desktop and on the
// phones: the chat card of `browser.state` with "Watch live" into the session's Browser tab, the action record newest
// first (typed text as stored, masked by the runner) and without any picture (the hub stores no images), a live entry
// arriving while the tab watches, unreadable entries, the record read newest first with older pages on demand, the
// bandwidth choice kept in the browser and the note on the work VM's own browser.
// The live picture itself needs a device that posts frames: it is covered by the unit tests and E2E-66.
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

const BROWSER = 'br-0123456789ab';

const opened = {
  kind: 'browser.state',
  body: {
    browser_id: BROWSER,
    operation_id: null,
    implicit: true,
    state: 'open',
    workvm_id: 'wvm-0123abcd',
    reason: null,
    url: 'https://example.com/login',
    actions: 0,
    ready_ms: 3200,
    idle_seconds: 600,
    opened_at: new Date().toISOString(),
    closed_at: null,
  },
};

const action = (seq: number, tool: string, name: string, extra: Record<string, unknown> = {}) => ({
  kind: 'browser.action',
  body: {
    browser_id: BROWSER,
    seq,
    tool,
    action: name,
    target: null,
    text: null,
    url: 'https://example.com/login',
    title: 'Sign in',
    tab: 0,
    ok: true,
    error: null,
    notice: null,
    at: new Date().toISOString(),
    duration_ms: 80,
    ...extra,
  },
});

test('shows the browser card and the record newest first without pictures', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Sign in on the test page');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  // 23 entries: more than the newest page of 20, so the older ones are read on demand
  await sessionEvents(main.session_id, [
    opened,
    ...Array.from({ length: 19 }, (_, index) => action(index + 1, 'browser_scroll', 'scroll')),
    { kind: 'browser.action', body: { browser_id: BROWSER, broken: true } },
    action(20, 'browser_navigate', 'navigate'),
    action(21, 'browser_type', 'type', { target: '#password', text: '••••' }),
    action(22, 'browser_click', 'click', { target: 'text=Sign in' }),
  ]);
  const card = page.getByTestId('chat.browser.state');
  await expect(card).toHaveAttribute('data-state', 'open');
  await expect(card.getByTestId('chat.browser.state.implicit')).toBeVisible();
  await card.getByTestId('browser.watch').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/s/${main.session_id}\\?tab=browser$`));
  await expect(page.getByTestId('session.tabs.browser')).toHaveAttribute('aria-current', 'page');
  const rows = page.getByTestId('browser.record.row');
  await expect(rows).toHaveCount(20);
  await expect(page.getByTestId('browser.record.range')).toContainText('older ones are loaded as you page on');
  await expect(rows.first()).toHaveAttribute('data-tool', 'browser_click');
  await expect(rows.nth(1).getByTestId('browser.record.text')).toHaveText('••••');
  await expect(rows.nth(2).getByTestId('browser.record.action')).toHaveText('browser_navigate · navigate');
  await expect(rows.nth(3)).toContainText('This entry could not be read (body_invalid).');
  // no picture of an action; without a live frame the tab says so
  await expect(page.getByTestId('browser.tab').locator('img')).toHaveCount(0);
  await expect(page.getByTestId('browser.live')).toHaveCount(0);
  await expect(page.getByTestId('browser.picture.none')).toContainText('No live picture.');
  await page.getByTestId('browser.info').click();
  await expect(page.getByTestId('browser.info.text')).toContainText('neither recorded nor live');
  await page.getByTestId('browser.info.close').click();
  // the older entries are read when the window reaches them
  await page.getByTestId('browser.record.older').click();
  await expect(rows).toHaveCount(3);
  await expect(page.getByTestId('browser.record.range')).toHaveText('Entries 21–23 of 23, newest first');
  await page.getByTestId('browser.record.newest').click();
  // a new entry arrives while the tab watches the session's browser
  await sessionEvents(main.session_id, [action(23, 'browser_press', 'press')]);
  await expect(rows.first()).toHaveAttribute('data-tool', 'browser_press');
  // the bandwidth choice stays in this browser
  await page.getByTestId('browser.kbps').selectOption('sharp');
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('browser.kbps')).toHaveValue('sharp');
  await expect(rows).toHaveCount(20);
  await expect(rows.first()).toHaveAttribute('data-tool', 'browser_press');
});
