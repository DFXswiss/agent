// ADR-3753: a test of the software never fails because a request, a page or any other work took longer than a time
// bound. The Playwright suites keep measuring their times: each time over its bound is printed (`TIME-OVER-BOUND …`)
// and attached to its test as an annotation, and nothing here fails a test. Whether an endpoint and a page stay within
// their maximum response time is judged by the lists of the measured times alone (`docs/platform/measurements/`,
// CONTRIBUTING.md); a wait that only stops a hanging test is no such bound and stays where it is.
import { test, type TestInfo } from '@playwright/test';

/** The type of the annotation of a time over its bound. */
export const TIME_OVER_BOUND = 'time over bound';

/** The readable overrun of one time (`<name> <ms> ms > <bound> ms`), or none while it keeps its bound. */
export const over = (name: string, ms: number, bound: number): string[] =>
  ms > bound ? [`${name} ${Math.round(ms)} ms > ${Math.round(bound)} ms`] : [];

/** Reports the times over their bounds of the measurement `label` (printed and annotated); fails nothing. */
export function reportTimes(
  label: string,
  overruns: readonly string[],
  info: Pick<TestInfo, 'annotations'> = test.info(),
): void {
  if (overruns.length === 0) return;
  const description = `${label}: ${overruns.join('; ')}`;
  info.annotations.push({ type: TIME_OVER_BOUND, description });
  console.log(`TIME-OVER-BOUND ${description}`);
}
