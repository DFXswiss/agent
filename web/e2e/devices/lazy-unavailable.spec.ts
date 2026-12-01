// ACC-FINAL decision 11: a lazily loaded part whose chunk cannot be fetched (the link to the hub is down at that moment)
// degrades to its plain fallback instead of failing the screen – the chat shows the output as plain text, the session's
// Browser tab says it is unavailable; the screen itself stays usable (no error page).
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

const NAVIGATION_CHUNK = /\/assets\/(Sidebar|BottomNav)-[\w-]+\.js$/;

test('navigation chunk failures stay inside the authenticated shell at each responsive boundary', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  const requested: string[] = [];
  await page.route(NAVIGATION_CHUNK, (route) => {
    requested.push(new URL(route.request().url()).pathname);
    return route.abort('connectionreset');
  });
  const user = await freshUser(page, baseURL!);

  const content = page.getByTestId('home.screen');
  const home = new URL(`/o/${user.org}`, baseURL!).toString();
  await expect(page).toHaveURL(home);
  await expect(content).toBeVisible();
  await expect(page.getByTestId('shell.nav')).toBeVisible();
  await expect(page.getByTestId('shell.sidebar')).toHaveCount(0);
  await expect(page.getByTestId('shell.bottom')).toHaveCount(0);
  expect(requested).toEqual([]);

  const sidebarFailed = page.waitForEvent('requestfailed', (request) =>
    /\/assets\/Sidebar-[\w-]+\.js$/.test(request.url()),
  );
  await page.setViewportSize({ width: 1280, height: 900 });
  await sidebarFailed;
  await expect(page).toHaveURL(home);
  await expect(page.getByTestId('shell.navigation.sidebar.failed')).toBeVisible();
  await expect(content).toBeVisible();
  await expect(page.getByTestId('error.reload')).toHaveCount(0);

  const bottomFailed = page.waitForEvent('requestfailed', (request) =>
    /\/assets\/BottomNav-[\w-]+\.js$/.test(request.url()),
  );
  await page.setViewportSize({ width: 412, height: 915 });
  await bottomFailed;
  await expect(page).toHaveURL(home);
  await expect(page.getByTestId('shell.navigation.bottom.failed')).toBeVisible();
  await expect(content).toBeVisible();
  await expect(page.getByTestId('error.reload')).toHaveCount(0);
  expect(requested).toHaveLength(2);
  expect(requested[0]).toMatch(/\/assets\/Sidebar-[\w-]+\.js$/);
  expect(requested[1]).toMatch(/\/assets\/BottomNav-[\w-]+\.js$/);
});

test('a lazy chunk that cannot be fetched leaves its plain fallback, not an error page', async ({ page, baseURL }) => {
  await page.route(/\/assets\/(Markdown|BrowserTab)-[\w-]+\.js$/, (route) => route.abort('connectionreset'));
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Explain the plan');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const markdownFailed = page.waitForEvent('requestfailed', (request) => /\/assets\/Markdown-/.test(request.url()));
  await sessionEvents(main.session_id, [
    {
      kind: 'session.output',
      body: { message_id: 'm1', role: 'assistant', turn: 1, text: 'The **plan** has 2 steps.' },
    },
  ]);
  await markdownFailed; // the chunk was asked for and failed: what follows is the fallback, not the loading state
  const output = page.getByTestId('chat.output');
  await expect(output).toContainText('The **plan** has 2 steps.');
  await expect(output.locator('strong')).toHaveCount(0);
  await expect(page.getByTestId('error.reload')).toHaveCount(0);
  await page.getByTestId('task.tabs.sessions').click();
  await page
    .locator(`[data-testid="sessions.node"][data-session="${main.session_id}"]`)
    .getByTestId('sessions.link')
    .first()
    .click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/s/${main.session_id}$`));
  await page.getByTestId('session.tabs.browser').click();
  await expect(page.getByTestId('browser.chunk-unavailable')).toBeVisible();
  await expect(page.getByTestId('session.title')).toBeVisible();
  await expect(page.getByTestId('error.reload')).toHaveCount(0);
});
