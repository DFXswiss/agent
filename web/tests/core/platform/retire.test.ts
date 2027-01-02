// U-WEB-core-platform-retire: retiring a device for good, online or offline (ADR-1006 C2, C9; ADR-5845) - the operator
// right from the verified platform log, the hub's reason rule, the request `POST /v1/platform/devices/{device}/retire`
// with `confirm`, the checked answer with its counts and what is owed, the refusals and the root's command.
import { describe, expect, it, vi } from 'vitest';
import { VerifiedPlatformLog } from '../../../src/core/log/platform';
import { pairKey } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { isDeviceRetirement } from '../../../src/core/org/retirement';
import { OPERATOR_ROLE as SUBSCRIPTION_OPERATOR_ROLE } from '../../../src/core/subscriptions/subscriptions';
import {
  decertifyCommand,
  DEVICE_RETIREMENT,
  isPlatformOperator,
  OPERATOR_ROLE,
  readRetired,
  RETIRE_REASON_MAX,
  retireDevice,
  retireReasonValid,
} from '../../../src/core/platform/fleet';
import REQUEST from '../../../../contracts/api/platform-device-retire.request.json';
import retiredNull from '../../../../contracts/fixtures/api/platform-device-retire.response/invalid/retired-null.json';
import sessionsNegative from '../../../../contracts/fixtures/api/platform-device-retire.response/invalid/sessions-negative.json';
import withoutOwed from '../../../../contracts/fixtures/api/platform-device-retire.response/invalid/without-owed.json';
import orgDevice from '../../../../contracts/fixtures/api/platform-device-retire.response/valid/org-device.json';
import platformRepeat from '../../../../contracts/fixtures/api/platform-device-retire.response/valid/platform-device-repeat.json';
import withCounts from '../../../../contracts/fixtures/api/platform-device-retire.response/valid/with-counts.json';
import { orgWorld } from '../org/world';
import { DEVICE, OPERATOR_ID, ORG, retiredJson } from './fleet-fixtures';

const VALID: Readonly<Record<string, unknown>> = { orgDevice, platformRepeat, withCounts };
const INVALID: Readonly<Record<string, unknown>> = { retiredNull, sessionsNegative, withoutOwed };

const client = (answer: () => unknown) => ({ request: vi.fn(async () => answer()) });

describe('the platform operator right', () => {
  it('is the role operator of the verified platform log, never inviter alone', async () => {
    const w = await orgWorld();
    const current = w.store.getState().orgs.platform!;
    const withRole = (role: string) =>
      new VerifiedPlatformLog(current.entries, [
        ...current.states,
        current.state.with({ roles: new Map([[pairKey(w.me.id, role), 1]]) }),
      ]).state;
    expect(OPERATOR_ROLE).toBe('operator');
    // one definition: the subscriptions read the same constant
    expect(SUBSCRIPTION_OPERATOR_ROLE).toBe(OPERATOR_ROLE);
    expect(isPlatformOperator(null, w.me.id)).toBe(false);
    expect(isPlatformOperator(withRole('operator'), null)).toBe(false);
    expect(isPlatformOperator(current.state, w.me.id)).toBe(false);
    expect(isPlatformOperator(withRole('operator'), w.me.id)).toBe(true);
    expect(isPlatformOperator(withRole('inviter'), w.me.id)).toBe(false);
  });
});

describe('the reason', () => {
  it('follows the hub rule: one line of 1-200 characters, not only spaces', () => {
    expect(DEVICE_RETIREMENT).toBe('device_retirement');
    expect(retireReasonValid('')).toBe(false);
    expect(retireReasonValid('   ')).toBe(false);
    expect(retireReasonValid('x')).toBe(true);
    expect(retireReasonValid('  Mac mini in office 2 is broken  ')).toBe(true);
    expect(retireReasonValid('two\nlines')).toBe(false);
    expect(retireReasonValid('tab\there')).toBe(false);
    expect(retireReasonValid('delete\u007f')).toBe(false);
    expect(retireReasonValid('a'.repeat(RETIRE_REASON_MAX))).toBe(true);
    expect(retireReasonValid('a'.repeat(RETIRE_REASON_MAX + 1))).toBe(false);
    // characters, not UTF-16 units: 200 emoji are 400 units and still a valid reason
    expect(retireReasonValid('🔥'.repeat(RETIRE_REASON_MAX))).toBe(true);
    expect(retireReasonValid('🔥'.repeat(RETIRE_REASON_MAX + 1))).toBe(false);
  });
});

describe('the retirement mark', () => {
  it('is three texts with a time the browser reads', () => {
    const mark = { at: '2026-12-12T10:15:30.123Z', by: OPERATOR_ID, reason: 'gone' };
    expect(isDeviceRetirement(mark)).toBe(true);
    expect(isDeviceRetirement(null)).toBe(false);
    expect(isDeviceRetirement({ ...mark, at: 'yesterday' })).toBe(false);
    expect(isDeviceRetirement({ ...mark, at: 1 })).toBe(false);
    expect(isDeviceRetirement({ ...mark, by: null })).toBe(false);
    expect(isDeviceRetirement({ ...mark, reason: 7 })).toBe(false);
  });
});

describe('the answer', () => {
  it('reads both kinds with what they owe', () => {
    expect(readRetired(retiredJson())).toEqual(retiredJson());
    const platform = retiredJson({
      kind: 'platform',
      owner_org: null,
      changed: false,
      owed: { platform_decertify: true, org_removal: [] },
    });
    expect(readRetired({ ...platform, extra: 1 })).toEqual(platform);
  });

  it('reads the counts of the sessions and VMs, each only when the hub sends it', () => {
    expect(readRetired(retiredJson({ sessions: 3, vms: 0 }))).toEqual(retiredJson({ sessions: 3, vms: 0 }));
    expect(readRetired(retiredJson({ vms: 2 }))).toEqual(retiredJson({ vms: 2 }));
    for (const bad of [-1, 1.5, '3', null]) {
      expect(readRetired(retiredJson({ sessions: bad }))).toBeNull();
      expect(readRetired(retiredJson({ vms: bad }))).toBeNull();
    }
  });

  it('refuses every malformed part', () => {
    for (const bad of [
      null,
      retiredJson({ device_id: 7 }),
      retiredJson({ changed: 'yes' }),
      retiredJson({ retired: null }),
      retiredJson({ kind: 'robot' }),
      retiredJson({ owner_org: 7 }),
      retiredJson({ owed: null }),
      retiredJson({ owed: { platform_decertify: 'no', org_removal: [] } }),
      retiredJson({ owed: { platform_decertify: false, org_removal: null } }),
      retiredJson({ owed: { platform_decertify: false, org_removal: [7] } }),
    ]) {
      expect(readRetired(bad)).toBeNull();
    }
  });
});

describe('the shared fixtures of the contract', () => {
  it('reads every valid answer and refuses every invalid one (contracts/fixtures/api/platform-device-retire.response)', () => {
    for (const [name, body] of Object.entries(VALID)) expect(readRetired(body), name).toEqual(body);
    for (const [name, body] of Object.entries(INVALID)) expect(readRetired(body), name).toBeNull();
  });

  it('sends a request body the contract accepts', async () => {
    const hub = client(() => retiredJson());
    await retireDevice(hub, DEVICE, 'broken for good');
    const [, , options] = hub.request.mock.calls[0] as unknown as [string, string, { body: Record<string, unknown> }];
    expect(Object.keys(options.body).sort()).toEqual([...(REQUEST as { required: string[] }).required].sort());
  });
});

describe('retireDevice', () => {
  it('sends the reason and the device ID as confirm, and returns the answer', async () => {
    const hub = client(() => retiredJson());
    await expect(retireDevice(hub, DEVICE, 'broken for good')).resolves.toEqual(retiredJson());
    expect(hub.request).toHaveBeenCalledWith('POST', `/v1/platform/devices/${DEVICE}/retire`, {
      body: { reason: 'broken for good', confirm: DEVICE },
    });
  });

  it('is unavailable for a malformed answer or one that names another device', async () => {
    await expect(
      retireDevice(
        client(() => ({})),
        DEVICE,
        'x',
      ),
    ).rejects.toMatchObject({ code: 'unavailable' });
    const other = client(() => retiredJson({ device_id: ORG }));
    await expect(retireDevice(other, DEVICE, 'x')).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('keeps every refusal as it is', async () => {
    const refuse = (error: unknown) =>
      client(() => {
        throw error;
      });
    for (const error of [
      new HubError('conflict', 409, { reason: 'something_else' }),
      new HubError('forbidden', 403),
      new HubError('not_found', 404),
      new HubError('request_invalid', 400),
      new Error('offline'),
    ]) {
      await expect(retireDevice(refuse(error), DEVICE, 'x')).rejects.toBe(error);
    }
  });
});

describe('the root command', () => {
  it('names the hub and the device', () => {
    expect(decertifyCommand('https://hub.example', DEVICE)).toBe(
      `agent-hub platform decertify --key-file <root-key-file> --hub https://hub.example --device ${DEVICE}`,
    );
  });
});
