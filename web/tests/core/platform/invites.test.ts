// U-WEB-ui-platform-invites (core part): the inviter right from the verified platform log, the code drawn in the
// browser (only the ID and the validity in hours reach the hub, which sets the expiry), the list and the revocation.
import { describe, expect, it } from 'vitest';
import { formatCode, inviteId, inviteSecrets } from '../../../src/core/crypto/invite';
import { actionErrorCode } from '../../../src/core/org/batch';
import {
  createPlatformInvite,
  EXPIRY_HOURS,
  isInviter,
  OPEN_INVITES,
  listPlatformInvites,
  type PlatformInviteRow,
  preparePlatformInvite,
  revokePlatformInvite,
  USER_EXPIRY_HOURS,
} from '../../../src/core/platform/invites';
import { pairKey } from '../../../src/core/log/state';
import { platformWith } from '../log/world';
import { FakeClient } from '../tasks/world';

const CODE = new Uint8Array(16).fill(7);

async function refusal(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return actionErrorCode(error);
  }
  throw new Error('not refused');
}

const row = (extra: Partial<PlatformInviteRow> = {}): PlatformInviteRow => ({
  invite_id: 'id',
  kind: 'user',
  state: 'open',
  created_by: null,
  created_at: '2026-11-21T12:00:00.000Z',
  expires_at: '2026-11-24T12:00:00.000Z',
  registered: false,
  used_at: null,
  revoked_at: null,
  ...extra,
});

describe('the inviter right', () => {
  it('comes from the verified platform log only', async () => {
    const { state } = await platformWith([]);
    expect(isInviter(null, 'u')).toBe(false);
    expect(isInviter(state, null)).toBe(false);
    expect(isInviter(state, 'u')).toBe(false);
    const granted = state.with({ roles: new Map([[pairKey('u', 'inviter'), 3]]) });
    expect(isInviter(granted, 'u')).toBe(true);
    // ADR-079: while the switch `open_platform_invites` is on, every user invites; off again, only the role counts
    const open = state.with({ policies: new Map([[OPEN_INVITES, true]]) });
    expect(isInviter(open, 'u')).toBe(true);
    expect(isInviter(open, null)).toBe(false);
    expect(isInviter(state.with({ policies: new Map([[OPEN_INVITES, false]]) }), 'u')).toBe(false);
  });
});

describe('creating an invitation', () => {
  it('draws the code once, sends only the ID, the invitation key and the hours, and takes the hub’s expiry', async () => {
    expect(USER_EXPIRY_HOURS).toBe(72);
    expect(EXPIRY_HOURS).toContain(720);
    const prepared = await preparePlatformInvite({ hours: 720, origin: 'https://hub.example', code: () => CODE });
    expect(prepared).toEqual({
      inviteId: await inviteId(CODE),
      pkInv: (await inviteSecrets(CODE)).pkInv,
      code: formatCode(CODE),
      link: `https://hub.example/invite#${formatCode(CODE)}`,
      hours: 720,
    });
    // the hub sets the expiry by its own clock (no margin for the browser's clock any more)
    const client = new FakeClient().on('POST /v1/platform/invites', () => ({ expires_at: '2026-12-21T12:00:00.000Z' }));
    expect(await createPlatformInvite(client, prepared)).toBe('2026-12-21T12:00:00.000Z');
    expect(client.calls[0]!.body).toEqual({
      invite_id: prepared.inviteId,
      pk_inv: prepared.pkInv,
      kind: 'user',
      hours: 720,
    });
    expect(JSON.stringify(client.calls)).not.toContain(prepared.code);
    const random = await preparePlatformInvite({ hours: 1, origin: 'https://hub.example' });
    expect(random.code).not.toBe(prepared.code);
  });

  it('refuses validities outside 1 h – 30 d and malformed answers', async () => {
    for (const hours of [0, 721, 1.5]) {
      expect(await refusal(preparePlatformInvite({ hours, origin: 'o' }))).toBe('params_invalid');
    }
    const prepared = await preparePlatformInvite({ hours: 1, origin: 'o', code: () => CODE });
    for (const answer of [null, {}, { expires_at: 1 }]) {
      const client = new FakeClient().on('POST /v1/platform/invites', () => answer);
      expect(await refusal(createPlatformInvite(client, prepared))).toBe('unavailable');
    }
  });
});

describe('the list and revocation', () => {
  it('reads valid lists and refuses malformed ones', async () => {
    const rows = [row(), row({ invite_id: 'b', state: 'used', created_by: 'u', used_at: 't', registered: true })];
    const client = new FakeClient().on('GET /v1/platform/invites', () => ({ invites: rows }));
    expect(await listPlatformInvites(client)).toEqual({ rows, nextBefore: null, truncated: false });
    const bad: unknown[] = [
      null,
      { invites: 'x' },
      { invites: [{ ...row(), kind: 'device' }] },
      { invites: [{ ...row(), state: 'gone' }] },
      { invites: [{ ...row(), invite_id: 1 }] },
      { invites: [{ ...row(), created_by: 1 }] },
      { invites: [{ ...row(), created_at: null }] },
      { invites: [{ ...row(), expires_at: null }] },
      { invites: [{ ...row(), registered: 'no' }] },
      { invites: [{ ...row(), used_at: 1 }] },
      { invites: [{ ...row(), revoked_at: 1 }] },
    ];
    for (const body of bad) {
      client.on('GET /v1/platform/invites', () => body);
      expect(await refusal(listPlatformInvites(client))).toBe('unavailable');
    }
  });

  it('asks for as many as wanted and takes the total of the hub, also the one that says "more than"', async () => {
    const client = new FakeClient().on('GET /v1/platform/invites', () => ({ invites: [row()], total: 57 }));
    expect(await listPlatformInvites(client, null, 10)).toMatchObject({ total: 57 });
    expect(client.calls[0]!.target).toBe('/v1/platform/invites?limit=10');
    client.on('GET /v1/platform/invites', () => ({ invites: [row()], total: 10_001 }));
    expect(await listPlatformInvites(client)).toMatchObject({ total: 10_001 });
  });

  it('reads pages below a cursor', async () => {
    const client = new FakeClient().on('GET /v1/platform/invites', () => ({ invites: [row()], next_before: 'c2' }));
    expect(await listPlatformInvites(client, 'c1')).toEqual({ rows: [row()], nextBefore: 'c2', truncated: false });
    expect(client.calls[0]!.target).toBe('/v1/platform/invites?before=c1&limit=100');
  });

  it('revokes by ID', async () => {
    const client = new FakeClient().on('POST /v1/platform/invites/a%2Fb/revoke', () => ({}));
    await revokePlatformInvite(client, 'a/b');
    expect(client.calls[0]).toMatchObject({ method: 'POST', body: {} });
  });
});
