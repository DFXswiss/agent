// The memory and CPU timeline of a check in the task's tab CI from the wide breakpoint (ADR-3670 point 10, 06-web.md
// section 12.1) against the real hub: from 861 px the checks are a table, and the timeline opened in the cell "Log"
// keeps its least width of 18 rem, so each of its three charts spans its cell and the cell is wide enough to read the
// course, at 861 and 1280 px; at 735 px the cell takes a line of its own and each chart is the drawing across its card.
// In English and in German, without sideways scrolling of the page (C12).
// The check is a `ci.check` event of the task's session device (ADR-691), the timeline a row of `hub.job_memory`.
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

test('the timeline of a check spans its cell above and below the wide breakpoint, in English and German', async ({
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
    // the button is a lazy chunk; the timeline is read when it opens
    await row.getByTestId('job.memory.open').click();
    const panel = row.getByTestId('job.memory');
    await expect(panel).toHaveAttribute('data-status', 'ready');
    const chart = (name: string) => panel.locator(`[data-testid="monitoring.chart"][data-chart="${name}"]`);
    await expect(panel.getByTestId('monitoring.chart')).toHaveCount(CHARTS.length);
    // the table of the wide layout: uPlot (a lazy chunk) draws the three charts of the timeline in the cell "Log"; the
    // open timeline stays open while the width changes (the table switches by CSS only)
    for (const width of [861, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await settled(page);
      for (const name of CHARTS) {
        await expect(chart(name).locator('[data-testid="monitoring.chart.canvas"] canvas')).toHaveCount(1);
        await expectFrameSpansItsPlace(chart(name));
        // the least width of the open timeline in its cell (18 rem)
        expect((await chart(name).boundingBox())!.width, `${name} at ${width} px`).toBeGreaterThanOrEqual(287);
      }
      expect(await horizontalOverflow(page), `${language} at ${width} px`).toBeNull();
    }
    // below the breakpoint the cell "Log" takes a line of its own across the card, and each chart is the drawing
    // across its frame, its frame across the cell
    await page.setViewportSize({ width: 735, height: 900 });
    await settled(page);
    expect(await row.evaluate(logOwnLine), `${language} at 735 px`).toBe(true);
    for (const name of CHARTS) {
      await expect(chart(name).locator('[data-testid="monitoring.chart.canvas"]')).toHaveCount(0);
      await expectSpansItsCard(chart(name));
    }
    expect(await horizontalOverflow(page), `${language} at 735 px`).toBeNull();
    await row.getByTestId('job.memory.open').click();
    await expect(panel).toHaveCount(0);
  }
});

/** Whether the cell "Log" of a row stands on a line of its own below every other cell and spans the row's content. */
function logOwnLine(row: Element): boolean {
  const cells = [...row.querySelectorAll(':scope > [data-column]')];
  const log = cells.find((cell) => cell.getAttribute('data-column') === 'log');
  if (log === undefined) return false;
  const box = log.getBoundingClientRect();
  const outer = row.getBoundingClientRect();
  const style = getComputedStyle(row);
  const [left, right] = [
    outer.left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
    outer.right - parseFloat(style.borderRightWidth) - parseFloat(style.paddingRight),
  ];
  const others = cells.filter((cell) => cell !== log && cell.getBoundingClientRect().height > 0);
  return (
    Math.abs(box.left - left) <= 1 &&
    Math.abs(box.right - right) <= 1 &&
    others.every((cell) => cell.getBoundingClientRect().bottom <= box.top + 1)
  );
}
