// Playwright's global setup (`web/e2e/fixtures/global-setup.ts`) without a build, a hub or a browser: what it started
// ends again when one lane does not start, and the run reports why that lane failed (decisions/HOT-21.md).
import { existsSync } from 'node:fs';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { LANE_VARIABLE, lanePort, RELEASE_TRUST_VARIABLE } from '../../e2e/fixtures/env.ts';
import globalSetup from '../../e2e/fixtures/global-setup.ts';

type Stop = () => Promise<void>;

const mocks = vi.hoisted(() => ({
  startHub: vi.fn<(options: { port: number; onSpawn?: (stop: Stop) => void }) => Promise<void>>(),
  startHubTestServer: vi.fn(),
  startKeeper: vi.fn(),
}));
vi.mock('monocart-coverage-reports', () => ({
  CoverageReport: class {
    cleanCache() {}
  },
}));
vi.mock('vite', () => ({ build: vi.fn() }));
vi.mock('../../scripts/build.mjs', () => ({ buildWeb: vi.fn() }));
vi.mock('../../build/manifest.ts', () => ({ compiledRootKey: () => 'K', TEST_ROOT_KEY: 'K' }));
vi.mock('../../e2e/helpers/community.ts', () => ({ startKeeper: mocks.startKeeper }));
vi.mock('../../e2e/fixtures/server.ts', () => ({
  startHub: mocks.startHub,
  startHubTestServer: mocks.startHubTestServer,
}));

const argv = process.argv;
/** What was stopped, in this order. */
let stopped: string[];

const stop = (name: string): Stop => {
  return async () => {
    stopped.push(name);
  };
};

/** The trust directories the setup made, one for each lane. */
const trustDirs = () => Object.values(JSON.parse(process.env[RELEASE_TRUST_VARIABLE]!) as Record<string, string>);

beforeEach(() => {
  stopped = [];
  process.argv = ['node', 'playwright', 'test', '--project=desktop', '--project=devices'];
  vi.stubEnv(RELEASE_TRUST_VARIABLE, '');
  vi.stubEnv(LANE_VARIABLE, '');
  vi.spyOn(process, 'chdir').mockImplementation(() => undefined);
  mocks.startHubTestServer.mockResolvedValue({ close: stop('probe') });
  mocks.startKeeper.mockResolvedValue({ stop: stop('keeper') });
  mocks.startHub.mockImplementation(async ({ port, onSpawn }) => {
    onSpawn!(stop(`hub ${port}`));
  });
});

afterEach(() => {
  process.argv = argv;
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

it('stops the hub, the keeper and the probe server of a run when another lane does not start, and says why', async () => {
  const cause = new Error('hub test server not healthy after 60000 ms');
  // a stop that fails keeps no other one from running and does not take the place of the cause
  mocks.startKeeper.mockResolvedValue({
    stop: async () => {
      stopped.push('keeper');
      throw new Error('the keeper is gone');
    },
  });
  mocks.startHub.mockImplementation(async ({ port, onSpawn }) => {
    onSpawn!(stop(`hub ${port}`));
    if (port === lanePort('devices')) throw cause;
  });
  await expect(globalSetup({ projects: [] })).rejects.toBe(cause);
  expect(mocks.startKeeper).toHaveBeenCalledTimes(1);
  expect([...stopped].sort()).toEqual(
    [`hub ${lanePort('main')}`, `hub ${lanePort('devices')}`, 'keeper', 'probe'].sort(),
  );
  expect(stopped.indexOf('keeper')).toBeLessThan(stopped.indexOf(`hub ${lanePort('main')}`));
  expect(trustDirs()).toHaveLength(2);
  expect(trustDirs().filter((dir) => existsSync(dir))).toEqual([]);
});

it('leaves everything running until the end of the run when every lane starts', async () => {
  const finish = await globalSetup({ projects: [] });
  expect(stopped).toEqual([]);
  expect(trustDirs().filter((dir) => existsSync(dir))).toHaveLength(2);
  await finish();
  expect(stopped.filter((name) => name === 'keeper')).toHaveLength(2);
  expect(stopped).toEqual(expect.arrayContaining(['probe', `hub ${lanePort('main')}`, `hub ${lanePort('devices')}`]));
  expect(trustDirs().filter((dir) => existsSync(dir))).toEqual([]);
});
