// What the request guard of a run stops, one test each (`environment-run.spec.ts` runs them against a local server). Every
// test catches the error or ignores it: the guard fails it all the same.
import { expect, test, type Page } from '../fixtures/environment.ts';

const attempt = (page: Page, url: string, method = 'GET') =>
  page.evaluate(([to, how]) => fetch(to!, { method: how!, mode: 'no-cors' }).then(String, String), [url, method]);

test('reads and follows a listed redirect', async ({ page, request }) => {
  await page.goto('/moved');
  await expect(page).toHaveTitle('page');
  await page.evaluate(() => console.warn('said on the page'));
  const answer = await request.get('/moved');
  expect([answer.status(), new URL(answer.url()).pathname]).toEqual([200, '/page']);
});

test('another host', async ({ page }) => {
  await page.goto('/page');
  await attempt(page, 'https://example.org/?token=hidden-value');
});

test('a write', async ({ page }) => {
  await page.goto('/page');
  await attempt(page, '/page', 'POST');
});

test('an unlisted path', async ({ page }) => {
  await page.goto('/page');
  await attempt(page, '/unlisted');
});

test('a redirect to an unlisted path', async ({ page }) => {
  await page.goto('/page');
  await attempt(page, '/away');
});

test('a WebSocket', async ({ page }) => {
  await page.goto('/page');
  await page.evaluate(
    () => new Promise((resolve) => (new WebSocket(`ws://${location.host}/live`).onclose = () => resolve(null))),
  );
});

test('an event stream', async ({ page }) => {
  await page.goto('/page');
  await page.evaluate(() => new Promise((resolve) => (new EventSource('/v1/events').onerror = () => resolve(null))));
});

test('the request fixture', async ({ request }) => {
  await request.get('/unlisted').catch(() => undefined);
});

test('a connection of its own', async ({ baseURL }) => {
  await fetch(`${baseURL}/unlisted`).catch(() => undefined);
});

test('routing of its own', async ({ page }) => {
  await page.route('**/*', (route) => route.continue());
});
