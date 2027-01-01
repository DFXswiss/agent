// The head of the milestones page with the magnifier of its filter card against the same head without it, as the browser
// lays both out (06-web.md section 12.3a, "Filter card"): at every width and in every language both are equally high, and
// the one with it stays inside the inset of the page and makes the page no wider than the window; the (i) of the heading
// and the button each keep their whole target.
// The head without it is a copy that stands in the head's place for the moment of the measurement: the heading and the
// tools as every other page has them.
import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';

export interface HeadReading {
  readonly width: number;
  readonly locale: string;
  /** With "Create milestone", or without it as for a person who may create none. */
  readonly create: boolean;
  readonly withButton: number;
  readonly without: number;
  /** The button is 44 × 44 px and covers neither the heading nor a tool. */
  readonly clear: boolean;
  /** The width and height of the target of the heading's (i). */
  readonly info: readonly [number, number];
  /** By how many pixels the target of the (i) and that of the button, or of a tool, lie over each other. */
  readonly shared: number;
  /** By how many pixels the document is wider than the window. */
  readonly overflow: number;
  /** By how many pixels a part of the head, its boxes included, reaches over the inset of the page at either side. */
  readonly beyond: number;
  /** By how many pixels an edge of a tool stands elsewhere than without the button. */
  readonly moved: number;
}

/** The texts of the head by test ID, from the catalog of the language. */
function labelsOf(locale: string): Record<string, string> {
  const file = new URL(`../../src/core/i18n/lazy/milestone.${locale}.json`, import.meta.url);
  const texts = JSON.parse(readFileSync(file, 'utf8')) as Record<string, string>;
  return {
    'milestones.head.title': texts.title!,
    'milestones.create': texts.create!,
    'milestones.every': texts['all.title']!,
  };
}

/** Reads both heads at `widths` in English and German; the viewport is back as it was afterwards. */
export async function headHeights(page: Page, widths: readonly number[]): Promise<HeadReading[]> {
  const before = page.viewportSize()!;
  const languages = ['en', 'de'].map((locale) => ({ locale, labels: labelsOf(locale) }));
  const found: HeadReading[] = [];
  for (const width of widths) {
    await page.setViewportSize({ width, height: before.height });
    const read = await page.evaluate(measure, languages);
    found.push(...read.map((one) => ({ width, ...one })));
  }
  await page.setViewportSize(before);
  return found;
}

/** Both heads at the width of now, in the page. */
function measure(languages: { locale: string; labels: Record<string, string> }[]) {
  const by = (root: ParentNode, id: string) => root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
  const boxes = (root: ParentNode, ids: string[]) =>
    ids.flatMap((id) => [...root.querySelectorAll(`[data-testid="${id}"]`)]).map((one) => one.getBoundingClientRect());
  // how deep one box lies over another, in the direction in which it is less
  const depth = (one: DOMRect, other: DOMRect) =>
    Math.min(
      Math.min(one.right, other.right) - Math.max(one.left, other.left),
      Math.min(one.bottom, other.bottom) - Math.max(one.top, other.top),
    );
  const TOOLS = ['milestones.create', 'milestones.every'];
  const head = by(document, 'milestones.head');
  const own = head.cloneNode(true) as HTMLElement;
  const main = head.parentElement!;
  const read = languages.flatMap(({ locale, labels }) =>
    [true, false].map((create) => {
      const shown = own.cloneNode(true) as HTMLElement;
      for (const [id, text] of Object.entries(labels)) by(shown, id).textContent = text;
      if (!create) by(shown, 'milestones.create').remove();
      const plain = shown.cloneNode(true) as HTMLElement;
      const line = by(plain, 'milestones.filter.toggle').parentElement!;
      line.replaceWith(line.firstElementChild!);
      plain.classList.remove('filter-head');
      by(plain, 'milestones.head.tools').classList.remove('filter-head-tools');
      head.replaceWith(shown);
      const withButton = shown.getBoundingClientRect().height;
      const button = by(shown, 'milestones.filter.toggle').getBoundingClientRect();
      const tools = boxes(shown, TOOLS);
      const covers = [...boxes(shown, ['milestones.head.title']), ...tools].some((box) => depth(box, button) > 0.5);
      const clear = !covers && button.width === 44 && button.height === 44;
      const target = by(shown, 'milestones.info').getBoundingClientRect();
      const info: [number, number] = [target.width, target.height];
      const deepest = Math.max(...[button, ...tools].map((box) => depth(box, target)));
      const root = document.scrollingElement!;
      const overflow = root.scrollWidth - root.clientWidth;
      const inset = parseFloat(getComputedStyle(main).paddingLeft);
      const { left, right } = main.getBoundingClientRect();
      const parts = [shown, ...shown.querySelectorAll('*')].map((node) => node.getBoundingClientRect());
      const over = Math.max(...parts.map((box) => Math.max(left + inset - box.left, box.right - (right - inset))));
      shown.replaceWith(plain);
      const without = plain.getBoundingClientRect().height;
      const shifts = boxes(plain, TOOLS).map((box, index) =>
        Math.max(Math.abs(box.left - tools[index]!.left), Math.abs(box.right - tools[index]!.right)),
      );
      plain.replaceWith(head);
      // whole pixels: a layout is exact to a fraction of one
      const [beyond, shared] = [over, deepest].map((pixels) => Math.max(0, Math.round(pixels))) as [number, number];
      const moved = Math.round(Math.max(...shifts));
      return { locale, create, withButton, without, clear, info, shared, overflow, beyond, moved };
    }),
  );
  return read;
}
