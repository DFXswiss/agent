// Notifications (06-web.md section 6.2, ADR-020) against the real hub with two browser contexts: an entry sent with
// "Notify participants" reaches the member live – badge on the bell, a toast in a polite live region that closes by
// itself after 6 s, a row in the center with the client-built text; a click marks it read and opens the board; an
// entry without the checkbox notifies nobody; "Mark all read" clears the badge; the center works at phone size.
import { devices, type Page } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { navigateInApp, type Team, team } from './helpers/whiteboard.ts';

/** Ada writes an org entry, optionally with the notification. */
async function write(page: Page, org: string, text: string, notify: boolean): Promise<void> {
  await navigateInApp(page, `/o/${org}/whiteboard`);
  await page.getByTestId('whiteboard.create').click();
  await page.getByTestId('whiteboard.editor.text').fill(text);
  if (notify) await page.getByTestId('whiteboard.editor.notify').check();
  await page.getByTestId('whiteboard.editor.save').click();
  await expect(page.getByTestId('whiteboard.item').filter({ hasText: text })).toBeVisible();
}

// the private organization of Ada Admin (`team`) is named after her (#334)
const ORG = 'Privat Ada Admin';
const ORG_TEXT = `New whiteboard entry in organization “${ORG}”`;

test('a notified entry reaches the member live: badge, toast, center, read @R-12.8', async ({
  page,
  baseURL,
  newContext,
}) => {
  const { org, bob }: Team = await team(page, newContext, baseURL!);
  await bob.page.getByTestId('bell.link').click();
  await expect(bob.page).toHaveURL(/\/notifications$/);
  await expect(bob.page.getByTestId('notifications.empty')).toBeVisible();
  await expect(bob.page.getByTestId('bell.badge')).toHaveCount(0);
  await expect(bob.page.getByTestId('bell.link')).toHaveAttribute('aria-label', 'Notifications');
  // without the checkbox nobody is notified
  await write(page, org, 'Quiet entry', false);
  // with it, Bob's browser shows badge, toast and row at once
  await write(page, org, 'Loud entry', true);
  await expect(bob.page.getByTestId('bell.badge')).toHaveText('1');
  await expect(bob.page.getByTestId('bell.link')).toHaveAttribute('aria-label', 'Notifications, 1 unread');
  await expect(bob.page.getByTestId('bell.toasts')).toHaveAttribute('aria-live', 'polite');
  await expect(bob.page.getByTestId('bell.toast.open')).toHaveText(ORG_TEXT);
  const row = bob.page.getByTestId('notifications.item');
  await expect(row).toHaveCount(1);
  await expect(row).toHaveAttribute('data-unread', 'true');
  await expect(row.getByTestId('notifications.text')).toHaveText(ORG_TEXT);
  // the time relative to now, as the design's lists show it (the exact time is its title)
  await expect(row.getByTestId('notifications.item.time')).not.toBeEmpty();
  // the toast closes by itself after 6 s
  await expect(bob.page.getByTestId('bell.toast')).toHaveCount(0, { timeout: 9_000 });
  // the author is not notified of her own entry: Ada's only notification is Bob's accepted invitation
  await expect(page.getByTestId('bell.badge')).toHaveText('1');
  await page.getByTestId('bell.link').click();
  await expect(page.getByTestId('notifications.item')).toHaveCount(1);
  await expect(page.getByTestId('notifications.item')).toHaveAttribute('data-kind', 'invite.accepted');
  await expect(page.getByTestId('notifications.text')).toHaveText(`Bob Member accepted the invitation to “${ORG}”`);
  await page.getByTestId('notifications.item').click();
  await expect(page).toHaveURL(new RegExp(`/o/${org}/members$`));
  // a click marks it read and opens the board
  await row.click();
  await expect(bob.page).toHaveURL(new RegExp(`/o/${org}/whiteboard$`));
  await expect(bob.page.getByTestId('whiteboard.item').filter({ hasText: 'Loud entry' })).toBeVisible();
  await expect(bob.page.getByTestId('bell.badge')).toHaveCount(0);
  await bob.page.getByTestId('bell.link').click();
  await expect(bob.page.getByTestId('notifications.item')).toHaveAttribute('data-unread', 'false');
  await expect(bob.page.getByTestId('notifications.mark-all')).toHaveCount(0);
  // the hub row is content-free and read
  const stored = (await bob.user.request('GET', '/v1/notifications')) as { notifications: Record<string, unknown>[] };
  expect(stored.notifications).toHaveLength(1);
  expect(stored.notifications[0]).toMatchObject({ kind: 'whiteboard.entry', org_id: org, wg_id: null });
  // where it leads is the hub's (rule E-58)
  expect(stored.notifications[0]!.target).toEqual({ kind: 'board', level: 'org', org });
  expect(stored.notifications[0]!.read_at).not.toBeNull();
  expect(JSON.stringify(stored)).not.toContain('Loud entry');
});

test('a toast opens its target; mark all read clears the badge @R-12.8', async ({ page, baseURL, newContext }) => {
  const { org, research, bob } = await team(page, newContext, baseURL!);
  // a workgroup entry with notify: the toast names the workgroup and opens its board
  await navigateInApp(page, `/o/${org}/w/${research}/whiteboard`);
  await page.getByTestId('whiteboard.create').click();
  await page.getByTestId('whiteboard.editor.text').fill('Research update');
  await page.getByTestId('whiteboard.editor.notify').check();
  await page.getByTestId('whiteboard.editor.save').click();
  await expect(bob.page.getByTestId('bell.toast.open')).toHaveText('New whiteboard entry in workgroup “Research”');
  await bob.page.getByTestId('bell.toast.open').click();
  await expect(bob.page).toHaveURL(new RegExp(`/o/${org}/w/${research}/whiteboard$`));
  await expect(bob.page.getByTestId('bell.badge')).toHaveCount(0);
  // two more; the close button dismisses a toast; mark all read
  await write(page, org, 'One', true);
  await expect(bob.page.getByTestId('bell.badge')).toHaveText('1');
  await bob.page.getByTestId('bell.toast.close').click();
  await expect(bob.page.getByTestId('bell.toast')).toHaveCount(0);
  await write(page, org, 'Two', true);
  await expect(bob.page.getByTestId('bell.badge')).toHaveText('2');
  await bob.page.getByTestId('bell.link').click();
  await expect(bob.page.getByTestId('notifications.item')).toHaveCount(3);
  await bob.page.getByTestId('notifications.mark-all').click();
  await expect(bob.page.getByTestId('bell.badge')).toHaveCount(0);
  await expect(bob.page.locator('[data-testid="notifications.item"][data-unread="true"]')).toHaveCount(0);
  // after a reload the hub's count is 0 as well
  await bob.page.reload();
  await bob.page.getByTestId('login.submit').click();
  await expect(bob.page.getByTestId('notifications.item')).toHaveCount(3);
  await expect(bob.page.getByTestId('bell.badge')).toHaveCount(0);
});

test.describe('on a phone', () => {
  const { defaultBrowserType: _browser, ...pixel7 } = devices['Pixel 7'];
  test.use(pixel7);

  test('bell, toast and center work at phone size @R-12.8', async ({ page, baseURL, newContext }) => {
    const { org, bob } = await team(page, () => newContext(pixel7), baseURL!);
    // the smallest screen of 06-web.md section 1.4, including the separate notice row below the action bar
    await bob.page.setViewportSize({ width: 360, height: 640 });
    // Read the fixed-height action bar and its separate notice row in one frame.
    const layout = () =>
      bob.page.evaluate(() => {
        const bar = document.querySelector('[data-testid="shell.header"]')!.getBoundingClientRect();
        const notices = document.querySelector('[data-testid="shell.header.notices"]')!.getBoundingClientRect();
        const toast = document.querySelector('[data-testid="bell.toast"]')?.getBoundingClientRect();
        return {
          barBottom: bar.bottom,
          noticeHeight: notices.height,
          noticeTop: notices.top,
          toast:
            toast === undefined
              ? null
              : { top: toast.top, right: toast.right, bottom: toast.bottom, left: toast.left, height: toast.height },
        };
      });
    // the empty live region adds no row below the 64 px action bar
    expect((await layout()).noticeHeight).toBe(0);
    await write(page, org, 'Phone ping', true);
    await expect(bob.page.getByTestId('bell.badge')).toHaveText('1');
    // the toast covers nothing: neither the header's controls nor the bottom navigation
    const toast = bob.page.getByTestId('bell.toast');
    // measured once the text is final (the names come in after the neutral fallback, the toast may change its height)
    await expect(bob.page.getByTestId('bell.toast.open')).toHaveText(ORG_TEXT);
    const shown = await layout();
    expect(shown.toast).not.toBeNull();
    expect(shown.noticeHeight).toBeGreaterThanOrEqual(shown.toast!.height);
    expect(shown.noticeTop).toBeGreaterThanOrEqual(shown.barBottom);
    expect(shown.noticeTop).toBeLessThanOrEqual(shown.barBottom + 1);
    expect(shown.toast!.top).toBeGreaterThanOrEqual(shown.barBottom);
    expect(shown.toast!.bottom).toBeLessThanOrEqual(640 / 2);
    // below md the design's header holds the organization switch and the account entry (the bottom bar's
    // Notifications replaces the bell there, the brand heads the sidebar from md)
    for (const id of ['org-switcher.current', 'shell.settings', 'shell.bottom']) {
      const other = (await bob.page.getByTestId(id).boundingBox())!;
      const apart =
        shown.toast!.right <= other.x ||
        other.x + other.width <= shown.toast!.left ||
        shown.toast!.bottom <= other.y ||
        other.y + other.height <= shown.toast!.top;
      expect(apart, `toast overlaps ${id}`).toBe(true);
    }
    await bob.page.getByTestId('bell.toast.close').click();
    await expect(toast).toHaveCount(0);
    // without a toast the separate notice row has no height again
    expect((await layout()).noticeHeight).toBe(0);
    await bob.page.getByTestId('shell.bottom.notifications').click();
    await expect(bob.page.getByTestId('notifications.item')).toHaveCount(1);
    expect(bob.page.viewportSize()!.width).toBeLessThan(500);
    // below md the bell's place is the bottom bar's Notifications (the design's shell): in view, current on the center,
    // and the header's bell is not shown
    const bottom = bob.page.getByTestId('shell.bottom.notifications');
    await expect(bottom).toBeInViewport();
    await expect(bottom).toHaveAttribute('aria-current', 'page');
    await expect(bob.page.getByTestId('bell.link')).toBeHidden();
  });
});
