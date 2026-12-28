// The pace of a run over its API requests (`environment-run.spec.ts` gives it 4 requests in 6 seconds; the reporter sends
// the first one): no test waits inside, and the pace holds over the new process that follows a failed test.
import { test } from '../fixtures/environment.ts';

// often shorter than the wait before a test, which counts into no timeout of a test
test.describe.configure({ timeout: 4_000 });

test('the first test', async ({ request }) => {
  for (let count = 0; count < 3; count += 1) await request.get('/v1/health');
});

test('more API requests than the test names', async ({ request }) => {
  for (let count = 0; count < 4; count += 1) await request.get('/v1/health').catch(() => undefined);
});

// as many as the first test: with fewer, the requests of the old process leave the window without a wait
test('a test in a new process', async ({ request }) => {
  for (let count = 0; count < 3; count += 1) await request.get('/v1/health');
});
