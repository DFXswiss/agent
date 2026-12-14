// The sealed texts of a milestone (ADR-1049 section 2): sealed under the key of the milestone's scope, opened from an
// answer of the hub like a streamed event (checked against the verified log, header bound to kind, scope and `ref`),
// and null for everything that does not open.
import { describe, expect, it } from 'vitest';
import { newHeader, openEvent, sealEvent } from '../../../src/core/crypto/event';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { bodyJson } from '../../../src/core/encoding/json';
import { formatTime } from '../../../src/core/encoding/time';
import { epochKey, ORG, WG } from '../../../src/core/log/state';
import {
  GOAL_MAX,
  goalValid,
  ITEM_MAX,
  itemValid,
  openItem,
  openProfile,
  sealItem,
  sealProfile,
  textScope,
  TITLE_MAX,
  titleValid,
} from '../../../src/core/milestones/sealed';
import { blockOrg, orgEntry } from '../../../src/core/store/slices/orgs';
import { SendError } from '../../../src/core/tasks/send';
import { taskWorld, type TaskWorld } from '../tasks/world';
import { ITEM1, M1, M2 } from './fixtures';

const PROFILE = { title: 'Staff login', goal: 'Hardware keys only' };

/** Removes every key of the org from the store (a browser that holds none). */
function dropKeys(t: TaskWorld) {
  t.store.update('orgs', (orgs) => ({
    ...orgs,
    byId: { ...orgs.byId, [t.org]: { ...orgEntry(orgs, t.org), keys: new Map() } },
  }));
}

/** An org-scope event of `kind` with `ref` and any body, sealed like the client seals one. */
async function sealed(t: TaskWorld, kind: string, ref: string, body: unknown) {
  const log = orgEntry(t.store.getState().orgs, t.org).log!;
  const key = orgEntry(t.store.getState().orgs, t.org).keys.get(epochKey(ORG, t.org, 1))!;
  const header = newHeader({
    id: '0190f000-0000-7000-8000-0000000000d9',
    org: t.org,
    scope: ORG,
    scope_id: t.org,
    epoch: 1,
    author: t.me.id,
    kind,
    ts: formatTime(t.clock.now),
    lh: log.head.seq,
    ref,
  });
  return sealEvent(key, header, bodyJson(body), t.me.identity.sig.privateKey);
}

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return (error as SendError).code;
  }
  return 'resolved';
}

describe('the scope and the form of the texts', () => {
  it('seals in the organization for a milestone of it, in the workgroup otherwise', () => {
    expect(textScope('o', null)).toEqual({ scope: ORG, id: 'o' });
    expect(textScope('o', 'w')).toEqual({ scope: WG, id: 'w' });
  });

  it('takes a title of one line, a goal and an item within their lengths', () => {
    expect([TITLE_MAX, GOAL_MAX, ITEM_MAX]).toEqual([120, 500, 300]);
    expect(titleValid('A')).toBe(true);
    expect(titleValid('é'.repeat(120))).toBe(true);
    expect(titleValid('a'.repeat(121))).toBe(false);
    expect(titleValid('   ')).toBe(false);
    expect(titleValid('two\nlines')).toBe(false);
    expect(titleValid('return\r')).toBe(false);
    expect(goalValid('two\nlines')).toBe(true);
    expect(goalValid('a'.repeat(501))).toBe(false);
    expect(goalValid('')).toBe(false);
    expect(itemValid('😀'.repeat(300))).toBe(true);
    expect(itemValid('a'.repeat(301))).toBe(false);
  });
});

describe('sealing', () => {
  it('seals a profile under the org key with the milestone as ref, and the hub answer opens again', async () => {
    const t = await taskWorld();
    const event = await sealProfile(t.context, t.org, textScope(t.org, null), M1, PROFILE);
    const header = (event as { header: Record<string, unknown> }).header;
    expect(header).toMatchObject({ kind: 'milestone.profile', scope: ORG, scope_id: t.org, ref: M1, wg: '', task: '' });
    const key = orgEntry(t.store.getState().orgs, t.org).keys.get(epochKey(ORG, t.org, 1))!;
    const body = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
    expect(body).toEqual(PROFILE);
    expect(await openProfile(t.store, t.org, textScope(t.org, null), M1, event)).toEqual(PROFILE);
    // a stored entry around the event opens the same
    expect(await openProfile(t.store, t.org, textScope(t.org, null), M1, { scope_seq: 4, event })).toEqual(PROFILE);
  });

  it('seals an item in the workgroup of its milestone', async () => {
    const t = await taskWorld();
    const scope = textScope(t.org, t.wg);
    const event = await sealItem(t.context, t.org, scope, ITEM1, 'Rotate the keys');
    expect((event as { header: Record<string, unknown> }).header).toMatchObject({
      kind: 'milestone.item',
      scope: WG,
      scope_id: t.wg,
      wg: t.wg,
      ref: ITEM1,
    });
    expect(await openItem(t.store, t.org, scope, ITEM1, event)).toBe('Rotate the keys');
  });

  it('asks the log job once when the key of the scope is not in memory, and refuses without it', async () => {
    const t = await taskWorld();
    const keys = orgEntry(t.store.getState().orgs, t.org).keys;
    dropKeys(t);
    t.context.refreshLog.mockImplementationOnce(async () => {
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgEntry(orgs, t.org), keys } },
      }));
      return true;
    });
    await sealProfile(t.context, t.org, textScope(t.org, null), M1, PROFILE);
    expect(t.context.refreshLog).toHaveBeenCalledTimes(1);
    dropKeys(t);
    expect(await rejects(sealProfile(t.context, t.org, textScope(t.org, null), M1, PROFILE))).toBe('epoch_stale');
  });

  it('refuses without a signed-in identity, in a blocked org and without a log', async () => {
    const t = await taskWorld();
    const scope = textScope(t.org, null);
    t.store.update('me', (me) => ({ ...me, identity: null }));
    expect(await rejects(sealProfile(t.context, t.org, scope, M1, PROFILE))).toBe('unauthorized');
    const u = await taskWorld();
    u.store.update('me', (me) => ({ ...me, userId: null }));
    expect(await rejects(sealProfile(u.context, u.org, scope, M1, PROFILE))).toBe('unauthorized');
    const b = await taskWorld();
    blockOrg(b.store, b.org, { code: 'log_fork', stored: null, served: null, lh: null });
    expect(await rejects(sealProfile(b.context, b.org, textScope(b.org, null), M1, PROFILE))).toBe('log_fork');
    const n = await taskWorld();
    expect(await rejects(sealProfile(n.context, 'other-org', textScope('other-org', null), M1, PROFILE))).toBe(
      'log_empty',
    );
  });
});

describe('opening', () => {
  it('is null for no event, another ref, kind or scope, and a body of another form', async () => {
    const t = await taskWorld();
    const org = textScope(t.org, null);
    const event = await sealProfile(t.context, t.org, org, M1, PROFILE);
    expect(await openProfile(t.store, t.org, org, M1, undefined)).toBeNull();
    expect(await openProfile(t.store, t.org, org, M1, null)).toBeNull();
    expect(await openItem(t.store, t.org, org, ITEM1, undefined)).toBeNull();
    expect(await openItem(t.store, t.org, org, ITEM1, null)).toBeNull();
    // another milestone's profile, a profile read as an item, the org's event read for a workgroup
    expect(await openProfile(t.store, t.org, org, M2, event)).toBeNull();
    expect(await openItem(t.store, t.org, org, M1, event)).toBeNull();
    expect(await openProfile(t.store, t.org, textScope(t.org, t.wg), M1, event)).toBeNull();
    expect(await openProfile(t.store, t.org, { scope: ORG, id: M2 }, M1, event)).toBeNull();
    // bodies without a title, without a goal, without a text, or no object
    expect(
      await openProfile(t.store, t.org, org, M1, await sealed(t, 'milestone.profile', M1, { title: 'T' })),
    ).toBeNull();
    expect(
      await openProfile(t.store, t.org, org, M1, await sealed(t, 'milestone.profile', M1, { goal: 'G' })),
    ).toBeNull();
    expect(
      await openItem(t.store, t.org, org, ITEM1, await sealed(t, 'milestone.item', ITEM1, { text: 5 })),
    ).toBeNull();
    expect(await openItem(t.store, t.org, org, ITEM1, await sealed(t, 'milestone.item', ITEM1, ['text']))).toBeNull();
    // what does not verify
    expect(await openProfile(t.store, t.org, org, M1, { header: {}, ct: '', sig: '' })).toBeNull();
  });

  it('opens without a verified platform log where the org has no platform device', async () => {
    const t = await taskWorld({ noPlatform: true });
    const org = textScope(t.org, null);
    const event = await sealProfile(t.context, t.org, org, M1, PROFILE);
    expect(await openProfile(t.store, t.org, org, M1, event)).toEqual(PROFILE);
  });

  it('is null without the key of the epoch, without a log or in a blocked org', async () => {
    const t = await taskWorld();
    const org = textScope(t.org, null);
    const event = await sealProfile(t.context, t.org, org, M1, PROFILE);
    dropKeys(t);
    expect(await openProfile(t.store, t.org, org, M1, event)).toBeNull();
    const u = await taskWorld();
    const other = await sealProfile(u.context, u.org, textScope(u.org, null), M1, PROFILE);
    blockOrg(u.store, u.org, { code: 'log_fork', stored: null, served: null, lh: null });
    expect(await openProfile(u.store, u.org, textScope(u.org, null), M1, other)).toBeNull();
    expect(await openProfile(u.store, 'other-org', textScope('other-org', null), M1, other)).toBeNull();
  });
});
