// What a run does with a connection after its last test (`environment-run.spec.ts`): this file is the last one of the run,
// since a connection between two tests counts for the second one.
import { test } from '../fixtures/environment.ts';

test.afterAll(async ({ baseURL }) => void (await fetch(`${baseURL}/unlisted`).catch(() => undefined)));
test('a connection after the last test', () => undefined);
