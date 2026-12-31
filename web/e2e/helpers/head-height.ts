// The head of the milestones page with the magnifier of its filter card against the same head without it, as the browser
// lays both out (06-web.md section 12.3a, "Filter card"): at every width and in every language both are equally high.
// The head without it is a copy that stands in the head's place for the moment of the measurement: the heading and the
// tools as every other page has them, the last tool with its 16 px of padding.
import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';

export interface HeadReading {
  readonly width: number;
  readonly locale: string;
  /** With "Create milestone", or without it as for a person who may create none. */
  readonly create: boolean;
  readonly withButton: number;
  readonly without: number;
  /** The button is 44 × 44 px, inside the page, and covers neither the heading nor a tool. */
  readonly clear: boolean;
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
  const head = by(document, 'milestones.head');
  const own = head.cloneNode(true) as HTMLElement;
  const read = languages.flatMap(({ locale, labels }) =>
    [true, false].map((create) => {
      const shown = own.cloneNode(true) as HTMLElement;
      for (const [id, text] of Object.entries(labels)) by(shown, id).textContent = text;
      if (!create) by(shown, 'milestones.create').remove();
      const plain = shown.cloneNode(true) as HTMLElement;
      const line = by(plain, 'milestones.filter.toggle').parentElement!;
      line.replaceWith(line.firstElementChild!);
      by(plain, 'milestones.head.tools').style.marginRight = '0';
      const last = by(plain, 'milestones.every').style;
      last.marginRight = '0';
      last.padding = '0 16px';
      head.replaceWith(shown);
      const withButton = shown.getBoundingClientRect().height;
      const button = by(shown, 'milestones.filter.toggle').getBoundingClientRect();
      const others = ['milestones.head.title', 'milestones.create', 'milestones.every'].flatMap((id) => {
        const other = shown.querySelector(`[data-testid="${id}"]`);
        return other === null ? [] : [other.getBoundingClientRect()];
      });
      const covers = others.some(
        (box) =>
          box.left < button.right - 0.5 &&
          box.right > button.left + 0.5 &&
          box.top < button.bottom - 0.5 &&
          box.bottom > button.top + 0.5,
      );
      const inside = button.left >= 0 && Math.max(button.right, ...others.map((box) => box.right)) <= innerWidth;
      shown.replaceWith(plain);
      const without = plain.getBoundingClientRect().height;
      plain.replaceWith(head);
      const clear = inside && !covers && button.width === 44 && button.height === 44;
      return { locale, create, withButton, without, clear };
    }),
  );
  return read;
}
