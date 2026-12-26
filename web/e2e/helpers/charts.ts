// The two charts of the subscriptions (`NetFreeChart`: "Net free over time" and "Token use per hour") as the browser lays
// them out: one below the other over the full width of their section and, where uPlot draws them, with plot areas that
// begin and end at the same x, so one time stands at one place in both (owner, 2026-12-26).
import { expect, type Locator } from '@playwright/test';

/** Checks the layout of the charts inside `section` (its test ID ends in `.charts`); waits until both are drawn. */
export async function expectStacked(section: Locator): Promise<void> {
  const charts = [section.getByTestId('subscriptions.history'), section.getByTestId('subscriptions.hours')];
  const drawn = '[data-testid="monitoring.chart.canvas"] .u-over, [data-testid="monitoring.chart.sparkline"] svg';
  for (const chart of charts) await expect(chart.locator(drawn).first()).toBeVisible();
  await expect(async () => {
    const outer = (await section.boundingBox())!;
    const [above, below] = await Promise.all(charts.map(async (chart) => (await chart.boundingBox())!));
    expect(below!.y).toBeGreaterThanOrEqual(above!.y + above!.height);
    for (const box of [above!, below!]) {
      expect(Math.abs(box.x - outer.x)).toBeLessThanOrEqual(1);
      expect(Math.abs(box.width - outer.width)).toBeLessThanOrEqual(1);
    }
    const [course, hours] = await Promise.all(
      charts.map(async (chart) => (await chart.locator(drawn).first().boundingBox())!),
    );
    expect(Math.abs(hours!.x - course!.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(hours!.width - course!.width)).toBeLessThanOrEqual(1);
  }).toPass();
}
