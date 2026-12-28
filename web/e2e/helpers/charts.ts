// The two charts of the subscriptions (`NetFreeChart`: "Net free over time" and "Token use per hour") as the browser lays
// them out: one below the other over the full width of their section and, where uPlot draws them, with plot areas that
// begin and end at the same x, so one time stands at one place in both (ADR-1189 §11). Below 861 px the drawing
// itself is as wide as the content of its card, on a phone and on a tablet, and "now" stands at the same x in both.
// `expectSpansItsCard` checks one chart below 861 px against the rule of ADR-3670, `expectFrameSpansItsPlace` the frame
// of a chart at any width against the content box of the card or table cell it stands in.
import { expect, type Locator, type Page } from '@playwright/test';

/** The widths the layout is measured at: a phone, a tablet and a desktop. */
const WIDTHS = [390, 820, 1440];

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
    const small = await Promise.all(charts.map((chart) => chart.evaluate(sparkline)));
    if (small.every((found) => found === null)) return;
    const [first, second] = small;
    for (const found of [first!, second!]) {
      expect(Math.abs(found.left - found.content.left)).toBeLessThanOrEqual(1);
      expect(Math.abs(found.right - found.content.right)).toBeLessThanOrEqual(1);
    }
    // without the preview neither has a line "now"
    expect(first!.now === null).toBe(second!.now === null);
    expect(Math.abs((first!.now ?? 0) - (second!.now ?? 0))).toBeLessThanOrEqual(1);
  }).toPass();
}

/** `expectStacked` at the width of a phone, a tablet and a desktop; the viewport is back as it was afterwards. */
export async function expectStackedAtEveryWidth(page: Page, section: Locator): Promise<void> {
  const before = page.viewportSize()!;
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: before.height });
    await expect(section.getByTestId('monitoring.chart.sparkline')).toHaveCount(width < 861 ? 2 : 0);
    await expectStacked(section);
  }
  await page.setViewportSize(before);
}

/** One chart below 861 px spans its card (ADR-3670): its frame spans the place it stands in (`expectFrameSpansItsPlace`),
 *  and its drawing is as wide as the content of its frame, with its value range above and its time range below it, both
 *  visible and as wide as the drawing. `chart` is the chart's frame or an element that holds one. */
export async function expectSpansItsCard(chart: Locator): Promise<void> {
  await expectFrameSpansItsPlace(chart);
  const drawing = chart.getByTestId('monitoring.chart.sparkline');
  await expect(drawing.locator('svg')).toBeVisible();
  const values = drawing.getByTestId('monitoring.chart.scale.values');
  const times = drawing.getByTestId('monitoring.chart.scale.times');
  await expect(values).toBeVisible();
  await expect(values).not.toBeEmpty();
  await expect(times).toBeVisible();
  await expect(times).not.toBeEmpty();
  await expect(async () => {
    const found = (await chart.evaluate(sparkline))!;
    expect(found).not.toBeNull();
    expect(Math.abs(found.left - found.content.left)).toBeLessThanOrEqual(1);
    expect(Math.abs(found.right - found.content.right)).toBeLessThanOrEqual(1);
    const [above, below] = await Promise.all([values.boundingBox(), times.boundingBox()]);
    for (const row of [above!, below!]) {
      expect(Math.abs(row.x - found.left)).toBeLessThanOrEqual(1);
      expect(Math.abs(row.x + row.width - found.right)).toBeLessThanOrEqual(1);
    }
    expect(above!.y + above!.height).toBeLessThanOrEqual(found.top + 1);
    expect(below!.y).toBeGreaterThanOrEqual(found.bottom - 1);
  }).toPass();
}

/** The frame of a chart (`monitoring.chart`, its card) spans the content box of the place it stands in, at any width
 *  (ADR-3670 point 2): the nearest table cell around it, else the nearest card (an element with a border), else its
 *  parent - less the margins, borders and paddings of the elements between them, so a wrapper that shrinks to its content
 *  fails. `chart` is the frame or an element that holds one. */
export async function expectFrameSpansItsPlace(chart: Locator): Promise<void> {
  await expect(async () => {
    const found = await chart.evaluate(framePlace);
    expect(found, 'a chart frame (monitoring.chart)').not.toBeNull();
    expect(Math.abs(found!.frame.left - found!.place.left), found!.what).toBeLessThanOrEqual(1);
    expect(Math.abs(found!.frame.right - found!.place.right), found!.what).toBeLessThanOrEqual(1);
  }).toPass();
}

/** The edges of a chart's frame and of the content box of its place (`expectFrameSpansItsPlace`), in the page. */
function framePlace(chart: Element) {
  const frame = chart.matches('[data-testid="monitoring.chart"]')
    ? chart
    : chart.querySelector('[data-testid="monitoring.chart"]');
  if (frame === null || frame.parentElement === null) return null;
  const px = (value: string) => parseFloat(value) || 0;
  // the place: a table cell, else a card (bordered), else the parent (with nothing between)
  const between: Element[] = [];
  let place: Element | null = null;
  for (let at: Element | null = frame.parentElement; at !== null && at !== document.body; at = at.parentElement) {
    const style = getComputedStyle(at);
    const cell = at.matches('td, th, [role="cell"]') || style.display === 'table-cell';
    if (cell || px(style.borderLeftWidth) > 0 || px(style.borderRightWidth) > 0) {
      place = at;
      break;
    }
    between.push(at);
  }
  if (place === null) {
    place = frame.parentElement;
    between.length = 0;
  }
  const box = place.getBoundingClientRect();
  const own = getComputedStyle(place);
  let left = box.left + px(own.borderLeftWidth) + px(own.paddingLeft);
  let right = box.right - px(own.borderRightWidth) - px(own.paddingRight);
  // the elements between the place and the frame, and the frame's own margins
  for (const element of between) {
    const style = getComputedStyle(element);
    left += px(style.marginLeft) + px(style.borderLeftWidth) + px(style.paddingLeft);
    right -= px(style.marginRight) + px(style.borderRightWidth) + px(style.paddingRight);
  }
  const style = getComputedStyle(frame);
  left += px(style.marginLeft);
  right -= px(style.marginRight);
  const edges = frame.getBoundingClientRect();
  return {
    frame: { left: edges.left, right: edges.right },
    place: { left, right },
    what: `the frame of ${frame.getAttribute('data-chart') ?? 'a chart'} in ${place.tagName.toLowerCase()}`,
  };
}

/** The edges of the sparkline of a chart, of the content of its card and the x of "now" (in the page); null where the
 *  chart is drawn by uPlot. */
function sparkline(chart: Element) {
  const svg = chart.querySelector('[data-testid="monitoring.chart.sparkline"] svg');
  if (svg === null) return null;
  const card = svg.closest('[data-testid="monitoring.chart"]')!;
  const [box, outer, style] = [svg.getBoundingClientRect(), card.getBoundingClientRect(), getComputedStyle(card)];
  const now = svg.querySelector('[data-part="now"]');
  return {
    left: box.left,
    right: box.right,
    top: box.top,
    bottom: box.bottom,
    content: {
      left: outer.left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
      right: outer.right - parseFloat(style.borderRightWidth) - parseFloat(style.paddingRight),
    },
    now: now === null ? null : now.getBoundingClientRect().left,
  };
}
