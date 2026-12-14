// Which controls of milestones a person sees (ADR-1049 section 5), over a verified state with an admin, a member, a
// writer of one workgroup, an agent of the member and a person who left.
import { describe, expect, it } from 'vitest';
import { DEVICE, type OrgState, USER } from '../../../src/core/log/state';
import {
  canContribute,
  canCreate,
  canManage,
  creatableScopes,
  responsibleCandidates,
} from '../../../src/core/milestones/rights';

const ADMIN = 'admin';
const MEMBER = 'member';
const AGENT = 'agent';
const GONE = 'gone';
const DEV = 'device';
const WG_A = 'wg-a';
const WG_B = 'wg-b';

/** The parts of a verified state the rights read: who is active, who an agent acts for, admins and writers. */
const state = {
  workgroups: new Map([
    [WG_B, {}],
    [WG_A, {}],
  ]),
  principals: new Map([
    [MEMBER, { id: MEMBER, kind: USER }],
    [ADMIN, { id: ADMIN, kind: USER }],
    [GONE, { id: GONE, kind: USER }],
    [DEV, { id: DEV, kind: DEVICE }],
    [AGENT, { id: AGENT, kind: 'agent' }],
  ]),
  member: (id: string) => (id === GONE || id === 'stranger' ? null : { id }),
  acting: (id: string) => (id === AGENT ? MEMBER : id),
  isAdmin: (id: string) => id === ADMIN,
  canWriteWg: (id: string, wg: string) => (id === ADMIN || id === MEMBER) && wg === WG_A,
} as unknown as OrgState;

describe('the rights of milestones', () => {
  it('lets an admin create one of the organization and a writer one of the workgroup', () => {
    expect(canCreate(state, ADMIN, null)).toBe(true);
    expect(canCreate(state, MEMBER, null)).toBe(false);
    expect(canCreate(state, MEMBER, WG_A)).toBe(true);
    expect(canCreate(state, MEMBER, WG_B)).toBe(false);
    expect(creatableScopes(state, ADMIN)).toEqual([null, WG_A]);
    expect(creatableScopes(state, MEMBER)).toEqual([WG_A]);
    expect(creatableScopes(state, GONE)).toEqual([]);
  });

  it('lets an admin or the responsible person (also through an agent) manage one of the organization', () => {
    const org = { wg_id: null, responsible_id: MEMBER };
    expect(canManage(state, ADMIN, org)).toBe(true);
    expect(canManage(state, MEMBER, org)).toBe(true);
    expect(canManage(state, AGENT, org)).toBe(true);
    expect(canManage(state, 'stranger', { ...org, responsible_id: 'stranger' })).toBe(false);
    expect(canManage(state, MEMBER, { ...org, responsible_id: ADMIN })).toBe(false);
  });

  it('lets a writer of its workgroup manage and contribute to one of a workgroup', () => {
    expect(canManage(state, MEMBER, { wg_id: WG_A, responsible_id: ADMIN })).toBe(true);
    expect(canManage(state, MEMBER, { wg_id: WG_B, responsible_id: MEMBER })).toBe(false);
    expect(canContribute(state, MEMBER, { wg_id: WG_A })).toBe(true);
    expect(canContribute(state, MEMBER, { wg_id: WG_B })).toBe(false);
  });

  it('lets every active member contribute to one of the organization', () => {
    expect(canContribute(state, MEMBER, { wg_id: null })).toBe(true);
    expect(canContribute(state, GONE, { wg_id: null })).toBe(false);
  });

  it('offers the active users as responsible persons, of a workgroup those who write there', () => {
    expect(responsibleCandidates(state, null)).toEqual([ADMIN, MEMBER]);
    expect(responsibleCandidates(state, WG_A)).toEqual([ADMIN, MEMBER]);
    expect(responsibleCandidates(state, WG_B)).toEqual([]);
  });
});
