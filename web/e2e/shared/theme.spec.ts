// The public landing page keeps its own look on a device that asks for dark pages (06-web.md section 12.3a), on the desktop
// and both phone projects. The theme of the signed-in pages is in `../theme.spec.ts`.
import { expect, test, topic } from '../fixtures/environment.ts';
import { axeViolations } from '../helpers/layout-checks.ts';
import { DARK, look, PAGE, TEXT } from '../helpers/look.ts';
import { navigateInApp } from '../helpers/navigate.ts';

test(
  'the public landing page keeps its own look in the dark theme',
  topic('Start', 'Start page', 'Start page keeps its look on dark devices'),
  async ({ newContext }) => {
    const page = await (await newContext({ colorScheme: 'dark' })).newPage();
    await page.goto('/');
    await expect(page.getByTestId('landing.page')).toBeVisible();
    // no look is applied to the document while the landing page is shown: the canvas behind the page, the scheme of
    // the root's scroll bar and the browser theme colour are those of before the theme
    const base = { theme: null, page: PAGE.light, text: TEXT.light, scheme: 'normal', bar: '#ffffff' };
    expect(await look(page)).toEqual(base);
    // the navy page of dfx.swiss, and its white cards with dark text, exactly as in the light theme
    const colors = (testId: string) =>
      page.getByTestId(testId).evaluate((element) => {
        const style = getComputedStyle(element);
        return [style.backgroundColor, style.color];
      });
    expect(await colors('landing.page')).toEqual(['rgb(10, 48, 85)', 'rgb(246, 248, 252)']);
    expect(await colors('landing.pricing')).toEqual(['rgb(255, 255, 255)', 'rgb(11, 20, 38)']);
    expect(await axeViolations(page)).toEqual([]);
    // the page is drawn pixel for pixel as for a device that asks for a light page. Both pictures follow a change of the
    // scheme, which paints the whole page anew. Two paintings of the very same page can still differ by a shade at three
    // points of a round edge, also light from light (measured on the phone project), so a pair that differs is taken
    // again: a look of its own for dark devices would differ in every pair
    const pictureIn = async (colorScheme: 'dark' | 'light') => {
      await page.emulateMedia({ colorScheme });
      expect(await look(page)).toEqual(base);
      return page.screenshot();
    };
    await expect
      .poll(async () => (await pictureIn('light')).equals(await pictureIn('dark')), { timeout: 20_000 })
      .toBe(true);
    await page.emulateMedia({ colorScheme: 'dark' });
    // inside the app to the sign-in page, which follows the device, and back to the landing page
    await navigateInApp(page, '/login');
    await expect(page.getByTestId('login.page')).toBeVisible();
    await expect.poll(() => look(page)).toEqual(DARK);
    await navigateInApp(page, '/');
    await expect(page.getByTestId('landing.page')).toBeVisible();
    await expect.poll(() => look(page)).toEqual(base);
  },
);
