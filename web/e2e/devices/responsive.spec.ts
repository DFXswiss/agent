// Every signed-in route of 06-web.md section 2.4 (and every task and session tab) with content from the device double,
// on the desktop and both phone projects (06-web.md section 12, WEB-13): no horizontal scrolling at 360 px, touch
// targets ≥ 44 × 44 px (the approved shell's desktop links, workgroup rows, org line and band tools are the template
// sizes and are excluded), no serious or critical axe-core violation, no CSP violation (fixture). The anonymous routes and
// the error pages are swept by `e2e/responsive.spec.ts`.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { childSession, sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { navigateInApp } from '../helpers/whiteboard.ts';

const LONG_OUTPUT =
  '# A long answer\n\nA line with a very long word: ' +
  'Donaudampfschifffahrtsgesellschaftskapitänswitwenrentenversicherungsanstalt'.repeat(2) +
  ' and a link to [the documentation](https://example.com/a/very/long/path/that/does/not/wrap/easily/at/all).\n\n' +
  '```\n' +
  'const x = "a code block with a long line that must scroll inside its own box and not the page";\n' +
  '```\n\n| Column one | Column two | Column three |\n|---|---|---|\n| a | b | c |';

/** Opens `path` in the app and waits for `ready` (false if it does not appear); then a short pause for late content
 *  (live channel, lazy chunks). */
async function open(page: Page, path: string, ready: string): Promise<boolean> {
  await navigateInApp(page, path);
  const shown = await page
    .getByTestId(ready)
    .first()
    .waitFor({ timeout: 10_000 })
    .then(() => true)
    .catch(() => false);
  await page.waitForTimeout(300);
  return shown;
}

/** Measures the title inset from its page frame after the real route has rendered. */
async function expectTitleInset(page: Page, testId: string, top: number, inline: number): Promise<void> {
  const frame = page.getByTestId(testId);
  const title = frame.getByRole('heading', { level: 1 });
  await expect(title).toBeVisible();
  const inset = await title.evaluate((heading, id) => {
    const pageFrame = heading.closest(`[data-testid="${id}"]`);
    if (pageFrame === null) return null;
    const frameBox = pageFrame.getBoundingClientRect();
    const titleBox = heading.getBoundingClientRect();
    return { top: titleBox.y - frameBox.y, inline: titleBox.x - frameBox.x };
  }, testId);
  expect(inset).not.toBeNull();
  expect(inset!.top).toBe(top);
  expect(inset!.inline).toBe(inline);
}

test('page titles keep their responsive inset and align with the desktop Start content', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const desktop = page.viewportSize()!.width >= 1024;

  await expectTitleInset(page, 'home.screen', 24, desktop ? 40 : 16);
  const title = page.getByTestId('home.head').getByRole('heading', { level: 1 });
  if (desktop) {
    const sidebar = page.getByTestId('shell.sidebar');
    await expect(sidebar).toBeVisible();
    await expect
      .poll(async () => {
        const [sidebarBox, titleBox] = await Promise.all([sidebar.boundingBox(), title.boundingBox()]);
        return sidebarBox && titleBox ? titleBox.x - (sidebarBox.x + sidebarBox.width) : null;
      })
      .toBe(40);
  }
  const titleBox = (await title.boundingBox())!;
  const contentBox = (await page.getByTestId('attention.compose').boundingBox())!;
  expect(contentBox.x).toBe(titleBox.x);

  const width = page.viewportSize()!.width;
  const taskTop = width >= 861 ? 24 : 16;
  const taskInline = width >= 1101 ? 32 : width >= 861 ? 24 : 16;
  await navigateInApp(page, `/o/${user.org}/tasks`);
  await expectTitleInset(page, 'tasks.overview', taskTop, taskInline);
  await navigateInApp(page, `/o/${user.org}/tasks?situation=mine`);
  await expect(page.getByTestId('tasks.filter.situation')).toHaveValue('mine');
  await expectTitleInset(page, 'tasks.overview', taskTop, taskInline);

  const pages: readonly [string, string, number, number][] = [
    [`/o/${user.org}/members`, 'members.screen', desktop ? 24 : 16, 16],
    ['/subscriptions', 'subscriptions.page', desktop ? 24 : 16, 16],
    ['/settings', 'settings.page', 24, 24],
  ];
  for (const [path, testId, top, inline] of pages) {
    await navigateInApp(page, path);
    await expectTitleInset(page, testId, top, inline);
  }
});

test('the signed-in shell owns one 64 px white desktop band at the 861 px boundary', async ({ page, baseURL }) => {
  await page.setViewportSize({ width: 861, height: 800 });
  await freshUser(page, baseURL!);
  const sidebar = page.getByTestId('shell.sidebar');
  const brand = sidebar.locator('.dw-brand');
  const band = page.getByTestId('shell.desktop-band');
  const [sidebarBox, brandBox, bandBox] = await Promise.all([
    sidebar.boundingBox(),
    brand.boundingBox(),
    band.boundingBox(),
  ]);
  expect(sidebarBox).not.toBeNull();
  expect(brandBox).toMatchObject({ y: 0, height: 64 });
  expect(bandBox).toMatchObject({ x: sidebarBox!.width, y: 0, height: 64 });
  expect(bandBox!.x + bandBox!.width).toBe(861);
  await expect(brand).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await expect(band).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await expect(brand).toHaveCSS('border-right-width', '0px');
  await expect(band).toHaveCSS('border-right-width', '0px');
  const homeBox = (await page.getByTestId('home.screen').boundingBox())!;
  const initialScroll = await page.evaluate(() => window.scrollY);
  expect(homeBox.y + initialScroll).toBeGreaterThanOrEqual(64);
  await expect(page.getByTestId('shell.header')).toHaveCount(0);

  const maxScroll = await page.evaluate(() => document.documentElement.scrollHeight - window.innerHeight);
  expect(maxScroll).toBeGreaterThan(0);
  await page.evaluate(() => window.scrollTo(0, Math.min(256, document.documentElement.scrollHeight - innerHeight)));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  const [scrolledBrandBox, scrolledBandBox] = await Promise.all([brand.boundingBox(), band.boundingBox()]);
  expect(scrolledBrandBox).toMatchObject({ y: 0, height: 64 });
  expect(scrolledBandBox).toMatchObject({ x: sidebarBox!.width, y: 0, height: 64 });
  expect(scrolledBandBox!.x + scrolledBandBox!.width).toBe(861);

  await page.setViewportSize({ width: 860, height: 800 });
  await expect(page.getByTestId('shell.desktop-band')).toHaveCount(0);
  await expect(page.getByTestId('shell.sidebar')).toHaveCount(0);
  await expect(page.getByTestId('shell.header')).toBeVisible();
});

test('approved task rows fit the narrow desktop split list without overlap', async ({ page, baseURL }) => {
  await page.setViewportSize({ width: 1024, height: 800 });
  const user = await freshUser(page, baseURL!);
  const title = 'Check the German release notes';
  const task = await sendPrompt(page, title);
  await navigateInApp(page, `/o/${user.org}/tasks`);

  const row = page.getByTestId('tasks.row').filter({ hasText: title }).first();
  const layout = row.locator('.dw-task-row');
  await expect(row.getByTestId('tasks.row.title')).toHaveText(title);

  for (const width of [1024, 1180, 1181, 1360, 1361, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(layout).toBeVisible();
    const workgroup = row.getByTestId('tasks.row.wg');
    if (width <= 1360) await expect(workgroup).toBeHidden();
    else await expect(workgroup).toBeVisible();
    const measured = await layout.evaluate((element) => {
      const bounds = element.getBoundingClientRect();
      const children = [...element.children]
        .map((child, index) => {
          const box = child.getBoundingClientRect();
          return { index, left: box.left, right: box.right, top: box.top, bottom: box.bottom };
        })
        .filter((child) => child.right > child.left && child.bottom > child.top);
      const overlaps: [number, number][] = [];
      for (let left = 0; left < children.length; left += 1) {
        for (let right = left + 1; right < children.length; right += 1) {
          const a = children[left]!;
          const b = children[right]!;
          if (
            Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 &&
            Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5
          ) {
            overlaps.push([a.index, b.index]);
          }
        }
      }
      return {
        clientWidth: element.clientWidth,
        scrollWidth: element.scrollWidth,
        outside: children.filter((child) => child.left < bounds.left - 0.5 || child.right > bounds.right + 0.5),
        overlaps,
      };
    });
    expect(measured.scrollWidth, `${width}px task row scroll width`).toBeLessThanOrEqual(measured.clientWidth);
    expect(measured.outside, `${width}px task row children outside the row`).toEqual([]);
    expect(measured.overlaps, `${width}px task row child overlaps`).toEqual([]);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
      `${width}px document scroll width`,
    ).toBeLessThanOrEqual(width);
    await row.getByTestId('tasks.row.title').click();
    const open = page.getByTestId('tasks.preview.open');
    await expect(open).toBeVisible();
    await expect(open).toHaveAttribute('href', `/o/${user.org}/t/${task}?tab=details`);
  }
});

test('tablet navigation opens the real Settings route without desktop or phone navigation', async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  await freshUser(page, baseURL!);

  const nav = page.getByTestId('shell.nav');
  const settings = page.getByTestId('shell.header').getByTestId('shell.settings');
  await expect(nav).toBeVisible();
  await expect(nav.getByTestId('shell.settings')).toHaveCount(0);
  await expect(nav.getByTestId('shell.nav.settings')).toHaveCount(0);
  await expect(page.getByTestId('shell.sidebar')).toHaveCount(0);
  await expect(page.getByTestId('shell.bottom')).toHaveCount(0);
  await expect(page.getByTestId('shell.settings')).toHaveCount(1);
  await expect(settings).toHaveAttribute('href', '/settings');

  await settings.click();

  await expect(page).toHaveURL(new URL('/settings', baseURL!).toString());
  await expect(page.getByTestId('settings.page')).toBeVisible();
  await expect(settings).toHaveAttribute('aria-current', 'page');
  await expect(settings).toHaveCSS('border-radius', '8px');
});

test('every signed-in route passes the layout, touch-target and accessibility checks', async ({ page, baseURL }) => {
  test.setTimeout(300_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
  const me = (await api.request('GET', '/v1/me')) as { orgs: { org_id: string; default_wg: string }[] };
  const wg = me.orgs.find((org) => org.org_id === user.org)!.default_wg;
  const task = await sendPrompt(page, 'Check every screen on a phone');
  const session = (await mainSession(task)).session_id;
  await walk(session, [...START_STEPS, 'working'], { intervalMs: 20 });
  await expect(page.getByTestId('countdown.summary')).toBeVisible();
  await sessionEvents(session, [
    { kind: 'session.output', body: { message_id: 'm1', role: 'assistant', turn: 1, text: LONG_OUTPUT } },
    {
      kind: 'session.tool',
      body: {
        tool_use_id: 't1',
        name: 'Read',
        input_summary: 'src/a/very/long/path/to/some/module/with/a/long/name/component.tsx',
        input: '{"file_path":"src/app.py"}',
        result_summary: 'print("hi")',
        is_error: false,
        duration_ms: 1200,
      },
    },
    {
      kind: 'session.file',
      body: { path: 'src/app.py', op: 'edit', sha256: 'a'.repeat(64), size: 12, patch: `-old\n+${'new '.repeat(40)}` },
    },
    { kind: 'session.hook', body: { event: 'PreToolUse', tool: 'Bash', decision: 'deny', reason: 'network' } },
  ]);
  await childSession(session);
  const routes: [string, string][] = [
    [`/o/${user.org}`, 'home.screen'],
    [`/o/${user.org}/w/${wg}`, 'tasks.screen'],
    // the plain link opens the task itself, its tab "Details" (ADR-105 addendum of 2026-12-02); then "Claude Code"
    // (KONZEPT E-43, E-46: the text protocol) and the chat
    [`/o/${user.org}/t/${task}`, 'task.details.summary'],
    [`/o/${user.org}/t/${task}?tab=terminal`, 'task.terminal.protocol'],
    [`/o/${user.org}/t/${task}?tab=chat`, 'chat.item'],
    [`/o/${user.org}/t/${task}?tab=sessions`, 'task.screen'],
    [`/o/${user.org}/t/${task}?tab=operations`, 'task.screen'],
    [`/o/${user.org}/t/${task}?tab=whiteboard`, 'task.screen'],
    [`/o/${user.org}/t/${task}?tab=audit`, 'task.screen'],
    [`/o/${user.org}/s/${session}`, 'chat.item'],
    [`/o/${user.org}/s/${session}?tab=children`, 'session.screen'],
    [`/o/${user.org}/whiteboard`, 'whiteboard.screen'],
    [`/o/${user.org}/w/${wg}/whiteboard`, 'whiteboard.screen'],
    [`/o/${user.org}/members`, 'members.screen'],
    [`/o/${user.org}/workgroups`, 'workgroups.screen'],
    [`/o/${user.org}/w/${wg}/settings`, 'wg-settings.screen'],
    [`/o/${user.org}/devices`, 'devices.screen'],
    [`/o/${user.org}/monitoring`, 'monitoring.screen'],
    [`/o/${user.org}/audit`, 'audit.screen'],
    ['/notifications', 'notifications.screen'],
    ['/settings', 'settings.page'],
    ['/subscriptions', 'subscriptions.page'],
    ['/subscriptions/usage', 'subusage.section'],
    ['/platform/invites', 'platform-invites.forbidden'],
    ['/security', 'security.screen'],
    [`/o/${user.org}/no/such/screen`, 'notfound.page'],
  ];
  const problems: Record<string, string[]> = {};
  for (const [path, ready] of routes) {
    const found = (await open(page, path, ready)) ? await layoutProblems(page) : [`${ready} not shown`];
    if (found.length > 0) problems[path.replaceAll(user.org, ':org').replaceAll(wg, ':wg')] = found;
  }
  // dialogs and sheets: the member invitation, and on phones the "More" sheet of the bottom navigation
  await open(page, `/o/${user.org}/members`, 'members.screen');
  await page.getByTestId('members.invite.open').click();
  const invite = await layoutProblems(page);
  if (invite.length > 0) problems['members invite dialog'] = invite;
  await page.keyboard.press('Escape');
  if (page.viewportSize()!.width < 768) {
    await expect(page.getByTestId('shell.bottom').getByRole('link', { name: 'Orchestrator' })).toHaveAttribute(
      'href',
      '/orchestrator',
    );
    await page.getByTestId('shell.bottom.more').click();
    const sheet = page.getByTestId('shell.more');
    await expect(sheet).toBeVisible();
    const monitoring = sheet.getByRole('link', { name: 'Monitoring' });
    await expect(monitoring).toBeVisible();
    await expect(monitoring).toHaveAttribute('href', `/o/${user.org}/monitoring`);
    const more = await layoutProblems(page);
    if (more.length > 0) problems['more sheet'] = more;
  }
  expect(problems).toEqual({});
});
