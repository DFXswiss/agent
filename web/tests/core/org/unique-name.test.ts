// The unique name of an organization in the client's addresses (ADR-2813): the translation of a path both ways, the
// resolution of the segment after `/o/`, and the request that sets the name.
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { OrgActionError } from '../../../src/core/org/batch';
import { setUniqueName } from '../../../src/core/org/set-unique-name';
import { inward, namingKey, orgNames, outward, resolveOrg } from '../../../src/core/org/unique-name';
import saved from '../../../../contracts/fixtures/api/org-unique-name.response/valid/named.json';

const DFX = '0190f000-0000-7000-8000-000000000001';
const LAB = '0190f000-0000-7000-8000-000000000002';
const PLAIN = '0190f000-0000-7000-8000-000000000003';
const FOREIGN = '0190f000-0000-7000-8000-000000000009';

const profile = {
  user_id: 'u1',
  orgs: [
    { org_id: DFX, unique_name: 'dfx', former_names: ['dfx-old', 'dfx-first'] },
    { org_id: LAB, unique_name: null, former_names: ['lab'] },
    { org_id: PLAIN, unique_name: null, former_names: [] },
  ],
};

describe('the names of the profile', () => {
  it('are the current name and the former ones of each org', () => {
    expect(orgNames(profile, DFX)).toEqual({ current: 'dfx', former: ['dfx-old', 'dfx-first'] });
    expect(orgNames(profile, LAB)).toEqual({ current: null, former: ['lab'] });
    expect(orgNames(profile, FOREIGN)).toEqual({ current: null, former: [] });
    expect(orgNames(null, DFX)).toEqual({ current: null, former: [] });
  });

  it('are none on a hub from before the unique names, and malformed entries are left out', () => {
    const old = {
      orgs: [{ org_id: DFX }, { org_id: 7 }, 'x', { org_id: LAB, unique_name: '', former_names: [1, '', 'lab'] }],
    };
    expect(orgNames(old, DFX)).toEqual({ current: null, former: [] });
    expect(orgNames(old, LAB)).toEqual({ current: null, former: ['lab'] });
    expect(outward(old, `/o/${DFX}/pulls`)).toBe(`/o/${DFX}/pulls`);
    expect(resolveOrg({ orgs: null }, DFX)).toBeNull();
  });

  it('change their key exactly when an address changes', () => {
    expect(namingKey(null)).toBe('');
    expect(namingKey(profile)).toBe(`${DFX}=dfx`);
    expect(namingKey({ ...profile })).toBe(namingKey(profile));
    expect(namingKey({ orgs: [{ org_id: DFX, unique_name: 'other', former_names: ['dfx'] }] })).toBe(`${DFX}=other`);
  });
});

describe('the org of a segment', () => {
  it('is found by its ID, its name and a former name, without regard to capitals', () => {
    for (const segment of [DFX, DFX.toUpperCase(), 'dfx', 'DFX', 'dfx-old', 'dfx-first'])
      expect(resolveOrg(profile, segment)).toBe(DFX);
    expect(resolveOrg(profile, 'lab')).toBe(LAB);
  });

  it('is null alike for an unknown name, a foreign ID and before the profile is known', () => {
    expect(resolveOrg(profile, 'nobody')).toBeNull();
    expect(resolveOrg(profile, FOREIGN)).toBeNull();
    expect(resolveOrg(null, 'dfx')).toBeNull();
  });
});

describe('the translation of a path', () => {
  it.each([
    ['/o/dfx/pulls', `/o/${DFX}/pulls`],
    ['/o/dfx-old/t/1?tab=chat#end', `/o/${DFX}/t/1?tab=chat#end`],
    ['/o/lab', `/o/${LAB}`],
    ['/o/dfx/', `/o/${DFX}/`],
    ['/o/dfx?a=/o/dfx', `/o/${DFX}?a=/o/dfx`],
    ['/o/dfx#/o/dfx', `/o/${DFX}#/o/dfx`],
    ['/o/%64fx/w/dfx', `/o/${DFX}/w/dfx`],
    [`/o/${DFX}/pulls`, `/o/${DFX}/pulls`],
  ])('takes %s in as %s', (shown, inside) => expect(inward(profile, shown)).toBe(inside));

  it.each([
    [`/o/${DFX}/pulls`, '/o/dfx/pulls'],
    [`/o/${DFX}`, '/o/dfx'],
    [`/o/${DFX}/`, '/o/dfx/'],
    [`/o/${DFX}/t/1?tab=chat&next=/o/${DFX}#end`, `/o/dfx/t/1?tab=chat&next=/o/${DFX}#end`],
    ['/o/dfx-first/pulls', '/o/dfx/pulls'],
    // an org whose name was removed, and one that never had one, show their ID
    ['/o/lab/pulls', `/o/${LAB}/pulls`],
    [`/o/${PLAIN}/pulls`, `/o/${PLAIN}/pulls`],
  ])('gives %s out as %s', (inside, shown) => expect(outward(profile, inside)).toBe(shown));

  it.each([
    '/',
    '/o',
    '/o/',
    '/o/nobody/pulls',
    `/o/${FOREIGN}/pulls`,
    '/o/%E0%A4%A/pulls',
    '/orchestrator',
    '/settings',
    `/support/${DFX}/w`,
    `/support/dfx/w`,
    `https://hub.example/o/${DFX}`,
    '',
  ])('leaves %j as it is', (path) => {
    expect(inward(profile, path)).toBe(path);
    expect(outward(profile, path)).toBe(path);
  });

  it('changes nothing before the profile is known', () => {
    expect(inward(null, '/o/dfx/pulls')).toBe('/o/dfx/pulls');
    expect(outward(null, `/o/${DFX}/pulls`)).toBe(`/o/${DFX}/pulls`);
  });

  it('keeps a name that is also the word of a page apart from the page', () => {
    const pulls = { orgs: [{ org_id: DFX, unique_name: 'pulls', former_names: ['o'] }] };
    expect(inward(pulls, '/o/pulls/pulls')).toBe(`/o/${DFX}/pulls`);
    expect(outward(pulls, `/o/${DFX}/pulls`)).toBe('/o/pulls/pulls');
    expect(inward(pulls, '/o/o/o/')).toBe(`/o/${DFX}/o/`);
  });

  it('takes a current name before the former name of another org', () => {
    const both = {
      orgs: [
        { org_id: LAB, unique_name: null, former_names: ['dfx'] },
        { org_id: DFX, unique_name: 'dfx', former_names: [] },
      ],
    };
    expect(inward(both, '/o/dfx')).toBe(`/o/${DFX}`);
  });

  it('takes an ID before a name', () => {
    // the hub gives no name the form of an ID; if it did, a link with the ID would still lead to its org
    const both = {
      orgs: [
        { org_id: LAB, unique_name: DFX, former_names: [] },
        { org_id: DFX, unique_name: null, former_names: [] },
      ],
    };
    expect(resolveOrg(both, DFX)).toBe(DFX);
  });
});

describe('setting the name', () => {
  it('sends the name, or null to remove it, to the org by its ID', async () => {
    const request = vi.fn(async () => saved);
    await setUniqueName({ request }, DFX, 'dfx');
    await setUniqueName({ request }, DFX, null);
    expect(request.mock.calls).toEqual([
      ['PUT', `/v1/orgs/${DFX}/unique-name`, { body: { unique_name: 'dfx' } }],
      ['PUT', `/v1/orgs/${DFX}/unique-name`, { body: { unique_name: null } }],
    ]);
  });

  it('tells a taken name and the limit of names apart by the reason of the conflict', async () => {
    for (const reason of ['name_taken', 'names_limit']) {
      const request = vi.fn(async () => {
        throw new HubError('conflict', 409, { reason });
      });
      await expect(setUniqueName({ request }, DFX, 'x1')).rejects.toEqual(new OrgActionError(reason));
    }
  });

  it('passes every other failure on as it is', async () => {
    for (const failure of [
      new HubError('params_invalid', 400, { pointer: '/unique_name' }),
      new HubError('conflict', 409, { reason: 'other' }),
      new HubError('unavailable', 503),
      new TypeError('network'),
    ]) {
      const request = vi.fn(async () => {
        throw failure;
      });
      await expect(setUniqueName({ request }, DFX, 'x1')).rejects.toBe(failure);
    }
  });
});
