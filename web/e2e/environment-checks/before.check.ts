// What a run does with a browser context outside a test (`environment-run.spec.ts`).
import { test } from '../fixtures/environment.ts';

test.beforeAll(async ({ browser }) => void (await browser.newContext()));
test('a context before the test', () => undefined);
