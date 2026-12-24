// Keyboard and motion of the sign-in page (06-web.md section 12.3) on the desktop and both phone projects: the skip link is
// the first tab stop and moves the focus to the screen, the focus is always visible, `prefers-reduced-motion` stops
// transitions. The signed-in pages are in `../a11y.spec.ts`.
import { expect, test, topic } from '../fixtures/environment.ts';

test(
  'the skip link is the first tab stop, visible when focused, and moves the focus to the screen',
  topic('Start', 'Sign-in', 'Sign-in page works with the keyboard'),
  async ({ page }) => {
    await page.goto('/login');
    await expect(page.getByTestId('login.submit')).toBeEnabled();
    await page.keyboard.press('Tab');
    const skip = page.getByTestId('shell.skip');
    await expect(skip).toBeFocused();
    const box = (await skip.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
    await page.keyboard.press('Enter');
    await expect(page.locator('#content')).toBeFocused();
    // the next tab stop is inside the screen, and its focus is visible
    await page.keyboard.press('Tab');
    const focused = page.locator(':focus');
    expect(await focused.evaluate((element) => element.closest('#content') !== null)).toBe(true);
    expect(await focused.evaluate((element) => getComputedStyle(element).outlineStyle)).toBe('solid');
  },
);

test(
  'prefers-reduced-motion stops transitions and animations',
  topic('Start', 'Sign-in', 'Sign-in page respects reduced motion'),
  async ({ newContext }) => {
    const still = await (await newContext({ reducedMotion: 'reduce' })).newPage();
    await still.goto('/login');
    await expect(still.getByTestId('login.page')).toBeVisible();
    expect(await still.evaluate(() => getComputedStyle(document.body).transitionDuration)).toBe('1e-05s');
    const moving = await (await newContext({ reducedMotion: 'no-preference' })).newPage();
    await moving.goto('/login');
    await expect(moving.getByTestId('login.page')).toBeVisible();
    expect(await moving.evaluate(() => getComputedStyle(document.body).transitionDuration)).toBe('0s');
  },
);
