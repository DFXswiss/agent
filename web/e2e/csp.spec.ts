// The CSP listener of the fixtures itself (06-web.md section 10.2).
import { expect, test } from './fixtures/test.ts';

test('the listener records an inline style and an inline script', async ({ page, cspViolations }) => {
  await page.goto('/nowhere');
  await expect(page.getByTestId('notfound.title')).toBeVisible();
  await page.evaluate(() => {
    const style = document.createElement('style');
    style.textContent = 'body { color: red; }';
    document.head.append(style);
    const script = document.createElement('script');
    script.textContent = 'void 0';
    document.head.append(script);
  });
  await expect
    .poll(() => cspViolations.map((violation) => violation.directive).sort())
    .toEqual(['script-src-elem', 'style-src-elem']);
  cspViolations.splice(0);
});

test('contexts from newContext report violations too', async ({ newContext, cspViolations }) => {
  const page = await (await newContext()).newPage();
  await page.goto('/nowhere');
  await expect(page.getByTestId('notfound.title')).toBeVisible();
  await page.evaluate(() =>
    document.head.append(Object.assign(document.createElement('style'), { textContent: 'p{}' })),
  );
  await expect.poll(() => cspViolations.map((violation) => violation.directive)).toEqual(['style-src-elem']);
  cspViolations.splice(0);
});
