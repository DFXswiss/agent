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
  console.log('printed by a test: token=hidden-value');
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

/** Runs `script` in a worker of the page until it calls `done()`. */
const inWorker = (page: Page, kind: 'Worker' | 'SharedWorker', script: string) =>
  page.evaluate(
    ([shared, body]) =>
      new Promise((resolve) => {
        const start = shared
          ? `onconnect = (event) => { const done = () => event.ports[0].postMessage(1); ${body} }`
          : `const done = () => postMessage(1); ${body}`;
        const url = URL.createObjectURL(new Blob([start], { type: 'text/javascript' }));
        const port = shared ? new SharedWorker(url).port : new Worker(url);
        port.onmessage = () => resolve(null);
      }),
    [kind === 'SharedWorker', script] as const,
  );

test('a write of a shared worker', async ({ page, baseURL }) => {
  await page.goto('/page');
  const write = `fetch('${baseURL}/page', { method: 'POST', mode: 'no-cors' }).then(done, done);`;
  await inWorker(page, 'SharedWorker', write);
});

test('a WebSocket of a worker', async ({ page, baseURL }) => {
  await page.goto('/page');
  await inWorker(page, 'Worker', `new WebSocket('${baseURL!.replace('http', 'ws')}/live').onclose = done;`);
});

for (const name of ['RTCPeerConnection', 'WebTransport'] as const)
  test(`a page that opens a ${name}`, async ({ page }) => {
    await page.goto('/page');
    const opened = await page.evaluate((kind) => {
      try {
        return String(new (window[kind] as new (url?: string) => object)());
      } catch (error) {
        return (error as Error).name;
      }
    }, name);
    expect(opened).toBe('NotAllowedError');
  });

// the replaced constructors hide it; without it a WebRTC connection they do not reach sends UDP past the proxy
test('WebRTC that may send no UDP of its own', ({ launchOptions }) => {
  expect(launchOptions.args).toContain('--force-webrtc-ip-handling-policy=disable_non_proxied_udp');
});

test('a redirect without an end', async ({ page }) => {
  await page.goto('/page');
  await attempt(page, '/loop');
});

test('an answer without an end', async ({ request }) => {
  void request.get('/drip').catch(() => undefined);
});

test('an error of the page', async ({ page }) => {
  await page.goto('/page');
  const thrown = page.waitForEvent('pageerror');
  await page.evaluate(() => void setTimeout(() => Promise.reject(new Error('thrown on the page'))));
  await thrown;
});

test('a read that fails', async ({ page, request }) => {
  await page.goto('/page');
  await attempt(page, '/broken');
  await request.get('/broken').catch(() => undefined);
});

test('a failure with a secret on the page', async ({ page }) => {
  await page.goto('/page');
  await page.evaluate(() => (document.body.textContent = 'token=hidden-value'));
  await expect(page.locator('body')).toHaveText('something else', { timeout: 100 });
});

test('reads still open at the end', async ({ page }) => {
  await page.goto('/page');
  await page.evaluate(() => {
    for (let count = 0; count < 20; count += 1) void fetch('/page').catch(() => undefined);
  });
});

test('routing of its own', async ({ page }) => {
  await page.route('**/*', (route) => route.continue());
});

test('a browser of its own', async ({ page }) => {
  await page.context().browser()!.browserType().launch();
});

test('a stored session', async ({ browser }) => {
  await browser.newContext({ storageState: { cookies: [], origins: [] } });
});

test('a proxy of its own', async ({ browser }) => {
  await browser.newContext({ proxy: { server: 'http://127.0.0.1:1' } });
});

test('a request with options', async ({ request }) => {
  await request.get('/page', { headers: { accept: 'text/html' } });
});
