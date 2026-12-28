// The memory and CPU timeline of a check in the task's tab CI (ADR-3670, ADR-3757, 06-web.md section 12.1) against the
// real hub: at every width the timeline opens in a row of its own right below the check's row, one cell over every
// column, so each of its three charts fills the width of the table and never shares a line with a cell - at 735 px
// (the card table, each chart the drawing across its card) and at 861 and 1280 px (the table, uPlot). In English and
// in German, without sideways scrolling of the page (C12), also when the window narrows from 1280 to 861 px with the
// timeline open.
// The check is a `ci.check` event of the task's session device (ADR-691), the timeline a row of `hub.job_memory`.
import type { Locator } from '@playwright/test';
import { uuid7 } from '../../src/core/encoding/ids';
import { expect, test } from '../fixtures/test.ts';
import { expectFrameSpansItsPlace, expectSpansItsCard } from '../helpers/charts.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { seedJobMemory } from '../helpers/job-memory.ts';
import { horizontalOverflow, settled } from '../helpers/layout-checks.ts';
import { navigateInApp } from '../helpers/navigate.ts';
import { sessionEvents } from '../helpers/sessions.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

const JOB = 'j-0123456789ab';
const RUN = 'tr-0123456789ab';
/** The charts of an open timeline (`JobCharts` of `JobMemoryPanel.tsx`), by their `data-chart`. */
const CHARTS = ['job-memory', 'job-pressure', 'job-cpu'] as const;

/** One ended check of a pull request head with its job, as the CI area of the device writes it. */
function check(name: string, ended: Date) {
  const at = ended.toISOString();
  return {
    repo: 'example-org/example-repo',
    number: 7,
    sha: 'a'.repeat(40),
    check: name,
    state: 'passed',
    reason: null,
    check_id: 'ck-0123456789ab',
    job_id: JOB,
    queued_at: at,
    started_at: at,
    ended_at: at,
    duration_ms: 148_000,
    exit_code: 0,
    summary: { passed: 15, failed: 0, skipped: 1, errors: null },
    log: null,
    tail: null,
  };
}

/** The row below `row` spans the content of the whole table: it follows the row directly, and its one cell is as wide
 *  as the table less the row's inset (below `md` the card table's 16 px left and right). */
async function expectSpansTheTable(row: Locator, below: Locator): Promise<void> {
  expect(await row.evaluate((node) => node.nextElementSibling?.getAttribute('data-testid') ?? null)).toBe(
    'ci.checks.below',
  );
  await expect(async () => {
    const found = await below.evaluate((node) => {
      const table = node.closest('table')!.getBoundingClientRect();
      const style = getComputedStyle(node);
      const cell = node.querySelector(':scope > td')!.getBoundingClientRect();
      const inset = getComputedStyle(node).display === 'table-row' ? 0 : parseFloat(style.paddingLeft);
      return { table: [table.left + inset, table.right - inset], cell: [cell.left, cell.right] };
    });
    expect(Math.abs(found.cell[0]! - found.table[0]!)).toBeLessThanOrEqual(1);
    expect(Math.abs(found.cell[1]! - found.table[1]!)).toBeLessThanOrEqual(1);
  }).toPass();
}

test('the timeline of a check opens below its row across the table at every width, in English and German', async ({
  page,
  baseURL,
}) => {
  test.skip(test.info().project.name !== 'devices', 'the test sets the viewport itself');
  test.setTimeout(120_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Run the checks of the pull request');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  seedJobMemory(user.org, main.session_id, JOB, RUN);
  await sessionEvents(main.session_id, [
    { kind: 'ci.check', ref: uuid7(), body: check('web-build-lint-and-types', new Date(Date.now() - 60_000)) },
  ]);
  const path = `/o/${user.org}/t/${task}?tab=ci`;
  for (const language of ['en', 'de'] as const) {
    await page.setViewportSize({ width: 1280, height: 900 });
    if (language === 'de') {
      await navigateInApp(page, '/settings/preferences');
      await page.getByTestId('settings.language.select').selectOption('de');
      await expect(page.getByTestId('settings.language.saved')).toHaveText('Gespeichert');
    }
    await navigateInApp(page, path);
    const row = page.getByTestId('ci.check').first();
    await expect(row).toHaveAttribute('data-state', 'passed');
    // the button is a lazy chunk; the timeline is read when it opens, in the row below the check's row
    await row.getByTestId('job.memory.open').click();
    const below = page.getByTestId('ci.checks.below');
    const panel = below.getByTestId('job.memory');
    await expect(panel).toHaveAttribute('data-status', 'ready');
    await expect(row.getByTestId('job.memory')).toHaveCount(0);
    const chart = (name: string) => panel.locator(`[data-testid="monitoring.chart"][data-chart="${name}"]`);
    await expect(panel.getByTestId('monitoring.chart')).toHaveCount(CHARTS.length);
    // the table of the wide layout: uPlot (a lazy chunk) draws the three charts of the timeline across the row below;
    // the open timeline stays open while the width changes (the table switches by CSS only)
    for (const width of [861, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await settled(page);
      await expectSpansTheTable(row, below);
      for (const name of CHARTS) {
        await expect(chart(name).locator('[data-testid="monitoring.chart.canvas"] canvas')).toHaveCount(1);
        await expectFrameSpansItsPlace(chart(name));
      }
      expect(await horizontalOverflow(page), `${language} at ${width} px`).toBeNull();
    }
    // narrowing with the timeline open (Review 1 pass 3 of #3758): uPlot drew at 1280 px, and its canvas must not hold
    // the cell at that width; each chart follows its row, and the page does not scroll sideways
    await page.setViewportSize({ width: 861, height: 900 });
    await settled(page);
    await expect(async () => {
      const found = await below.evaluate((node) => {
        const cell = node.querySelector(':scope > td')!;
        const style = getComputedStyle(cell);
        const inner =
          cell.getBoundingClientRect().width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const charts = [...node.querySelectorAll('[data-testid="monitoring.chart"]')].map(
          (chart) => chart.getBoundingClientRect().width,
        );
        return { inner, charts };
      });
      expect(found.charts).toHaveLength(CHARTS.length);
      for (const width of found.charts) expect(Math.abs(width - found.inner)).toBeLessThanOrEqual(1);
    }).toPass();
    expect(await horizontalOverflow(page), `${language} narrowed from 1280 to 861 px`).toBeNull();
    // below the breakpoint the row below is a line of the card table across the card, and each chart is the drawing
    // across its frame, its frame across that line
    await page.setViewportSize({ width: 735, height: 900 });
    await settled(page);
    await expectSpansTheTable(row, below);
    for (const name of CHARTS) {
      await expect(chart(name).locator('[data-testid="monitoring.chart.canvas"]')).toHaveCount(0);
      await expectSpansItsCard(chart(name));
    }
    expect(await horizontalOverflow(page), `${language} at 735 px`).toBeNull();
    await row.getByTestId('job.memory.open').click();
    await expect(below).toHaveCount(0);
  }
});
