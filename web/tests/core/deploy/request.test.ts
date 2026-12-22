// The request text of a production deploy (ADR-849 section 3.3): the port of the gate's `parse_request`,
// `check_fields`, `check_artifacts` and `check_time` refuses every text the gate refuses, each with its reason, and
// takes the forms it takes; the device's status text (`dfx-deploy-status-v1`) with its result lines.
import { describe, expect, it } from 'vitest';
import {
  checkTime,
  commitUrl,
  compareUrl,
  imageOf,
  parseRequest,
  parseStatus,
  REQUEST_REASONS,
} from '../../../src/core/deploy/request';
import { approvalText, BASE, COMMIT, failure, requestIdOf } from './world';

const DIGEST = `sha256:${'a'.repeat(64)}`;

const reason = (text: string) => failure(() => parseRequest(text));

describe('the gate parser', () => {
  it('takes the request text of the ADR with every line, its request ID and its times', async () => {
    const text = approvalText();
    const request = await parseRequest(text);
    expect(request.requestId).toBe(await requestIdOf(text));
    expect(request.lines.map(([name]) => name)).toEqual([
      'repository',
      'environment',
      'branch',
      'target',
      'commit',
      'base',
      'rollback',
      'artifact',
      'issued',
      'not-after',
      'nonce',
    ]);
    expect([request.commit, request.base, request.rollback, request.artifacts]).toEqual([
      COMMIT,
      BASE,
      false,
      ['source'],
    ]);
    expect(request.notAfter - request.issued).toBe(24 * 3_600_000);
    expect(compareUrl(request)).toBe(`https://github.com/example-org/service/compare/${BASE}...${COMMIT}`);
    expect(commitUrl(request)).toBe(`https://github.com/example-org/service/commit/${COMMIT}`);
    // a first deploy has no base: no compare
    expect(compareUrl(await parseRequest(approvalText({ base: 'none' })))).toBeNull();
    expect((await parseRequest(approvalText({ rollback: 'yes' }))).rollback).toBe(true);
  });

  it('takes one image with its digest and npm packages each once', async () => {
    const image = `image example-org/service@${DIGEST}`;
    expect((await parseRequest(approvalText({}, [image]))).artifacts).toEqual([image]);
    expect(imageOf(image)).toEqual({ name: 'example-org/service', digest: DIGEST });
    expect(imageOf('source')).toBeNull();
    const npm = ['npm @example/one@1.2.3', 'npm two@0.1.0-rc.1'];
    expect((await parseRequest(approvalText({}, npm))).artifacts).toEqual(npm);
  });

  it.each([
    [
      'too_large',
      approvalText(
        {},
        Array.from({ length: 80 }, (_, index) => `npm package-${index}@1.0.0`),
      ),
    ],
    ['not_ascii', approvalText({ repository: 'exämple-org/service' })],
    ['not_ascii', approvalText().replace(/\n/g, '\r\n')],
    ['no_final_newline', approvalText().slice(0, -1)],
    ['first_line', approvalText().replace('dfx-deploy-approval-v1', 'dfx-deploy-approval-v2')],
    ['line', approvalText({ branch: null })],
    ['line', approvalText().replace('commit ', 'commit  ').replace('commit  ', 'commits ')],
    ['artifact', approvalText({}, [])],
    ['extra_line', `${approvalText()}comment one more\n`],
    ['repository', approvalText({ repository: 'example-org' })],
    ['environment_branch', approvalText({ branch: 'develop' })],
    ['environment_branch', approvalText({ environment: 'qa', branch: 'qa' })],
    ['target', approvalText({ target: 'Host-A/api' })],
    ['target', approvalText({ target: 'host-a' })],
    ['commit', approvalText({ commit: COMMIT.toUpperCase() })],
    ['commit', approvalText({ commit: COMMIT.slice(1) })],
    ['base', approvalText({ base: 'main' })],
    ['rollback', approvalText({ rollback: 'maybe' })],
    ['artifact', approvalText({}, ['source', 'source'])],
    ['artifact', approvalText({}, ['image example-org/service:latest'])],
    ['artifact', approvalText({}, ['npm one@1.0.0', 'npm one@1.0.1'])],
    ['time', approvalText({ issued: '2026-12-19T09:00:00.000Z' })],
    ['time', approvalText({ 'not-after': '2026-02-30T09:00:00Z' })],
    ['nonce', approvalText({ nonce: 'xyz' })],
  ])('refuses a text with the reason %s', async (expected, text) => {
    expect(await reason(text)).toBe(expected);
  });

  it('names every reason it refuses with in the closed list', async () => {
    expect(REQUEST_REASONS).toContain('environment_branch');
    expect(new Set(REQUEST_REASONS).size).toBe(REQUEST_REASONS.length);
  });
});

describe('the time rules of the gate', () => {
  const NOW = Date.UTC(2026, 11, 19, 10);
  const check = async (change: Record<string, string>, now = NOW) =>
    failure(async () => checkTime(await parseRequest(approvalText(change)), now));

  it.each([
    ['none', {}],
    ['not_after_before_issued', { 'not-after': '2026-12-19T08:59:59Z' }],
    ['too_long', { 'not-after': '2026-12-20T09:00:01Z' }],
    ['issued_in_future', { issued: '2026-12-19T10:05:01Z', 'not-after': '2026-12-20T09:00:00Z' }],
  ])('%s', async (expected, change) => {
    expect(await check(change)).toBe(expected);
  });

  it('refuses an expired request, and takes one issued at most five minutes ahead', async () => {
    expect(await check({}, Date.UTC(2026, 11, 20, 9, 0, 1))).toBe('expired');
    expect(await check({}, Date.UTC(2026, 11, 20, 9, 0, 0))).toBe('none');
    expect(await check({ issued: '2026-12-19T10:05:00Z' })).toBe('none');
  });
});

describe('the status of the device', () => {
  const request = 'a'.repeat(64);
  const status = (lines: string[] = []) =>
    ['dfx-deploy-status-v1', 'target host-a/api/service', 'time 2026-12-19T09:02:00Z', `deployed ${BASE}`]
      .concat(`request ${request}`, lines)
      .join('\n')
      .concat('\n');

  it('reads the target, time, deployed commit and request, and the result lines of its last run', () => {
    const found = parseStatus(
      status([
        `approved ${'b'.repeat(64)} ${COMMIT} ops=SHA256:${'A'.repeat(43)},dev=SHA256:${'B'.repeat(43)}`,
        `rejected ${'c'.repeat(64)} host-a/api/service ${COMMIT}: 1 of 2 keys [ops=SHA256:x] (no other signature)`,
        `failed ${'d'.repeat(64)}`,
        'an unknown line',
      ]),
    );
    expect([found.target, found.time, found.deployed, found.request]).toEqual([
      'host-a/api/service',
      Date.UTC(2026, 11, 19, 9, 2),
      BASE,
      request,
    ]);
    expect(found.results.map((line) => line.kind)).toEqual(['approved', 'rejected', 'failed']);
    expect(found.results[0]!.detail).toContain('ops=SHA256:');
    const empty = parseStatus(status().replace(`deployed ${BASE}`, 'deployed none').replace(request, 'none'));
    expect([empty.deployed, empty.request, empty.results]).toEqual([null, null, []]);
  });

  it.each([
    ['first_line', status().replace('dfx-deploy-status-v1', 'dfx-deploy-approval-v1')],
    ['line', status().replace('time ', 'when ')],
    ['line', status().replace(`request ${request}`, 'request ABC')],
    ['target', status().replace('host-a/api/service', 'HOST')],
    ['commit', status().replace(`deployed ${BASE}`, 'deployed main')],
    ['no_final_newline', status().slice(0, -1)],
  ])('refuses a status with %s', async (expected, text) => {
    expect(await failure(() => parseStatus(text))).toBe(expected);
  });
});
