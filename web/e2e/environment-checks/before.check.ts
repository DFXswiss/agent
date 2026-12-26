// What a run stops before its first page (`environment-run.spec.ts`): the locks are there for a first test that takes no
// browser, and a context opens only inside a test.
import { test } from '../fixtures/environment.ts';

test('a browser of its own before the first page', async ({ playwright }) => {
  await (await playwright.chromium.launch()).close();
});

test.describe(() => {
  test.beforeAll(async ({ browser }) => void (await browser.newContext()));
  test('a context before the test', () => undefined);
});
