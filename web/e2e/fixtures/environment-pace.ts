// The pace of a run against a running system (07-testing.md section 6.1). The hub answers a source only so many anonymous
// API requests a minute (`agent_hub/http/limits.py`), so a run sends fewer than that and leaves room for others behind
// the same address. It waits between two tests only, until there is room for all the next test sends: no request and no
// test waits in between, so neither the time of a request nor the timeout of a test holds a wait.
import { appendFileSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import type { EnvironmentRun } from './test-environments.ts';

type Paced = Pick<EnvironmentRun, 'outputDir' | 'pace'>;

/** The times the run sent its API requests, one per line: a failed test starts a new process, which reads on here. */
const fileOf = (run: Paced): string => join(run.outputDir, 'api-requests.txt');

export const isApiRequest = (url: string): boolean => new URL(url).pathname.startsWith('/v1/');

/** Notes a request the run sends now. */
export function noteRequest(run: Paced, url: string): void {
  if (run.pace === null || !isApiRequest(url)) return;
  mkdirSync(run.outputDir, { recursive: true });
  appendFileSync(fileOf(run), `${Date.now()}\n`);
}

function sentTimes(run: Paced): number[] {
  try {
    return readFileSync(fileOf(run), 'utf8').trim().split('\n').map(Number);
  } catch {
    return []; // nothing sent yet
  }
}

/** Waits until `count` more API requests stay within the pace; returns the milliseconds it waited. */
export async function waitForRoom(run: Paced, count: number): Promise<number> {
  if (run.pace === null) return 0;
  const { requests, windowMs } = run.pace;
  const began = Date.now();
  // the request that has to leave the window before `count` more fit into it
  const last = sentTimes(run).at(-1 - Math.max(requests - count, 0));
  const wait = last === undefined ? 0 : last + windowMs - began;
  if (wait <= 0) return 0;
  await new Promise((resolve) => setTimeout(resolve, wait));
  return Date.now() - began;
}

export const forgetRequests = (run: Paced): void => rmSync(fileOf(run), { force: true });
