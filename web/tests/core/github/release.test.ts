// The release of the own GitHub connection to workgroups (KONZEPT E-72 point 1B, ADR-636): the primary `github`
// record opened, its release replaced, sealed again under the newest own CK as the user with `expected_version`, a
// concurrent version changed once more and never overwritten, the settings state read again.
import { describe, expect, it } from 'vitest';
import { bodyJson, parseJson } from '../../../src/core/encoding/json';
import { newHeader, openCredential, sealCredential } from '../../../src/core/crypto/credential';
import type { Sealed } from '../../../src/core/crypto/signed';
import {
  MAX_GITHUB_WGS,
  moveGithubRelease,
  ReleaseNotMoved,
  releaseGithub,
  releaseOf,
} from '../../../src/core/github/release';
import { HubError } from '../../../src/core/net/signedFetch';
import { setGithubNotMoved } from '../../../src/core/store/slices/githubIdentities';
import { setLog } from '../../../src/core/store/slices/orgs';
import { actor, type Actor } from '../log/world';
import { taskWorld, type TaskWorld } from '../tasks/world';

const ID = '0190f000-0000-7000-8000-0000000000c1';
const WG2 = '0190f000-0000-7000-8000-0000000000b2';
const BODY = {
  token: 'gho_not_real',
  login: 'octo-cat',
  user_id: 42,
  scopes: [],
  created_at: '2026-11-21T12:00:00.000Z',
};

interface Hub {
  stored: Sealed | null;
  failPut: HubError[];
  failGet: HubError | null;
}

async function seal(t: TaskWorld, author: Actor, body: unknown, version: number): Promise<Sealed> {
  const header = newHeader({
    id: ID,
    owner: t.me.id,
    kind: 'github',
    version,
    epoch: 1,
    author: author.id,
    ts: '2026-11-21T12:00:00.000Z',
  });
  return sealCredential(t.credKey, header, bodyJson(body), author.identity.sig.privateKey);
}

async function world(): Promise<{ t: TaskWorld; hub: Hub; device: Actor }> {
  const t = await taskWorld();
  const device = await actor('gh-device');
  await t.world.admitDevice(t.me, device, [t.wg]);
  setLog(t.store, t.org, t.world.log!);
  const hub: Hub = { stored: await seal(t, device, BODY, 1), failPut: [], failGet: null };
  t.client.on('GET /v1/wraps', () => ({ wraps: [t.credWrap] }));
  t.client.on('GET /v1/me/credentials', () => ({ credentials: hub.stored === null ? [] : [{ kind: 'github' }] }));
  t.client.on('GET /v1/me/credentials/github', () => {
    if (hub.failGet !== null) throw hub.failGet;
    if (hub.stored === null) throw new HubError('not_found', 404);
    return { record: hub.stored };
  });
  t.client.on('PUT /v1/me/credentials/github', (body) => {
    const failed = hub.failPut.shift();
    if (failed !== undefined) throw failed;
    const sent = body as { record: Sealed; expected_version: number };
    if (sent.expected_version !== hub.stored!.header.version) throw new HubError('version_conflict', 409);
    hub.stored = sent.record;
    return { version: sent.record.header.version };
  });
  return { t, hub, device };
}

async function opened(t: TaskWorld, hub: Hub): Promise<Record<string, unknown>> {
  return parseJson(await openCredential(t.credKey, hub.stored!, t.me.identity.sig.publicKey)) as Record<
    string,
    unknown
  >;
}

describe('releaseGithub', () => {
  it('releases the connection to workgroups and to none, sealed again as the user', async () => {
    const { t, hub } = await world();
    await releaseGithub(t.context, [WG2, t.wg, WG2]);
    const release = [WG2, t.wg].sort();
    expect(hub.stored!.header).toMatchObject({ id: ID, kind: 'github', version: 2, epoch: 1, author: t.me.id });
    expect(await opened(t, hub)).toEqual({ ...BODY, use: { wgs: release } });
    expect(t.client.of('PUT /v1/me/credentials/github')[0]!.body).toMatchObject({ expected_version: 1 });
    expect(t.store.getState().github).toMatchObject({ status: 'connected', version: 2, wgs: release });
    await releaseGithub(t.context, []);
    expect(await opened(t, hub)).toEqual(BODY);
    expect(t.store.getState().github).toMatchObject({ version: 3, wgs: [] });
    expect(JSON.stringify(t.client.calls.map((call) => call.body))).not.toContain('gho_not_real');
  });

  it.each(['in time', 'after a sign-out'])('settles only the note of its own person (%s)', async (when) => {
    const { t } = await world();
    const note = { wgs: [WG2], promoted: true };
    setGithubNotMoved(t.store, note);
    t.client.on('PUT /v1/me/credentials/github', () => {
      if (when === 'after a sign-out') {
        // the person signs out while the hub answers, and the next one has a note of their own
        t.store.reset();
        setGithubNotMoved(t.store, note);
      }
      return { version: 2 };
    });
    // what is read again afterwards is another matter: the next person's store may hold no user yet
    await releaseGithub(t.context, [t.wg]).catch(() => undefined);
    expect(t.client.of('PUT /v1/me/credentials/github')).toHaveLength(1);
    expect(t.store.getState().githubIdentities.notMoved).toEqual(when === 'in time' ? null : note);
  });

  it('changes a version written meanwhile once more and never overwrites it with the older body', async () => {
    const { t, hub, device } = await world();
    hub.failPut = [new HubError('version_conflict', 409)];
    await releaseGithub(t.context, [t.wg]);
    expect(t.client.of('PUT /v1/me/credentials/github')).toHaveLength(2);
    expect(await opened(t, hub)).toEqual({ ...BODY, use: { wgs: [t.wg] } });
    // a reconnect between the opening and the write: the newer body is the one released
    hub.stored = await seal(t, device, { ...BODY, login: 'octo-new' }, 5);
    hub.failPut = [new HubError('epoch_stale', 409)];
    await releaseGithub(t.context, [WG2]);
    expect(await opened(t, hub)).toEqual({ ...BODY, login: 'octo-new', use: { wgs: [WG2] } });
    hub.failPut = [new HubError('version_conflict', 409), new HubError('version_conflict', 409)];
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'version_conflict' });
    hub.failPut = [new HubError('forbidden', 403)];
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'forbidden' });
  });

  it("settles a release a move left off, never the next person's after a sign-out", async () => {
    const { t, hub } = await world();
    const left = { wgs: [WG2], promoted: true };
    const notMoved = () => t.store.getState().githubIdentities.notMoved;
    setGithubNotMoved(t.store, left);
    await releaseGithub(t.context, [WG2]);
    expect(notMoved()).toBeNull();
    t.client.on('PUT /v1/me/credentials/github', (body) => {
      // a sign-out while the release is written; the next person's store holds a release left off
      t.store.reset();
      setGithubNotMoved(t.store, left);
      hub.stored = (body as { record: Sealed }).record;
      return { version: hub.stored.header.version };
    });
    await releaseGithub(t.context, [t.wg]);
    expect(notMoved()).toEqual(left);
  });

  it('refuses a bad release, a missing or unreadable record, missing keys and an unknown user', async () => {
    const { t, hub } = await world();
    await expect(releaseGithub(t.context, ['x'])).rejects.toMatchObject({ code: 'invalid_argument' });
    const many = Array.from(
      { length: MAX_GITHUB_WGS + 1 },
      (_, i) => `0190f000-0000-7000-8000-0000000001${String(i).padStart(2, '0')}`,
    );
    expect(() => releaseOf(many)).toThrow();
    expect(releaseOf(many.slice(0, MAX_GITHUB_WGS))).toHaveLength(MAX_GITHUB_WGS);
    hub.failGet = new HubError('unavailable', 503);
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'unavailable' });
    hub.failGet = null;
    const kept = hub.stored;
    hub.stored = null;
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'not_found' });
    t.client.on('GET /v1/me/credentials/github', () => null);
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'header_invalid' });
    t.client.on('GET /v1/me/credentials/github', () => ({ record: kept }));
    // no own CK at all: the record does not open
    t.client.on('GET /v1/wraps', () => ({ wraps: [] }));
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'epoch_stale' });
    // the record opens with the CK of its epoch (the first read of the wraps), but no own CK is left to seal it again
    let reads = 0;
    t.client.on('GET /v1/wraps', () => ({ wraps: reads++ === 0 ? [t.credWrap] : [] }));
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'epoch_stale' });
    expect(reads).toBe(2);
    t.store.update('me', (me) => ({ ...me, identity: null }));
    await expect(releaseGithub(t.context, [])).rejects.toMatchObject({ code: 'unauthorized' });
    expect(t.client.of('PUT /v1/me/credentials/github')).toHaveLength(0);
  });
});

describe('moveGithubRelease', () => {
  const OTHER = '0190f000-0000-7000-8000-0000000000c2';

  it('takes the release off the record that stops being primary and gives it to the new one', async () => {
    const { t, hub, device } = await world();
    await releaseGithub(t.context, [t.wg]);
    let demoted: Record<string, unknown> | null = null;
    await moveGithubRelease(t.context, OTHER, async () => {
      demoted = await opened(t, hub);
      hub.stored = await seal(t, device, { ...BODY, login: 'octo-two' }, 7); // the hub now names the other record
    });
    expect(demoted).toEqual(BODY); // a demoted record keeps no release (Review 2 at 7096cef)
    expect(await opened(t, hub)).toEqual({ ...BODY, login: 'octo-two', use: { wgs: [t.wg] } });
  });

  it('reads nothing back while it moves the release, so a failed read is no failed write', async () => {
    const { t, hub, device } = await world();
    await releaseGithub(t.context, [t.wg]);
    t.client.on('GET /v1/me/credentials', () => {
      throw new HubError('unavailable', 503);
    });
    await moveGithubRelease(t.context, OTHER, async () => {
      hub.stored = await seal(t, device, { ...BODY, login: 'octo-two' }, 7);
    });
    expect(await opened(t, hub)).toEqual({ ...BODY, login: 'octo-two', use: { wgs: [t.wg] } });
  });

  it('names the workgroups when the release cannot be given to the new primary record', async () => {
    const { t, hub, device } = await world();
    await releaseGithub(t.context, [t.wg]);
    const moved = moveGithubRelease(t.context, OTHER, async () => {
      hub.stored = await seal(t, device, { ...BODY, login: 'octo-two' }, 7);
      hub.failPut = [new HubError('forbidden', 403)];
    });
    await expect(moved).rejects.toBeInstanceOf(ReleaseNotMoved);
    await expect(moved).rejects.toMatchObject({ code: 'github_release_not_moved', wgs: [t.wg] });
  });

  it('names the workgroups when the release cannot be given back after a refused promotion', async () => {
    const { t, hub } = await world();
    await releaseGithub(t.context, [t.wg]);
    const refused = async (): Promise<void> => {
      hub.failPut = [new HubError('forbidden', 403)]; // the give-back is refused as well
      throw new HubError('not_found', 404);
    };
    await expect(moveGithubRelease(t.context, OTHER, refused)).rejects.toMatchObject({
      code: 'github_release_not_given_back',
      wgs: [t.wg],
      promoted: false,
    });
  });

  it('promotes nothing when the key of the primary record cannot be read for a fault of the hub', async () => {
    const { t } = await world();
    await releaseGithub(t.context, [t.wg]);
    t.client.on('GET /v1/wraps', () => {
      throw new HubError('unavailable', 503);
    });
    let promoted = 0;
    const promote = async (): Promise<void> => {
      promoted += 1;
    };
    await expect(moveGithubRelease(t.context, OTHER, promote)).rejects.toMatchObject({ code: 'unavailable' });
    expect(promoted).toBe(0);
  });

  it('gives the release back to the record that stays primary when the promotion is refused', async () => {
    const { t, hub } = await world();
    await releaseGithub(t.context, [t.wg]);
    const refused = async (): Promise<void> => {
      throw new HubError('not_found', 404);
    };
    await expect(moveGithubRelease(t.context, OTHER, refused)).rejects.toMatchObject({ code: 'not_found' });
    expect(await opened(t, hub)).toEqual({ ...BODY, use: { wgs: [t.wg] } });
  });

  it('only promotes when nothing is released, the record is primary already or none opens', async () => {
    const { t, hub } = await world();
    let promoted = 0;
    const promote = async (): Promise<void> => {
      promoted += 1;
    };
    await moveGithubRelease(t.context, OTHER, promote); // no release
    await releaseGithub(t.context, [t.wg]);
    const puts = t.client.of('PUT /v1/me/credentials/github').length;
    await moveGithubRelease(t.context, ID, promote); // primary already
    t.client.on('GET /v1/me/credentials/github', () => null);
    await moveGithubRelease(t.context, OTHER, promote); // an answer without a record: none opens
    t.client.on('GET /v1/me/credentials/github', () => {
      throw new HubError('not_found', 404);
    });
    await moveGithubRelease(t.context, OTHER, promote); // no primary record
    expect(promoted).toBe(4);
    expect(t.client.of('PUT /v1/me/credentials/github')).toHaveLength(puts);
    // the release cannot be read for a fault of the hub: nothing is promoted (the demoted record would keep it)
    hub.failGet = new HubError('unavailable', 503);
    t.client.on('GET /v1/me/credentials/github', () => {
      throw hub.failGet;
    });
    await expect(moveGithubRelease(t.context, OTHER, promote)).rejects.toMatchObject({ code: 'unavailable' });
    expect(promoted).toBe(4);
  });
});
