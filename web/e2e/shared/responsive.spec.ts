// The anonymous routes of 06-web.md section 2.4 on the desktop and both phone projects (WEB-13): no horizontal scrolling at
// 360 px, touch targets ≥ 44 × 44 px, no serious or critical axe-core violation, no CSP violation (fixture). The error
// pages are in `../responsive.spec.ts`, the signed-in routes in `../devices/responsive.spec.ts`.
import { expect, test, topic } from '../fixtures/environment.ts';
import { problemsOf } from '../helpers/layout-checks.ts';

const ANONYMOUS: [string, string][] = [
  ['/', 'landing.page'],
  ['/login', 'login.page'],
  ['/invite', 'invite.page'],
  ['/invite#not-a-code', 'invite.page'],
  ['/recover', 'recover.page'],
  ['/security', 'security.screen'],
  ['/offers', 'offers.screen'],
  ['/no/such/page', 'notfound.page'],
];

test(
  'every anonymous route passes the layout, touch-target and accessibility checks',
  topic('Start', 'Public pages', 'Public pages are easy to read and use on a phone', 8),
  async ({ page }) => {
    const problems: Record<string, string[]> = {};
    for (const [path, ready] of ANONYMOUS) {
      const found = await problemsOf(page, path, ready);
      if (found.length > 0) problems[path] = found;
    }
    expect(problems).toEqual({});
  },
);

test(
  'the start page loads its configuration once, from the preload',
  topic('Start', 'Sign-in', 'Sign-in page loads its settings only once'),
  async ({ page }) => {
    const requests: string[] = [];
    page.on('request', (request) => {
      if (request.url().endsWith('/v1/config')) requests.push(request.url());
    });
    await page.goto('/login');
    await expect(page.getByTestId('login.submit')).toBeEnabled();
    expect(requests).toHaveLength(1);
  },
);
