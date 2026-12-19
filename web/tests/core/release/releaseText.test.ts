// The release request `dfx-agent-release-v1` (ADR-1821 section 3), the port of the gate's `parse_release` and
// `check_time` (DFXServer/server `deploy_gate.py` at bd70587): the gate's own fixture text parses, and every text the
// gate refuses is refused here with its reason.
import { describe, expect, it } from 'vitest';
import { checkTime, parseRelease, RELEASE_ORDER } from '../../../src/core/release/releaseText';
import { failure, releaseText, requestIdOf } from '../deploy/world';

/** `agent-release-fixture.json` of the gate's tests (`release_text`). */
const GATE_FIXTURE =
  'dfx-agent-release-v1\nrepository DFXswiss/agent\nenvironment prd\ntarget agent-core/agent-hub\npull 2274\nbranch main\n' +
  'base 1111111111111111111111111111111111111111\nhead-branch staging\nhead 2222222222222222222222222222222222222222\n' +
  'tree 3333333333333333333333333333333333333333\nartifact source\nissued 2026-12-19T09:00:00Z\n' +
  'not-after 2026-12-20T09:00:00Z\nnonce 0123456789abcdef0123456789abcdef\n';
const HOUR = 3_600_000;
const ISSUED = Date.UTC(2026, 11, 19, 9);

describe('parse', () => {
  it('parses the gate fixture with every line in its order', async () => {
    const request = await parseRelease(GATE_FIXTURE);
    expect(request.requestId).toBe(await requestIdOf(GATE_FIXTURE));
    expect(request.lines.map(([field]) => field)).toEqual([...RELEASE_ORDER]);
    expect(request).toMatchObject({ pull: 2274, base: '1'.repeat(40), head: '2'.repeat(40), tree: '3'.repeat(40) });
    expect(request.issued).toBe(ISSUED);
    expect(request.notAfter).toBe(ISSUED + 24 * HOUR);
    expect(GATE_FIXTURE).toBe(releaseText());
  });

  it.each([
    ['too_large', `${releaseText()}${'x'.repeat(1024)}\n`],
    ['not_ascii', releaseText().replace('source', 'sourcé')],
    ['not_ascii', releaseText().replace('artifact source', 'artifact\tsource')],
    ['no_final_newline', releaseText().slice(0, -1)],
    ['first_line', releaseText().replace('dfx-agent-release-v1', 'dfx-deploy-approval-v1')],
    ['line', releaseText().replace('pull 2274\nbranch main', 'branch main\npull 2274')],
    ['line', releaseText().replace(/nonce .*\n$/, '')],
    ['line', releaseText().replace('repository ', 'repository_')],
    ['extra_line', `${releaseText()}extra x\n`],
    ['fixed_value', releaseText(2274, { repository: 'DFXswiss/app' })],
    ['fixed_value', releaseText(2274, { environment: 'stg' })],
    ['fixed_value', releaseText(2274, { target: 'agent-core/other' })],
    ['fixed_value', releaseText(2274, { branch: 'develop' })],
    ['fixed_value', releaseText(2274, { 'head-branch': 'develop' })],
    ['fixed_value', releaseText(2274, { artifact: 'image x' })],
    ['pull', releaseText(2274, { pull: '02274' })],
    ['pull', releaseText(2274, { pull: '0' })],
    ['pull', releaseText(2274, { pull: '12345678901' })],
    ['sha', releaseText(2274, { base: 'A'.repeat(40) })],
    ['sha', releaseText(2274, { head: '2'.repeat(39) })],
    ['sha', releaseText(2274, { tree: '3'.repeat(64) })],
    ['same_commit', releaseText(2274, { head: '1'.repeat(40) })],
    ['time', releaseText(2274, { issued: '2026-12-19T09:00:00.000Z' })],
    ['time', releaseText(2274, { 'not-after': '2026-02-30T09:00:00Z' })],
    ['time', releaseText(2274, { issued: '2026-12-19T24:00:00Z' })],
    ['nonce', releaseText(2274, { nonce: '0123' })],
    ['nonce', releaseText(2274, { nonce: 'A'.repeat(32) })],
  ])('refuses %s', async (reason, text) => {
    expect(await failure(() => parseRelease(text))).toBe(reason);
  });
});

describe('time', () => {
  const at = (issuedOffset: number, validity: number) => ({
    issued: ISSUED + issuedOffset,
    notAfter: ISSUED + issuedOffset + validity,
  });

  it('takes a request within its validity and up to five minutes before it was issued', async () => {
    expect(await failure(() => checkTime(at(0, 24 * HOUR), ISSUED + HOUR))).toBe('none');
    expect(await failure(() => checkTime(at(5 * 60_000, HOUR), ISSUED))).toBe('none');
    expect(await failure(() => checkTime(at(0, HOUR), ISSUED + HOUR))).toBe('none');
  });

  it.each([
    ['not_after_before_issued', at(0, -1), ISSUED],
    ['too_long', at(0, 24 * HOUR + 1000), ISSUED],
    ['issued_in_future', at(5 * 60_000 + 1000, HOUR), ISSUED],
    ['expired', at(0, HOUR), ISSUED + HOUR + 1000],
  ])('refuses %s', async (reason, request, now) => {
    expect(await failure(() => checkTime(request, now))).toBe(reason);
  });
});
