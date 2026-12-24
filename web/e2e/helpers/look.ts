// What a theme (06-web.md section 12.3a) makes of the page, for the specs of the theme.
import type { Page } from '@playwright/test';

/** The tokens `surface-page` and `text` of each theme, as the browser computes them (`theme/tokens.ts`). */
export const PAGE = { light: 'rgb(246, 248, 252)', dark: 'rgb(17, 18, 20)' } as const;
export const TEXT = { light: 'rgb(11, 20, 38)', dark: 'rgb(236, 236, 238)' } as const;

export async function look(page: Page) {
  return page.evaluate(() => ({
    theme: document.documentElement.dataset.theme ?? null,
    page: getComputedStyle(document.body).backgroundColor,
    text: getComputedStyle(document.body).color,
    scheme: getComputedStyle(document.documentElement).colorScheme,
    bar: document.querySelector('meta[name="theme-color"]')!.getAttribute('content'),
  }));
}

/** `look` of a page that follows a dark device. */
export const DARK = { theme: 'dark', page: PAGE.dark, text: TEXT.dark, scheme: 'dark', bar: '#1a1b1e' };
/** `look` of a page that follows a light device. */
export const LIGHT = { theme: 'light', page: PAGE.light, text: TEXT.light, scheme: 'normal', bar: '#ffffff' };
