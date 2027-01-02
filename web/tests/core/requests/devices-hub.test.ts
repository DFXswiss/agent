// The hub's answer of `GET /v1/me/devices` (E-58) as the test doubles give it and as the browser reads it: the double
// answers what the hub's own test produced (the shared fixture), and `devicesFor` reads that answer.
import { describe, expect, it } from 'vitest';
import purpose from '../../../../contracts/fixtures/api/me-devices.response/valid/purpose.json';
import { devicesFor } from '../../../src/core/requests/client';
import { parallelAvailable } from '../../../src/core/credentials/subscriptions';
import { taskWorld } from '../tasks/world';
import { capabilities, hubDevices } from './devices-hub';

const WG = '01930002-0000-7000-8000-000000000002';

describe('the devices of a purpose', () => {
  it('are answered by the double as the hub answered its own test', () => {
    const rows = purpose.devices.map(({ can: _can, in_wg: _inWg, ...row }) => row);
    expect(hubDevices({ devices: rows }, `/v1/me/devices?purpose=subscription_login&wg=${WG}`)).toEqual(purpose);
    // a malformed answer is passed on as it is
    expect(hubDevices({ devices: [1] }, '/v1/me/devices')).toEqual({ devices: [1] });
  });

  it('serve what the hub computes from the announced features (purposes.can and its test cases)', () => {
    const logins = ['github.ways', 'subscriptions', 'subscriptions.addresses', 'subscriptions.parallel', 'vnc'];
    expect(capabilities(logins)).toEqual(['subscription_login', 'subscription_parallel', 'subscription_screen']);
    // the login program is missing: no subscription purpose, whatever else the device announced (2026-12-07)
    expect(capabilities([...logins, 'login.cli_missing'])).toEqual([]);
    expect(capabilities(['github.ways', 'github.device_flow', 'login.cli_missing'])).toEqual(['github_sign_in']);
    expect(capabilities([])).toEqual(['github_sign_in']);
    // the second program's login: by its own announcement only, apart from the first program's login program
    expect(capabilities(['github.ways', 'login.program', 'subscriptions.addresses'])).toEqual(['program_login']);
    expect(capabilities([...logins, 'login.cli_missing', 'login.program'])).toEqual(['program_login']);
    // its options like the first program's: only beside its login, the screen only with VNC
    const second = ['github.ways', 'login.program', 'login.program_options', 'subscriptions.addresses'];
    expect(capabilities(second)).toEqual(['program_login', 'program_parallel']);
    expect(capabilities([...second, 'vnc'])).toEqual(['program_login', 'program_parallel', 'program_screen']);
    expect(capabilities(second.filter((name) => name !== 'login.program'))).toEqual([]);
    // a runner that does not store the account's address with a login is offered none (ADR-1892 section 6e)
    const older = [...logins, ...second, 'vnc'].filter((name) => name !== 'subscriptions.addresses');
    expect(capabilities(older)).toEqual([]);
    // the GitHub approval of a release (ADR-1821 section 7)
    expect(capabilities(['github.ways', 'github.release_review'])).toEqual(['release_review']);
    // an act of a person on GitHub (ADR-3726)
    expect(capabilities(['github.ways', 'github.person_act'])).toEqual(['person_act']);
    // a request of an agent with full access to GitHub (ADR-5867)
    expect(capabilities(['github.ways', 'github.request'])).toEqual(['github_request']);
  });

  it.each([
    ['release_review', 'github.release_review'],
    ['person_act', 'github.person_act'],
    ['github_request', 'github.request'],
  ])('name central executors only for %s (test_purposes.py)', (purpose, feature) => {
    const row = (id: string, online = true, features = [feature]) => ({
      device_id: id,
      org_id: 'o',
      wg_ids: [WG],
      online,
      features,
    });
    const devices = [row('a'), row('c', false), row('d'), row('e', true, [])];
    const ask = (central?: string[]) => {
      const found = hubDevices({ devices, ...(central && { central }) }, `/v1/me/devices?purpose=${purpose}`);
      const { devices: rows, preferred, ...rest } = found as { devices: { device_id: string }[]; preferred: unknown };
      expect(rest).toEqual({});
      return [rows.map((item) => item.device_id), preferred];
    };
    expect(ask()).toEqual([[], null]);
    expect(ask(['c', 'd', 'e'])).toEqual([['d', 'c'], 'd']);
    expect(ask(['c'])).toEqual([['c'], null]);
  });

  it('are read in the hub order with its preferred device', async () => {
    const t = await taskWorld();
    t.client.on('GET /v1/me/devices', () => purpose);
    const found = await devicesFor(t.context, 'subscription_login', { wg: WG, task: 'x' });
    expect(found).toEqual({ devices: purpose.devices, preferred: purpose.preferred });
    expect(t.client.of('GET /v1/me/devices')[0]!.target).toBe(
      `/v1/me/devices?purpose=subscription_login&wg=${WG}&task=x`,
    );
    // the hub prefers a device that runs logins side by side: the forms offer the new fields
    expect(await parallelAvailable(t.context, 'claude')).toBe(true);
    t.client.on('GET /v1/me/devices', () => ({ devices: [], preferred: 5 }));
    await expect(devicesFor(t.context, 'request')).rejects.toMatchObject({ code: 'unavailable' });
  });
});
