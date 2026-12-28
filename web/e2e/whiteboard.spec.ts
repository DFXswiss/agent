// Whiteboards on the org and workgroup level (06-web.md section 6.1, KONZEPT section 12) against the real hub: the
// admin writes, edits and deletes on the org board, a member reads without controls and sees every change live in a
// second browser context, the workgroup boards follow wg write/read (a reader of "Research" gets no controls there,
// but writes the default workgroup's board), the history drawer lists all versions newest first, each with its line
// diff on demand (the toggle per version), and the hub stores only ciphertext. The entries and the versions are
// windowed lists (`whiteboard.list`, `whiteboard.history.list`) whose rows keep their test ids. The task level runs in `devices/whiteboard-task.spec.ts` (a task needs a device).
import { devices } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { uuid7 } from '../src/core/encoding/ids';
import { boardEvent, navigateInApp, team } from './helpers/whiteboard.ts';
import { openPage } from './helpers/nav.ts';

const item = (page: import('@playwright/test').Page, text: string) =>
  page.getByTestId('whiteboard.item').filter({ hasText: text });

test('the admin writes the org board; a member reads it live without controls @R-12.1 @R-12.3 @R-12.4 @R-12.5 @R-12.6 @R-12.7', async ({
  page,
  baseURL,
  newContext,
}) => {
  const { org, ada, bob } = await team(page, newContext, baseURL!);
  await openPage(page, 'whiteboard');
  await expect(page).toHaveURL(new RegExp(`/o/${org}/whiteboard$`));
  await expect(page.getByTestId('whiteboard.title')).toHaveText('Organization whiteboard');
  await expect(page.getByTestId('whiteboard.empty')).toBeVisible();
  await openPage(bob.page, 'whiteboard');
  await expect(bob.page.getByTestId('whiteboard.readonly')).toBeVisible();
  await expect(bob.page.getByTestId('whiteboard.create')).toHaveCount(0);
  // create in the inline "New entry" (no Cancel), with Markdown and a link
  await expect(page.getByTestId('whiteboard.create')).toHaveText('New entry');
  await expect(page.getByTestId('whiteboard.editor.cancel')).toHaveCount(0);
  await expect(page.getByTestId('whiteboard.editor.save')).toBeDisabled();
  await page
    .getByTestId('whiteboard.editor.text')
    .fill('# Release plan\nShip **Friday**\n[Docs](https://example.com/docs)');
  await page.getByTestId('whiteboard.editor.save').click();
  const adaEntry = item(page, 'Release plan');
  await expect(adaEntry.getByTestId('whiteboard.item.author')).toHaveText('Ada Admin');
  // the time relative to now, the exact time as its title
  await expect(adaEntry.getByTestId('whiteboard.item.time')).toHaveText(/now/);
  await expect(adaEntry.getByTestId('whiteboard.item.time')).toHaveAttribute('title', /\d{2}:\d{2}/);
  await expect(adaEntry.locator('strong')).toHaveText('Friday');
  await expect(adaEntry.locator('a')).toHaveAttribute('rel', 'noopener noreferrer nofollow');
  // the member's browser shows it live, without controls
  const bobEntry = item(bob.page, 'Release plan');
  await expect(bobEntry).toBeVisible();
  await bobEntry.getByTestId('whiteboard.note.more').click();
  await expect(bobEntry.getByTestId('whiteboard.item.history')).toBeVisible();
  await expect(bobEntry.getByTestId('whiteboard.item.edit')).toHaveCount(0);
  await expect(bobEntry.getByTestId('whiteboard.item.delete')).toHaveCount(0);
  // edit (the note's row menu): the text changes in both browsers and is marked as edited
  await adaEntry.getByTestId('whiteboard.note.more').click();
  await adaEntry.getByTestId('whiteboard.item.edit').click();
  await adaEntry
    .getByTestId('whiteboard.editor.text')
    .fill('# Release plan\nShip **Monday**\n[Docs](https://example.com/docs)');
  await adaEntry.getByTestId('whiteboard.editor.save').click();
  await expect(adaEntry.getByTestId('whiteboard.item.edited')).toHaveText('edited');
  await expect(bobEntry.locator('strong')).toHaveText('Monday');
  // history newest first, the line diff per version on demand, also for the reader
  await bobEntry.getByTestId('whiteboard.item.history').click();
  const history = bob.page.getByTestId('whiteboard.history');
  const versions = history.getByTestId('whiteboard.history.version');
  await expect(versions).toHaveCount(2);
  await expect(history.getByTestId('whiteboard.history.list')).toBeVisible();
  await expect(versions.nth(0).getByTestId('whiteboard.history.action')).toHaveText('Edited');
  await expect(versions.nth(1).getByTestId('whiteboard.history.action')).toHaveText('Created');
  await expect(versions.nth(0).getByTestId('whiteboard.history.author')).toHaveText('Ada Admin');
  // the dialog shows every version: no link to the page of the history
  await expect(history.getByTestId('whiteboard.history.overview.show-all')).toHaveCount(0);
  const toggle = versions.nth(0).getByTestId('whiteboard.history.diff.toggle');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(history.getByTestId('whiteboard.diff')).toHaveCount(0);
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(versions.nth(0).getByTestId('whiteboard.diff.stats')).toHaveText('+1 / −1 lines');
  await expect(versions.nth(0).locator('[data-op="del"]')).toHaveText('− Ship **Friday**');
  await expect(versions.nth(0).locator('[data-op="add"]')).toHaveText('+ Ship **Monday**');
  await toggle.click();
  await expect(history.getByTestId('whiteboard.diff')).toHaveCount(0);
  await bob.page.getByTestId('whiteboard.history.close').click();
  await expect(bob.page.getByTestId('whiteboard.history')).toHaveCount(0);
  // delete: confirmation, then a muted row in both browsers; the history stays
  await adaEntry.getByTestId('whiteboard.note.more').click();
  await adaEntry.getByTestId('whiteboard.item.delete').click();
  await adaEntry.getByTestId('whiteboard.item.delete.cancel').click();
  await adaEntry.getByTestId('whiteboard.note.more').click();
  await adaEntry.getByTestId('whiteboard.item.delete').click();
  await adaEntry.getByTestId('whiteboard.item.delete.confirm').click();
  const deleted = page.locator('[data-testid="whiteboard.item"][data-type="entry"]');
  await expect(deleted.getByTestId('whiteboard.item.deleted')).toBeVisible();
  await expect(deleted.getByTestId('whiteboard.item.edit')).toHaveCount(0);
  await expect(bob.page.getByTestId('whiteboard.item.deleted')).toBeVisible();
  await deleted.getByTestId('whiteboard.note.more').click();
  await expect(deleted.getByTestId('whiteboard.item.edit')).toHaveCount(0);
  await deleted.getByTestId('whiteboard.item.history').click();
  await expect(page.getByTestId('whiteboard.history.version')).toHaveCount(3);
  await expect(page.getByTestId('whiteboard.history.action')).toHaveText(['Deleted', 'Edited', 'Created']);
  await page.keyboard.press('Escape');
  // the hub holds only ciphertext of the board
  const stored = JSON.stringify(
    await ada.user.request('GET', `/v1/scopes/${org}/events?kinds=whiteboard.entry,whiteboard.edit`),
  );
  expect(stored).toContain('whiteboard.edit');
  expect(stored).not.toContain('Release plan');
  expect(stored).not.toContain('Monday');
  const rows = (await ada.user.request('GET', `/v1/whiteboards?org=${org}&level=org`)) as { entries: unknown[] };
  expect(rows.entries).toHaveLength(1);
  // the board read its rows as one page (nothing older to load)
  await expect(page.getByTestId('whiteboard.list.older')).toHaveCount(0);
});

test('workgroup boards follow wg write and read; no project level @R-12.1 @R-12.2 @R-12.3 @R-12.4', async ({
  page,
  baseURL,
  newContext,
}) => {
  const { org, research, ada, bob } = await team(page, newContext, baseURL!);
  await navigateInApp(page, `/o/${org}/whiteboard`);
  const levels = page.getByTestId('whiteboard.level');
  // organization, the default workgroup first, then Research – and nothing else (no project level)
  await expect(levels).toHaveText(['Organization', 'Privat Ada Admin', 'Research']);
  await levels.filter({ hasText: 'Research' }).click();
  await expect(page).toHaveURL(new RegExp(`/o/${org}/w/${research}/whiteboard$`));
  await expect(page.getByTestId('whiteboard.title')).toHaveText('Whiteboard of Research');
  await page.getByTestId('whiteboard.editor.text').fill('Research notes');
  await page.getByTestId('whiteboard.editor.save').click();
  await expect(item(page, 'Research notes')).toBeVisible();
  // Bob reads Research without controls ...
  await navigateInApp(bob.page, `/o/${org}/w/${research}/whiteboard`);
  await expect(item(bob.page, 'Research notes')).toBeVisible();
  await expect(bob.page.getByTestId('whiteboard.create')).toHaveCount(0);
  await expect(bob.page.getByTestId('whiteboard.item.edit')).toHaveCount(0);
  // ... and writes the default workgroup's board, where Ada sees it live
  await bob.page.getByTestId('whiteboard.level').filter({ hasText: 'Privat Ada Admin' }).click();
  await bob.page.getByTestId('whiteboard.editor.text').fill('Bob was here');
  await bob.page.getByTestId('whiteboard.editor.save').click();
  await item(bob.page, 'Bob was here').getByTestId('whiteboard.note.more').click();
  await expect(item(bob.page, 'Bob was here').getByTestId('whiteboard.item.edit')).toBeVisible();
  await page.getByTestId('whiteboard.level').filter({ hasText: 'Privat Ada Admin' }).click();
  await expect(item(page, 'Bob was here').getByTestId('whiteboard.item.author')).toHaveText('Bob Member');
  // the hub refuses Bob's direct write into Research and onto the org board (rights in the backend too)
  const log = await ada.user.log(org);
  for (const board of [
    { org, wg: research, task: null, level: 'workgroup' },
    { org, wg: null, task: null, level: 'org' },
  ]) {
    const event = await boardEvent(bob.user, log, board, 'whiteboard.entry', uuid7(), {
      level: board.level,
      text: 'x',
    });
    await expect(bob.user.request('POST', '/v1/events', { events: [{ event }] })).rejects.toThrow(
      /400 .*author_not_writer/,
    );
  }
  // a workgroup Bob cannot read is not found
  await navigateInApp(bob.page, `/o/${org}/w/0190f000-0000-7000-8000-00000000abcd/whiteboard`);
  await expect(bob.page.getByTestId('whiteboard.not-found')).toBeVisible();
  // an org Bob is not in is not found (ADR-2813): no board of it, and the address stays
  const foreign = '/o/0190f000-0000-7000-8000-00000000abcd/whiteboard';
  await navigateInApp(bob.page, foreign);
  await expect(bob.page.getByTestId('notfound.page')).toBeVisible();
  await expect(bob.page.getByTestId('whiteboard.title')).toHaveCount(0);
  await expect(bob.page.getByTestId('whiteboard.create')).toHaveCount(0);
  await expect(bob.page).toHaveURL(`${baseURL!}${foreign}`);
});

test.describe('on a phone', () => {
  // Pixel 7 without `defaultBrowserType` (a describe group cannot switch the browser; it is Chromium anyway)
  const { defaultBrowserType: _browser, ...pixel7 } = devices['Pixel 7'];
  test.use(pixel7);

  test('the board and its history work at phone size @R-12.1', async ({ page, baseURL, newContext }) => {
    const { org } = await team(page, newContext, baseURL!);
    await navigateInApp(page, `/o/${org}/whiteboard`);
    await page.getByTestId('whiteboard.editor.text').fill('Phone entry');
    await page.getByTestId('whiteboard.editor.save').click();
    await item(page, 'Phone entry').getByTestId('whiteboard.note.more').click();
    await item(page, 'Phone entry').getByTestId('whiteboard.item.history').click();
    await expect(page.getByTestId('whiteboard.history.version')).toHaveCount(1);
    const width = await page.getByTestId('whiteboard.history').evaluate((box) => box.getBoundingClientRect().width);
    expect(width).toBeLessThanOrEqual(page.viewportSize()!.width);
    expect(page.viewportSize()!.width).toBeLessThan(500);
    await page.getByTestId('whiteboard.history.close').click();
  });
});
