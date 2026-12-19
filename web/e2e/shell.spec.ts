// The app shell (06-web.md sections 2.4, 2.6, 12.1, 12.5, 12.6): header and sign-in link, guarded routes, the
// connection banner (offline, reconnecting), the "Sign in again" prompt after `session_expired`, mobile layout, the
// icon rail of the main navigation from `md` to `lg` and the full sidebar from `lg`.
import { devices } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { appendPlatform } from './helpers/platform.ts';
import { PageUser } from './helpers/user.ts';

test('anonymous visitors are sent to the sign-in page, and see the sign-in link on the other pages', async ({
  page,
}) => {
  await page.goto('/app');
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByTestId('login.submit')).toBeVisible();
  // the sign-in page signs in with its own button: no sign-in link in its header
  await expect(page.getByTestId('shell.brand')).toBeVisible();
  await expect(page.getByTestId('shell.signin')).toHaveCount(0);
  await expect(page.getByTestId('shell.settings')).toHaveCount(0);
  await page.goto('/o/0190f000-0000-7000-8000-000000000000/w/x');
  await expect(page).toHaveURL(/\/login\?next=%2Fo%2F0190f000-0000-7000-8000-000000000000%2Fw%2Fx$/);
  await expect(page.getByTestId('shell.signin')).toHaveCount(0);
  await page.goto('/nowhere');
  await expect(page.getByTestId('notfound.title')).toBeVisible();
  await expect(page.getByTestId('shell.header')).toBeVisible();
  await expect(page.getByTestId('shell.signin')).toBeVisible();
});

test('the sign-in page fits phone and desktop, and offers recovery only after a failed sign-in', async ({ page }) => {
  await page.goto('/login');
  for (const width of [360, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(page.getByTestId('login.submit')).toBeEnabled();
    await expect(page.getByRole('checkbox')).toHaveCount(0);
    await expect(page.getByTestId('login.recover')).toHaveCount(0);
    await expect(page.getByTestId('shell.signin')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    // heading, instruction and button, in that order, with nothing (no empty box) after the button
    expect(
      await page
        .getByTestId('login.page')
        .evaluate((main) =>
          [...main.children].map((child) => child.tagName + (child.getAttribute('data-testid') ?? '')),
        ),
    ).toEqual(['H1', 'P', 'BUTTONlogin.submit']);
  }
  await page.setViewportSize({ width: 360, height: 800 });
  // a dismissed passkey dialog: the error and "Recover your account", reachable by keyboard
  await page.evaluate(() => {
    const credentials = navigator.credentials;
    const original = credentials.get;
    credentials.get = () => {
      credentials.get = original;
      return Promise.reject(new DOMException('cancelled', 'NotAllowedError'));
    };
  });
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('login.error')).toHaveText('Sign-in was cancelled – try again.');
  const link = page.getByRole('link', { name: 'Recover your account' });
  await expect(link).toBeVisible();
  expect((await link.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await link.focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/\/recover$/);
  await expect(page.getByTestId('recover.page')).toBeVisible();
  // a fresh sign-in page shows no recovery again
  await page.goto('/login');
  await expect(page.getByTestId('login.submit')).toBeEnabled();
  await expect(page.getByTestId('login.recover')).toHaveCount(0);
});

test('the connection banner shows offline and reconnecting', async ({ page, context, baseURL }) => {
  await addAuthenticator(page);
  // a stream that ends at once: the channel reconnects with backoff
  await page.route('**/v1/stream**', (route) =>
    route.fulfill({ status: 200, headers: { 'content-type': 'text/event-stream' }, body: ': hi\n\n' }),
  );
  await onboard(page, { origin: baseURL! });
  // the state stands in the account menu, under the person; the account button describes a state that is not Live
  await expect(page.getByTestId('shell.settings')).toHaveAccessibleDescription('Connection lost, reconnecting');
  await page.getByTestId('shell.settings').click();
  await expect(page.getByTestId('shell.connection.reconnecting')).toBeVisible();
  await context.setOffline(true);
  await expect(page.getByTestId('shell.connection.offline')).toHaveText('Offline');
  await context.setOffline(false);
  await expect(page.getByTestId('shell.connection.offline')).toHaveCount(0);
});

test('an expired session offers to sign in again without leaving the page', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  await page.getByTestId('shell.subnav.settings-preferences').click();
  await page.route('**/v1/me/settings', (route) => route.fulfill({ status: 401, json: { error: 'session_expired' } }), {
    times: 1,
  });
  await page.getByTestId('settings.language.select').selectOption('de');
  await expect(page.getByTestId('shell.renew.text')).toHaveText('Your session has ended.');
  // the first attempt is cancelled in the passkey dialog
  await page.evaluate(() => {
    const credentials = navigator.credentials;
    const original = credentials.get.bind(credentials);
    credentials.get = () => {
      credentials.get = original;
      return Promise.reject(new DOMException('cancelled', 'NotAllowedError'));
    };
  });
  await page.getByTestId('shell.renew.submit').click();
  await expect(page.getByTestId('shell.renew.message')).toHaveText('Sign-in was cancelled – try again.');
  await page.getByTestId('shell.renew.submit').click();
  await expect(page.getByTestId('shell.renew')).toHaveCount(0);
  await expect(page.getByTestId('settings.page')).toBeVisible();
  await page.getByTestId('settings.language.select').selectOption('de');
  await expect(page.getByTestId('settings.language.saved')).toBeVisible();
});

// Pixel 7 without `defaultBrowserType` (a describe group cannot switch the browser; it is Chromium anyway)
const { defaultBrowserType: _browser, ...pixel7 } = devices['Pixel 7'];

test('an org whose log does not extend the pinned head is blocked with its evidence', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  await page.reload();
  await expect(page.getByTestId('login.page')).toBeVisible();
  // another head pinned at seq 0: the served log no longer extends it (L9, log_rollback)
  await page.evaluate(
    (org) =>
      new Promise<void>((resolve, reject) => {
        const open = indexedDB.open('agent-platform');
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
          const store = open.result.transaction('heads', 'readwrite').objectStore('heads');
          const read = store.get(org);
          read.onsuccess = () => {
            const write = store.put({ ...read.result, head: { seq: 0, hash: 'forged' } }, org);
            write.onsuccess = () => {
              open.result.close();
              resolve();
            };
          };
        };
      }),
    done.org,
  );
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('shell.blocked')).toBeVisible();
  await expect(page.getByTestId('shell.blocked.code')).toHaveText('Error code: log_rollback');
  await expect(page.getByTestId('shell.blocked.evidence')).toContainText('stored head 0:forged');
});

test('a browser that refuses localStorage still works, without the remembered preferences', async ({
  page,
  baseURL,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'localStorage', {
      get() {
        throw new DOMException('denied', 'SecurityError');
      },
    });
  });
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL!, code: false });
  await expect(page.getByTestId('shell.layout')).toBeVisible();
});

test.describe('on a phone', () => {
  test.use(pixel7);

  test('the whole onboarding works on a small screen', async ({ page, baseURL }) => {
    await addAuthenticator(page);
    await onboard(page, { origin: baseURL! });
    await expect(page.getByTestId('shell.header')).toBeVisible();
  });
});

test('the header actions of a platform member fit the fixed bar at 360 and 375 px', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, done.recoveryCode);
  await appendPlatform(baseURL!, [
    { type: 'role_grant', subject: user.userId, role: 'operator' },
    { type: 'role_grant', subject: user.userId, role: 'inviter' },
  ]);
  await page.reload();
  await page.getByTestId('login.submit').click();
  // The credit badge needs operator-activated hub billing, which this e2e hub does not offer.
  for (const id of ['org-switcher.current', 'bell.link', 'shell.settings'])
    await expect(page.getByTestId(id)).toBeVisible();
  // below md the design's header holds the organization switch and the account entry: the bottom bar's Notifications
  // replaces the bell, and the brand heads the sidebar from md
  const actionIds = ['org-switcher.current', 'shell.settings'];
  for (const width of [360, 375]) {
    await page.setViewportSize({ width, height: 720 });
    const bar = await page.getByTestId('shell.header').boundingBox();
    expect(bar).not.toBeNull();
    await expect(page.getByTestId('bell.link')).toBeHidden();
    await expect(page.getByTestId('shell.brand')).toBeHidden();
    for (const id of actionIds) {
      const box = await page.getByTestId(id).boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(bar!.x);
      expect(box!.x + box!.width).toBeLessThanOrEqual(width);
      expect(box!.y).toBeGreaterThanOrEqual(bar!.y);
      expect(box!.y + box!.height).toBeLessThanOrEqual(bar!.y + bar!.height);
      expect(box!.width).toBeGreaterThanOrEqual(44);
      expect(box!.height).toBeGreaterThanOrEqual(44);
    }
  }
  await expect(page.getByTestId('shell.nav.platform')).toHaveAttribute('href', '/platform/fleet');
  await page.getByTestId('shell.bottom.more').click();
  await expect(page.getByTestId('shell.more.platform')).toHaveAttribute('href', '/platform/fleet');
  await page.getByTestId('shell.more.close').click();
});

test('the main navigation is an icon rail from md to lg that never wraps, and the full sidebar from lg', async ({
  page,
  baseURL,
}) => {
  await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, done.recoveryCode);
  // the platform roles show every item of the top level, Platform included
  await appendPlatform(baseURL!, [
    { type: 'role_grant', subject: user.userId, role: 'operator' },
    { type: 'role_grant', subject: user.userId, role: 'inviter' },
  ]);
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('shell.nav.platform')).toBeAttached();
  await navigateInApp(page, (await page.getByTestId('shell.nav.work').getAttribute('href'))!);
  await expect(page.getByTestId('shell.nav.work')).toHaveAttribute('aria-current', 'page');
  const nav = page.getByTestId('shell.nav');
  // the design's sidebar that holds the brand, the navigation and the person (its right border included)
  const column = page.getByTestId('shell.sidebar');
  const links = nav.getByRole('list').first().getByRole('link');
  const boxes = async () => {
    const found = [];
    for (const link of await links.all()) found.push((await link.boundingBox())!);
    return found;
  };
  for (const width of [861, 960, 1100]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByTestId('shell.bottom')).toBeHidden();
    const rail = (await column.boundingBox())!;
    const header = (await page.getByTestId('shell.header').boundingBox())!;
    const main = (await page.locator('#content').boundingBox())!;
    // the design's 72 px rail at the left over the whole height, the 64 px header and the content beside it
    expect(rail.x).toBe(0);
    expect(rail.width).toBe(72);
    expect(rail.y).toBe(0);
    expect(header.x).toBe(rail.x + rail.width);
    expect(header.height).toBe(64);
    expect(main.x).toBeGreaterThanOrEqual(rail.x + rail.width);
    // one column, one entry per row, never a second row of entries next to the first: every link has the same x and
    // stands below the one before it, each a row of the design's 36 px (wider than 44 px) with the label as its tooltip
    const all = await boxes();
    expect(all.length).toBeGreaterThanOrEqual(8);
    for (const [index, box] of all.entries()) {
      expect(box.x).toBe(all[0]!.x);
      expect(box.x + box.width).toBeLessThanOrEqual(rail.x + rail.width);
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(36);
      if (index > 0) expect(box.y).toBeGreaterThanOrEqual(all[index - 1]!.y + all[index - 1]!.height);
    }
    // the name of every entry is exactly its label, which is also its tooltip; without a badge it has no description
    for (const link of await links.all()) {
      const title = (await link.getAttribute('title'))!;
      expect(title.length).toBeGreaterThan(0);
      await expect(link).toHaveAccessibleName(title);
    }
    await expect(page.getByTestId('shell.nav.work')).toHaveAttribute('title', 'Tasks');
    await expect(page.getByTestId('shell.nav.work')).toHaveAccessibleDescription('');
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  const sidebar = (await column.boundingBox())!;
  expect(sidebar.x).toBe(0);
  expect(sidebar.width).toBe(240);
  await expect(page.getByTestId('shell.nav.work.label')).toBeVisible();
  const label = (await page.getByTestId('shell.nav.work.label').boundingBox())!;
  expect(label.width).toBeGreaterThan(20);
  const all = await boxes();
  for (const box of all) expect(box.x).toBe(all[0]!.x);
});
