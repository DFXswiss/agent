// One live stream per browser profile (06-web.md sections 1.3 and 12.5, `core/net/shared.ts`) against the real hub:
// twelve tabs of one browser hold exactly one open `GET /v1/stream`, an entry written in one tab reaches all twelve
// live, the stream moves to another tab when the leader's tab closes, and a stream the hub refuses with
// `429 rate_limited` makes every tab say so plainly and connect again by itself after `Retry-After`.
import type { BrowserContext, Page, Request } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';

// the tabs of one browser stay signed in (rule E-40): a new tab opens unlocked, without the passkey
test.use({ staySignedIn: true });

const TABS = 12;
const STREAM = '**/v1/stream**';

/** The tabs of the browser's open live streams, one entry per stream (a closed tab's stream ends with it). */
function watchStreams(context: BrowserContext): () => Page[] {
  const open = new Map<Request, Page>();
  context.on('request', (request) => {
    if (new URL(request.url()).pathname === '/v1/stream') open.set(request, request.frame().page());
  });
  const ended = (request: Request) => void open.delete(request);
  context.on('requestfinished', ended);
  context.on('requestfailed', ended);
  return () => [...open.values()].filter((tab) => !tab.isClosed());
}

async function write(page: Page, text: string): Promise<void> {
  await page.getByTestId('whiteboard.create').click();
  await page.getByTestId('whiteboard.editor.text').fill(text);
  await page.getByTestId('whiteboard.editor.save').click();
}

async function expectLive(pages: readonly Page[]): Promise<void> {
  // the state stands in the account menu; the header's live region says it with the menu closed
  for (const tab of pages) {
    await expect(tab.getByTestId('shell.connection.announce')).toHaveText('Connection is live', { timeout: 30_000 });
  }
}

test('twelve tabs share one live stream, hand it over and wait together after 429', async ({
  page,
  context,
  baseURL,
}) => {
  test.setTimeout(240_000);
  const open = watchStreams(context);
  await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL!, code: false });
  await page.goto(`/o/${done.org}/whiteboard`);
  const pages = [page];
  for (let index = 1; index < TABS; index += 1) {
    const tab = await context.newPage();
    await tab.goto(`/o/${done.org}/whiteboard`);
    pages.push(tab);
  }
  await expectLive(pages);
  for (const tab of pages) await expect(tab.getByTestId('whiteboard.empty')).toBeVisible();
  // one stream for the whole browser, held by one tab
  await expect.poll(() => open().length).toBe(1);
  const leader = open()[0]!;

  // an entry written in one tab reaches all twelve live (the eleven others through the relayed frames)
  await write(pages[TABS - 1]!, 'Shared stream entry');
  for (const tab of pages) {
    await expect(tab.getByTestId('whiteboard.item').filter({ hasText: 'Shared stream entry' })).toBeVisible();
  }
  expect(open()).toHaveLength(1);

  // the leader's tab closes: another tab opens the one stream, and the frames reach the eleven tabs left
  await leader.close();
  const left = pages.filter((tab) => tab !== leader);
  await expect.poll(() => open().length).toBe(1);
  const next = open()[0]!;
  expect(left).toContain(next);
  await expectLive(left);
  await write(left[0]!, 'After the hand-over');
  for (const tab of left) {
    await expect(tab.getByTestId('whiteboard.item').filter({ hasText: 'After the hand-over' })).toBeVisible();
  }
  expect(open()).toHaveLength(1);

  // the hub refuses the next leader's stream once (too many open streams): every tab says so, waits the
  // `Retry-After` and is live again by itself, still with one stream
  let refused = 0;
  await context.route(
    STREAM,
    (route) => {
      refused += 1;
      return route.fulfill({
        status: 429,
        headers: { 'content-type': 'application/json', 'retry-after': '4' },
        body: JSON.stringify({ error: 'rate_limited' }),
      });
    },
    { times: 1 },
  );
  await next.close();
  const rest = left.filter((tab) => tab !== next);
  for (const tab of rest) {
    await expect(tab.getByTestId('shell.connection.announce')).toContainText('Too many open windows or devices');
  }
  expect(refused).toBe(1);
  await expectLive(rest);
  await expect.poll(() => open().length).toBe(1);
  await write(rest[0]!, 'After the wait');
  for (const tab of rest) {
    await expect(tab.getByTestId('whiteboard.item').filter({ hasText: 'After the wait' })).toBeVisible();
  }
  expect(open()).toHaveLength(1);
});
