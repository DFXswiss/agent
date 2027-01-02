// PERF-02 (07-testing.md sections 2.2 and 5.3, R-3.10, R-14.3): time to working on the clone path. Each run is the
// first task of a new org, whose VM is cloned. Pass: every run and the p95 below 10 s. Final acceptance (10 runs) by
// ACC-M1/PFM-01 with E2E_PERF_SHORT_RUNS; the default is 5 runs.
import { expect, test } from '../fixtures/test.ts';
import { platformDevice } from '../fixtures/platform.ts';
import { CLONE_ESTIMATE_MS, evaluate, firstTaskInNewOrg, SHORT_RUNS, scenario } from './measure.ts';

test.describe.configure({ mode: 'serial' });

test('@PERF-02 @R-3.10 @R-14.3 @needs-vm clone path: the first task of a new org works in under 10 s', async ({
  browser,
  orchestrator,
  e2e,
}) => {
  test.setTimeout(SHORT_RUNS * 120_000 + 300_000);
  await orchestrator.loadScenario('model', scenario(SHORT_RUNS));
  await platformDevice(orchestrator);
  const tasks: string[] = [];
  for (let run = 0; run < SHORT_RUNS; run += 1)
    tasks.push((await firstTaskInNewOrg(browser, e2e.hubOrigin, orchestrator, `Clone org ${run + 1}`)).task);
  const series = await evaluate(orchestrator, 'PERF-02 clone path', tasks);
  await expect.poll(async () => (await orchestrator.doubleState('model')).ok, { timeout: 120_000 }).toBe(true);
  expect(series.summary.runs).toBe(SHORT_RUNS);
  expect(series.summary.passed, JSON.stringify(series.runs)).toBe(true);
  expect(series.runs.map((run) => run.estimate_ms)).toEqual(tasks.map(() => CLONE_ESTIMATE_MS));
});
