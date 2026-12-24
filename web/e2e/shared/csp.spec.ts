// The security headers of the hub and the absence of window globals (06-web.md sections 10.2 and 13).
import { CSP_BINDING, expect, test, topic } from '../fixtures/environment.ts';
import { CONTENT_SECURITY_POLICY, SECURITY_HEADERS } from '../fixtures/headers.ts';

test(
  'every response carries the hub security headers',
  topic('Security', 'Protection', 'Every answer carries the protection rules'),
  async ({ request }) => {
    for (const path of ['/', '/v1/config', '/v1/unknown', '/deep/link']) {
      const headers = (await request.get(path)).headers();
      for (const [name, value] of Object.entries(SECURITY_HEADERS)) expect(headers[name.toLowerCase()]).toBe(value);
    }
    expect(CONTENT_SECURITY_POLICY).toContain("script-src 'self' 'wasm-unsafe-eval';");
  },
);

test(
  'the bundle adds no globals to window',
  topic('Security', 'Protection', 'Pages expose nothing internal to other scripts'),
  async ({ page }) => {
    const own = () => Object.getOwnPropertyNames(window).sort();
    await page.goto('/v1/health');
    const baseline = new Set(await page.evaluate(own));
    await page.goto('/nowhere');
    await expect(page.getByTestId('notfound.title')).toBeVisible();
    const added = (await page.evaluate(own)).filter((name) => !baseline.has(name) && name !== CSP_BINDING);
    expect(added).toEqual([]);
  },
);
