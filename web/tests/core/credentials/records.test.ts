// U-WEB-credentials (WEB-10): credential records built under the current CK (against the vectors of
// contracts/vectors/credential.json), the strict bodies of contracts/credentials/, opening with the author and epoch
// rules, put with expected_version and the stored ID, delete and the list in the `credentials` slice.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { uuid7 } from '../../../src/core/encoding/ids';
import { parseJson } from '../../../src/core/encoding/json';
import { formatTime } from '../../../src/core/encoding/time';
import { openCredential } from '../../../src/core/crypto/credential';
import type { Sealed } from '../../../src/core/crypto/signed';
import { openOwnerAddress } from '../../../src/core/crypto/subaddress';
import { Secret } from '../../../src/core/crypto/secret';
import {
  currentKey,
  deleteCredential,
  fetchRecord,
  isCredentialKind,
  listCredentials,
  loadCredentials,
  loginEndOf,
  openRecord,
  ownKeys,
  putCredential,
  sealRecord,
  storeCredential,
  summarize,
  validBody,
} from '../../../src/core/credentials/records';
import { HubError } from '../../../src/core/net/signedFetch';
import { RequestError } from '../../../src/core/requests/client';
import { createStore } from '../../../src/core/store';
import {
  beginCredentials,
  dismissCredentialRotation,
  MAX_NOTICES,
  noteCredentialRotation,
  setCredentials,
} from '../../../src/core/store/slices/credentials';
import { setProfile } from '../../../src/core/store/slices/me';
import { SUBSCRIPTION_KINDS } from '../../../src/core/subscriptions/kinds';
import { actor as vectorActor } from '../crypto/helpers';
import { VECTOR_FILES } from '../crypto/vector-suite';
import { actor, TS } from '../log/world';
import { FORMS_SECRETS, LATER_FIELDS, MAILBOX_FORMS } from './mailbox-forms';
import {
  API_KEY,
  credWorld,
  type CredWorld,
  GITHUB,
  LOGIN_TOKEN,
  MAILBOX,
  seed,
  selfWrap,
  storedRecord,
  SUBSCRIPTION,
} from './world';

const codeOf = async (run: () => Promise<unknown>): Promise<string> => {
  try {
    await run();
  } catch (error) {
    return (error as { code: string }).code;
  }
  return 'none';
};

/** A further organization of the user whose log the browser does not hold, and its default workgroup. */
const ORG = '0190f000-0000-7000-8000-0000000000d1';
const WG = '0190f000-0000-7000-8000-0000000000d2';

/** A login of each kind, with the address of its account. */
const NEW_LOGIN = {
  claude_subscription: SUBSCRIPTION,
  openai_subscription: { token: 'program-token', email: 'program@example.com' },
} as const;

describe('sealRecord', () => {
  it('builds the record of the vector byte for byte', async () => {
    const data = VECTOR_FILES.credential;
    const record = data.record;
    const alice = await vectorActor('alice');
    const salt = b64uDecode(record.header.salt);
    const nonce = b64uDecode(record.header.nonce);
    const built = await sealRecord({
      id: record.header.id,
      owner: record.header.owner,
      kind: 'github',
      version: record.header.version,
      epoch: record.header.epoch,
      author: record.header.author,
      ts: record.header.ts,
      key: Secret.of(b64uDecode(data.cred_key)),
      body: parseJson(new TextEncoder().encode(data.body_json)),
      signer: alice.sig.privateKey,
      saltNonce: [salt, nonce],
    });
    expect(built).toEqual(record);
  });

  it('refuses a body the kind does not allow', async () => {
    const alice = await vectorActor('alice');
    const code = await codeOf(() =>
      sealRecord({
        id: '0190f000-0000-7000-8000-000000000001',
        owner: '0190f000-0000-7000-8000-000000000002',
        kind: 'anthropic_api_key',
        version: 1,
        epoch: 1,
        author: '0190f000-0000-7000-8000-000000000002',
        ts: TS,
        key: Secret.random(),
        body: { key: 'has space' },
        signer: alice.sig.privateKey,
      }),
    );
    expect(code).toBe('params_invalid');
  });
});

describe('bodies', () => {
  it('accepts exactly the contract bodies', () => {
    expect(validBody('anthropic_api_key', API_KEY)).toBe(true);
    expect(validBody('anthropic_api_key', { key: '' })).toBe(false);
    expect(validBody('anthropic_api_key', { key: 'a', extra: 1 })).toBe(false);
    expect(validBody('anthropic_api_key', 'x')).toBe(false);
    expect(validBody('mailbox', MAILBOX)).toBe(true);
    for (const broken of [
      { imap_host: 'bad host' },
      { imap_port: 0 },
      { imap_port: 70000 },
      { imap_port: 1.5 },
      { imap_user: '' },
      { imap_user: 7 },
      { imap_password: '' },
      { imap_password: 'x'.repeat(1025) },
      { imap_password: '😀'.repeat(1025) },
      { imap_password: 3 },
      { email: 'not-an-email' },
      { imap_host: 3 },
    ]) {
      expect(validBody('mailbox', { ...MAILBOX, ...broken })).toBe(false);
    }
    expect(validBody('mailbox', { ...MAILBOX, extra: 1 })).toBe(false);
    // the contract counts code points, not UTF-16 units
    expect(validBody('mailbox', { ...MAILBOX, imap_password: '😀'.repeat(1000) })).toBe(true);
    expect(validBody('claude_subscription', SUBSCRIPTION)).toBe(true);
    expect(validBody('claude_subscription', { ...SUBSCRIPTION, email: null })).toBe(true);
    expect(validBody('claude_subscription', { ...SUBSCRIPTION, email: 'x' })).toBe(false);
    expect(validBody('claude_subscription', { ...SUBSCRIPTION, kind: 'oauth' })).toBe(false);
    expect(validBody('claude_subscription', { ...SUBSCRIPTION, token: 7 })).toBe(false);
    // the login token of the local Claude Code login (ADR-056 section 7), with its expiry
    expect(validBody('claude_subscription', LOGIN_TOKEN)).toBe(true);
    expect(validBody('claude_subscription', { ...LOGIN_TOKEN, expires_at: '2026-11-23' })).toBe(false);
    expect(validBody('claude_subscription', { ...LOGIN_TOKEN, expires_at: 7 })).toBe(false);
    expect(validBody('claude_subscription', { ...LOGIN_TOKEN, extra: 1 })).toBe(false);
    expect(validBody('claude_subscription', { ...SUBSCRIPTION, kind: 'login_token' })).toBe(true);
    // what a device stored and what its owner wrote, as the contract allows it
    const device = { refresh_token: 'renewal-not-real', scopes: ['user:profile'], subscription_type: 'max' };
    const words = { name: 'Seat', note: 'team', use: { pool: false, orgs: [] }, mailbox: MAILBOX };
    expect(validBody('claude_subscription', { ...LOGIN_TOKEN, ...device, ...words, kind: 'oauth_login' })).toBe(true);
    expect(validBody('claude_subscription', { ...SUBSCRIPTION, mailbox: { imap_port: 993 } })).toBe(false);
    expect(validBody('github', GITHUB)).toBe(true);
    expect(validBody('github', { ...GITHUB, created_at: 'yesterday' })).toBe(false);
    expect(isCredentialKind('mailbox')).toBe(true);
    expect(isCredentialKind('ssh')).toBe(false);
  });

  it("accepts the label, the note, the address and the logged-out state of the second program's login", () => {
    const valid = (body: unknown) => validBody('openai_subscription', body);
    expect(valid({ relogin: 'logged_out', name: 'Second', note: 'for reviews', email: 'two@example.com' })).toBe(true);
    // the contract counts code points, not UTF-16 units
    expect(valid({ relogin: 'renewal_refused', name: '😀'.repeat(64), note: 'x'.repeat(500) })).toBe(true);
    // whom it also serves, in the form of the first program's body (ADR-1882 as amended on 2026-12-27)
    const org = '0190f000-0000-7000-8000-0000000000d1';
    expect(valid({ relogin: 'logged_out', use: { pool: true, orgs: [org] } })).toBe(true);
    for (const wrong of [
      { relogin: 'other' },
      { name: '' },
      { name: 7 },
      { name: 'x'.repeat(65) },
      { name: 'a\nb' },
      { note: 'x'.repeat(501) },
      { email: 'no address' },
      { label: 'x' },
      { use: { pool: true } },
      { use: { pool: false, orgs: [org, org] } },
    ])
      expect(valid({ relogin: 'logged_out', ...wrong })).toBe(false);
  });

  it.each([
    ['claude_subscription', { ...SUBSCRIPTION, kind: 'oauth_login', refresh_token: 'refresh-not-real' }],
    ['openai_subscription', { token: 'program-token', kind: 'oauth_login', refresh_token: 'refresh-not-real' }],
  ] as const)('accepts a full login with its own name, note, use and mailbox (%s)', async (kind, login) => {
    // the primary record of either provider: a refusal here would keep the rotation of the credential key from it
    const body = { ...login, name: 'Mine', note: 'n', use: { pool: false, orgs: [] }, mailbox: MAILBOX };
    expect(validBody(kind, body)).toBe(true);
    expect(validBody(kind, { ...body, extra: 1 })).toBe(false);
    expect(validBody(kind, { ...body, mailbox: { ...MAILBOX, imap_port: 0 } })).toBe(false);
    const t = await credWorld();
    const keys = await ownKeys(t.context, t.me.id, t.me.identity);
    const opened = await openRecord(t.context, kind, await storedRecord(t, kind, body), keys);
    expect(opened.body).toEqual(body);
    expect(opened.summary).toMatchObject({ kind, origin: 'oauth_login', mailbox: true });
    expect(JSON.stringify(opened.summary)).not.toContain('refresh-not-real');
  });

  it.each(SUBSCRIPTION_KINDS)('reads the end of a login where its record names one (%s)', (kind) => {
    const login = { ...NEW_LOGIN[kind], login_ends_at: TS };
    expect(validBody(kind, login)).toBe(true);
    expect(loginEndOf(login)).toBe(Date.parse(TS));
    expect(loginEndOf(NEW_LOGIN[kind])).toBeNull();
    // a refused renewal keeps the time, to compare it with that of the refusal; after a logout it says nothing any more
    expect(loginEndOf({ relogin: 'renewal_refused', login_ends_at: TS })).toBe(Date.parse(TS));
    expect(loginEndOf({ relogin: 'logged_out', login_ends_at: TS })).toBeNull();
    for (const wrong of ['soon', '2026-11-23', 7, null]) {
      expect(validBody(kind, { ...login, login_ends_at: wrong })).toBe(false);
      expect(loginEndOf({ ...login, login_ends_at: wrong })).toBeNull();
    }
  });

  it('summarizes without any secret', () => {
    expect(summarize('github', GITHUB)).toEqual({ kind: 'github', login: 'octo-cat' });
    expect(summarize('anthropic_api_key', API_KEY)).toEqual({ kind: 'anthropic_api_key' });
    expect(summarize('claude_subscription', SUBSCRIPTION)).toEqual({
      kind: 'claude_subscription',
      email: 'claude@example.com',
      origin: 'setup_token',
      expiresAt: null,
      relogin: null,
    });
    expect(summarize('claude_subscription', LOGIN_TOKEN)).toEqual({
      kind: 'claude_subscription',
      email: null,
      origin: 'login_token',
      expiresAt: '2026-11-23T20:00:00.000Z',
      relogin: null,
    });
    // logged out: the owner's words stay, the token does not
    expect(summarize('claude_subscription', { email: null, kind: 'oauth_login', name: 'Seat' })).toMatchObject({
      origin: 'oauth_login',
      relogin: 'logged_out',
    });
    const program = { token: 'program-token-not-real', expires_at: '2026-12-31T12:00:00.000Z' };
    expect(summarize('openai_subscription', { ...program, email: 'own@example.com' })).toEqual({
      kind: 'openai_subscription',
      email: 'own@example.com',
      origin: 'pasted_token',
      expiresAt: '2026-12-31T12:00:00.000Z',
      relogin: null,
    });
    expect(summarize('openai_subscription', { kind: 'oauth_login', relogin: 'logged_out' })).toEqual({
      kind: 'openai_subscription',
      email: null,
      origin: 'oauth_login',
      expiresAt: null,
      relogin: 'logged_out',
    });
    // what a logout writes: the owner's words, the address and the reason; nothing says where the login came from
    const kept = { relogin: 'logged_out', email: 'own@example.com', name: 'Second' };
    expect(validBody('openai_subscription', kept)).toBe(true);
    expect(summarize('openai_subscription', kept)).toEqual({
      kind: 'openai_subscription',
      email: 'own@example.com',
      origin: null,
      expiresAt: null,
      relogin: 'logged_out',
    });
    expect(summarize('mailbox', MAILBOX)).toEqual({
      kind: 'mailbox',
      email: 'claude@example.com',
      host: 'imap.example.com',
    });
    expect(JSON.stringify(summarize('mailbox', MAILBOX))).not.toContain('password');
  });
});

describe('ownKeys', () => {
  it('opens the own self-wraps newest first and skips foreign, broken and duplicate ones', async () => {
    const t = await credWorld();
    const two = Secret.of(new Uint8Array(32).fill(9));
    const other = await actor('other-user');
    const good = await selfWrap(t, 2, two, '2026-11-21T12:30:00.000Z');
    t.hub.wraps.push(
      good,
      { ...good },
      { ...good, epoch: 3, wrap: good.wrap }, // signature over epoch 2: refused
      { ...good, wrapped_by: other.id },
      { ...good, recipient_id: other.id },
      { ...good, scope: 'wg' },
      { ...good, scope_id: other.id },
      { ...good, epoch: 0 },
      { ...good, epoch: 'x' },
      { ...good, wrap: 7 },
      'junk' as never,
      { ...(await selfWrap(t, 4, two, 'not a time')), sig: good.sig },
    );
    const keys = await ownKeys(t.context, t.me.id, t.me.identity);
    expect(keys.map((key) => [key.epoch, key.createdAt])).toEqual([
      [2, Date.parse('2026-11-21T12:30:00.000Z')],
      [1, Date.parse('2026-11-21T11:00:00.000Z')],
    ]);
    const plain = await selfWrap(t, 5, two, null);
    t.client.on('GET /v1/wraps', () => ({ wraps: [plain] }));
    expect((await currentKey(t.context, t.me.id, t.me.identity)).createdAt).toBeNull();
    t.client.on('GET /v1/wraps', () => ({}));
    expect(await codeOf(() => currentKey(t.context, t.me.id, t.me.identity))).toBe('epoch_stale');
  });
});

describe('openRecord', () => {
  it('opens records of the user and of entitled devices and refuses everything else', async () => {
    const t = await credWorld();
    const keys = await ownKeys(t.context, t.me.id, t.me.identity);
    const own = await storedRecord(t, 'anthropic_api_key', API_KEY);
    expect(await openRecord(t.context, 'anthropic_api_key', own, keys)).toMatchObject({
      body: API_KEY,
      summary: { kind: 'anthropic_api_key' },
      header: { author: t.me.id, version: 1 },
    });
    const byDevice = await storedRecord(t, 'claude_subscription', SUBSCRIPTION, { author: t.device });
    expect((await openRecord(t.context, 'claude_subscription', byDevice, keys)).summary).toEqual({
      kind: 'claude_subscription',
      email: 'claude@example.com',
      origin: 'setup_token',
      expiresAt: null,
      relogin: null,
    });
    const stranger = await actor('stranger');
    const foreign = await storedRecord(t, 'anthropic_api_key', API_KEY, { author: stranger });
    expect(await codeOf(() => openRecord(t.context, 'anthropic_api_key', foreign, keys))).toBe('author_not_writer');
    expect(await codeOf(() => openRecord(t.context, 'mailbox', own, keys))).toBe('header_invalid');
    expect(await codeOf(() => openRecord(t.context, 'anthropic_api_key', 'junk', keys))).toBe('header_invalid');
    expect(await codeOf(() => openRecord(t.context, 'anthropic_api_key', { header: 'x' }, keys))).toBe(
      'header_invalid',
    );
    const later = await storedRecord(t, 'anthropic_api_key', API_KEY, { epoch: 2 });
    expect(await codeOf(() => openRecord(t.context, 'anthropic_api_key', later, keys))).toBe('epoch_stale');
    const odd = await storedRecord(t, 'anthropic_api_key', { key: 'a', note: 'b' });
    expect(await codeOf(() => openRecord(t.context, 'anthropic_api_key', odd, keys))).toBe('params_invalid');
    // a login of either provider may hold more than its contract, but it is an object
    for (const kind of SUBSCRIPTION_KINDS) {
      const list = await storedRecord(t, kind, [SUBSCRIPTION]);
      expect(await codeOf(() => openRecord(t.context, kind, list, keys))).toBe('params_invalid');
    }
    const tampered = { ...own, ct: own.ct.slice(0, -2) + (own.ct.endsWith('AA') ? 'BA' : 'AA') };
    expect(await codeOf(() => openRecord(t.context, 'anthropic_api_key', tampered, keys))).toBe('signature_invalid');
    const viaAuthors = await openRecord(t.context, 'anthropic_api_key', foreign, keys, () =>
      stranger.identity.sigPublic(),
    );
    expect(viaAuthors.body).toEqual(API_KEY);
  });

  it('needs a signed-in user', async () => {
    const t = await credWorld();
    const record = await storedRecord(t, 'anthropic_api_key', API_KEY);
    const bare = { ...t.context, store: createStore() };
    expect(await codeOf(() => openRecord(bare, 'anthropic_api_key', record, []))).toBe('unauthorized');
    expect(await codeOf(() => loadCredentials(bare))).toBe('unauthorized');
    expect(await codeOf(() => putCredential(bare, 'anthropic_api_key', API_KEY))).toBe('unauthorized');
  });
});

describe('list and fetch', () => {
  it('lists sorted by kind and refuses malformed answers', async () => {
    const t = await credWorld();
    await seed(t, 'mailbox', MAILBOX);
    await seed(t, 'github', GITHUB, { author: t.device });
    expect((await listCredentials(t.context)).map((item) => item.kind)).toEqual(['github', 'mailbox']);
    for (const answer of [
      null,
      {},
      { credentials: [{ kind: 'ssh', version: 1, epoch: 1, updated_at: TS }] },
      { credentials: [{ kind: 'github', version: 0, epoch: 1, updated_at: TS }] },
      { credentials: [{ kind: 'github', version: 1, epoch: 0, updated_at: TS }] },
      { credentials: [{ kind: 'github', version: 1, epoch: 1, updated_at: 3 }] },
      { credentials: ['x'] },
    ]) {
      t.client.on('GET /v1/me/credentials', () => answer);
      expect(await codeOf(() => listCredentials(t.context))).toBe('unavailable');
    }
  });

  it('fetches a record, null when there is none, and passes other failures on', async () => {
    const t = await credWorld();
    expect(await fetchRecord(t.context, 'mailbox')).toBeNull();
    t.client.on('GET /v1/me/credentials/mailbox', () => 'junk');
    expect(await fetchRecord(t.context, 'mailbox')).toBeNull();
    t.client.on('GET /v1/me/credentials/mailbox', () => ({}));
    expect(await fetchRecord(t.context, 'mailbox')).toBeNull();
    t.client.on('GET /v1/me/credentials/mailbox', () => {
      throw new HubError('unavailable', 503);
    });
    expect(await codeOf(() => fetchRecord(t.context, 'mailbox'))).toBe('unavailable');
  });
});

describe('loadCredentials', () => {
  it.each(SUBSCRIPTION_KINDS)(
    'opens every record into the slice, keeps an unverifiable %s with its code',
    async (kind) => {
      const t = await credWorld();
      expect(await loadCredentials(t.context)).toEqual([]);
      expect(t.client.of('GET /v1/wraps')).toHaveLength(0);
      await seed(t, 'github', GITHUB, { author: t.device });
      await seed(t, 'anthropic_api_key', API_KEY);
      const stranger = await actor('stranger');
      await seed(t, 'mailbox', MAILBOX, { author: stranger });
      t.hub.records.set(kind, { ...t.hub.records.get('mailbox')!, record: 'junk' as never });
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
      const entries = await loadCredentials(t.context);
      expect(entries).toEqual([
        expect.objectContaining({ kind: 'github', status: 'verified', summary: { kind: 'github', login: 'octo-cat' } }),
        expect.objectContaining({ kind: 'anthropic_api_key', status: 'verified', code: null }),
        expect.objectContaining({ kind, status: 'unverifiable', code: 'header_invalid' }),
        expect.objectContaining({ kind: 'mailbox', status: 'unverifiable', code: 'author_not_writer', summary: null }),
      ]);
      expect(t.store.getState().credentials.entries).toEqual(entries);
      expect(JSON.stringify(t.store.getState())).not.toContain(API_KEY.key);
    },
  );

  it('skips a record deleted in between, reports a non-protocol failure as unavailable and passes hub errors on', async () => {
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', API_KEY);
    t.client.on('GET /v1/me/credentials/anthropic_api_key', () => {
      throw new HubError('not_found', 404);
    });
    expect(await loadCredentials(t.context)).toEqual([]);
    t.client.on('GET /v1/me/credentials/anthropic_api_key', () => ({
      record: { header: { owner: t.me.id, kind: 'anthropic_api_key', author: t.me.id }, ct: 1, sig: 2 },
    }));
    const [entry] = await loadCredentials(t.context);
    expect(entry).toMatchObject({ status: 'unverifiable' });
    t.client.on('GET /v1/wraps', () => {
      throw new HubError('rate_limited', 429);
    });
    expect(await codeOf(() => loadCredentials(t.context))).toBe('rate_limited');
    t.client.on('GET /v1/wraps', () => ({ wraps: t.hub.wraps }));
    const original = t.context.store.getState().me.identity!;
    const broken = Object.create(original) as typeof original;
    Object.defineProperty(broken, 'sigPublic', {
      value: () => {
        throw new TypeError('boom');
      },
    });
    t.context.store.update('me', (me) => ({ ...me, identity: broken }));
    t.client.on('GET /v1/me/credentials/anthropic_api_key', () => ({
      record: t.hub.records.get('anthropic_api_key')!.record,
    }));
    const [failed] = await loadCredentials(t.context);
    expect(failed).toMatchObject({ status: 'unverifiable', code: 'unavailable' });
  });

  it('writes nothing after a sign-out', async () => {
    const t = await credWorld();
    await seed(t, 'anthropic_api_key', API_KEY);
    t.client.on('GET /v1/me/credentials', () => {
      t.store.reset();
      return t.hub.list();
    });
    const identity = t.me.identity;
    t.client.on('GET /v1/wraps', () => ({ wraps: t.hub.wraps }));
    // the reset clears the user: the open step needs it, so the record is reported unverifiable but not stored
    await loadCredentials(t.context).catch(() => undefined);
    expect(t.store.getState().credentials.entries).toBeNull();
    expect(identity).toBeTruthy();
  });

  describe.each(SUBSCRIPTION_KINDS)('of a %s while another read of it runs', (kind) => {
    const login = NEW_LOGIN[kind];
    const former = { ...login, email: 'former@example.com' };

    /** Two reads that overlap: `older` found the former login, `newer` the one stored since. Each waits for its answer. */
    async function overlapping(between: (t: CredWorld) => void = () => undefined) {
      const t = await credWorld();
      const answers: ((error?: HubError) => void)[] = [];
      t.client.on(`GET /v1/me/credentials/${kind}`, async () => {
        const { record } = t.hub.records.get(kind)!;
        const error = await new Promise<HubError | undefined>((resolve) => answers.push(resolve));
        if (error !== undefined) throw error;
        return { record };
      });
      const read = async (at: number) => {
        const entries = loadCredentials(t.context);
        await vi.waitFor(() => expect(answers).toHaveLength(at));
        return { entries, answer: answers[at - 1]! };
      };
      await seed(t, kind, former);
      const older = await read(1);
      between(t);
      await seed(t, kind, login, { version: 2 });
      const newer = await read(2);
      const shown = () => t.store.getState().credentials.entries?.map((entry) => entry.summary);
      return { t, older, newer, shown };
    }

    it('keeps what the newer one found, whichever ends last', async () => {
      const { older, newer, shown } = await overlapping();
      newer.answer();
      const found = await newer.entries;
      expect(shown()).toEqual([expect.objectContaining({ email: login.email })]);
      older.answer();
      // the overtaken one says what the newer one found
      expect(await older.entries).toEqual(found);
      expect(shown()).toEqual([expect.objectContaining({ email: login.email })]);
    });

    it('takes the older one while the newer one has no answer or fails, and then the next', async () => {
      const { t, older, newer, shown } = await overlapping();
      newer.answer(new HubError('unavailable', 503));
      expect(await codeOf(() => newer.entries)).toBe('unavailable');
      older.answer();
      await older.entries;
      expect(shown()).toEqual([expect.objectContaining({ email: former.email })]);
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
      await loadCredentials(t.context);
      expect(shown()).toEqual([expect.objectContaining({ email: login.email })]);
    });

    it('takes none of a former sign-in, and the first one of the next', async () => {
      const { older, newer, shown } = await overlapping((t) => {
        const { me, orgs } = t.store.getState();
        t.store.reset();
        t.store.update('me', () => me);
        t.store.update('orgs', () => orgs);
      });
      older.answer();
      await older.entries;
      expect(shown()).toBeUndefined();
      newer.answer();
      await newer.entries;
      expect(shown()).toEqual([expect.objectContaining({ email: login.email })]);
    });

    it('takes none begun for another person', async () => {
      const { t, older, newer, shown } = await overlapping();
      t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-0000000000ee' }));
      for (const read of [older, newer]) {
        read.answer();
        await read.entries;
      }
      expect(shown()).toBeUndefined();
    });
  });
});

describe('putCredential', () => {
  it('creates, then updates with the stored ID and version, readable with CK', async () => {
    const t = await credWorld();
    expect(await putCredential(t.context, 'anthropic_api_key', API_KEY)).toBe(1);
    const first = t.hub.records.get('anthropic_api_key')!;
    expect(first.record.header).toMatchObject({ owner: t.me.id, author: t.me.id, kind: 'anthropic_api_key', epoch: 1 });
    expect(t.client.of('PUT /v1/me/credentials/anthropic_api_key')[0]!.body).toMatchObject({ expected_version: 0 });
    expect(JSON.stringify(t.client.calls)).not.toContain(API_KEY.key);
    const opened = await openCredential(t.credKey, first.record, t.me.identity.sigPublic());
    expect(parseJson(opened)).toEqual(API_KEY);
    expect(await putCredential(t.context, 'anthropic_api_key', { key: 'sk-ant-second' })).toBe(2);
    const second = t.hub.records.get('anthropic_api_key')!;
    expect(second.record.header.id).toBe(first.record.header.id);
    expect(second.version).toBe(2);
  });

  it('stores no subscription without the address of its account and sends it sealed with the record', async () => {
    // ADR-1892 section 6e, both agent programs alike
    const t = await credWorld();
    const cases = [
      ['claude_subscription', { ...SUBSCRIPTION, email: null }, SUBSCRIPTION],
      ['openai_subscription', { token: 'program-token' }, { token: 'program-token', email: 'program@example.com' }],
    ] as const;
    for (const [kind, without, body] of cases) {
      t.client.on(`GET /v1/me/credentials/${kind}`, () => {
        throw new HubError('not_found', 404);
      });
      t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
      const put = `PUT /v1/me/credentials/${kind}`;
      expect(await codeOf(() => putCredential(t.context, kind, without))).toBe('address_required');
      expect(t.client.of(put)).toHaveLength(0);
      expect(await putCredential(t.context, kind, body)).toBe(1);
      const sent = t.client.of(put)[0]!.body as { record: Sealed; address: { epoch: number; sealed: string } };
      expect(JSON.stringify(sent)).not.toContain(body.email);
      const slot = { ownerId: t.me.id, epoch: sent.address.epoch, recordId: String(sent.record.header.id) };
      expect(await openOwnerAddress(t.credKey, slot, sent.address.sealed)).toBe(body.email);
    }
  });

  const LOGINS = [
    ['claude_subscription', SUBSCRIPTION],
    ['openai_subscription', { token: 'program-token', email: 'program@example.com' }],
  ] as const;

  it.each(LOGINS)('replaces only the record it read, at an older hub none (%s)', async (kind, body) => {
    const t = await credWorld();
    const [get, put] = [`GET /v1/me/credentials/${kind}`, `PUT /v1/me/credentials/${kind}`];
    t.client.on(get, () => ({ record: t.hub.records.get(kind)!.record }));
    const first = await seed(t, kind, body);
    const again: Sealed[] = [];
    t.client.on(put, async (sent) => {
      // deleted and created again since it was read: the same ID and the same version, another record
      if (again.length === 0) again.push(await seed(t, kind, body));
      if ((sent as { expected_sig?: string }).expected_sig !== t.hub.records.get(kind)!.record.sig)
        throw new HubError('version_conflict', 409);
      return t.hub.put(kind, sent as never);
    });
    expect(await codeOf(() => putCredential(t.context, kind, body))).toBe('subscription_replaced');
    const sigs = () => t.client.of(put).map((call) => (call.body as { expected_sig?: string }).expected_sig);
    expect(sigs()).toEqual([first.sig]);
    expect(t.hub.records.get(kind)!.record).toBe(again[0]);
    // asked for anew, it replaces the login that is there now
    expect(await putCredential(t.context, kind, body)).toBe(2);
    expect(sigs()).toEqual([first.sig, again[0]!.sig]);
    // a hub that does not know the field; at its refusal the record is created again once more
    const { sig } = t.hub.records.get(kind)!.record;
    let other: Sealed | null = null;
    t.client.on(put, async (sent) => {
      if (!('expected_sig' in (sent as object))) return t.hub.put(kind, sent as never);
      other = await seed(t, kind, body);
      throw new HubError('request_invalid', 400, { pointers: [''] });
    });
    expect(await codeOf(() => putCredential(t.context, kind, body))).toBe('signature_hub_outdated');
    expect(sigs().slice(2)).toEqual([sig]);
    expect(t.hub.records.get(kind)!.record).toBe(other);
    // a first login replaces nothing: it names no signature and is stored there
    t.hub.records.delete(kind);
    expect(await putCredential(t.context, kind, body)).toBe(1);
    expect(sigs().slice(3)).toEqual([undefined]);
  });

  it.each(LOGINS)('expects the version of the record it read, not the one of the list (%s)', async (kind, body) => {
    const t = await credWorld();
    await seed(t, kind, body, { version: 4 });
    const listed = t.hub.list();
    // stored again after the list was read: a list of version 4, a record of version 1
    await seed(t, kind, body);
    t.client.on('GET /v1/me/credentials', () => listed);
    t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
    t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
    expect(await putCredential(t.context, kind, body)).toBe(2);
    expect(t.client.of(`PUT /v1/me/credentials/${kind}`)).toHaveLength(1);
  });

  it.each(SUBSCRIPTION_KINDS)('gives the new login no permission the old one lacked (%s)', async (kind) => {
    const t = await credWorld();
    t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
    t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
    const login = NEW_LOGIN[kind];
    const nobody = { pool: false, orgs: [] };
    const own = { pool: false, orgs: [t.me.id] };
    const keys = await ownKeys(t.context, t.me.id, t.me.identity);
    const stored = () => openRecord(t.context, kind, t.hub.records.get(kind)!.record, keys);
    const serves = async () => !('ownSessions' in (await stored()).summary);
    const formers = [{ name: 'Seat' }, { note: 'n' }, { name: 'Seat', use: nobody }, { name: 'Seat', use: own }, {}];
    for (const former of formers) {
      await seed(t, kind, { ...login, ...former });
      const before = await serves();
      const said = { version: 2, ownSessions: before, replacedLogin: false };
      expect(await storeCredential(t.context, kind, login)).toEqual(said);
      expect(await serves()).toBe(before);
      // one with a name or a note that serves its owner without a use says so from now on; any other stays without
      const named = 'use' in former || Object.keys(former).length === 0 || !before ? {} : { use: own };
      expect((await stored()).body).toEqual({ ...login, ...former, ...named });
    }
    // the request itself names none: it would end the mark of the primary record
    const sent = t.client.of(`PUT /v1/me/credentials/${kind}`).map((call) => call.body as object);
    expect(sent.some((item) => 'use' in item)).toBe(false);
  });

  it.each(SUBSCRIPTION_KINDS)('says when a token replaces a login that renewed itself (%s)', async (kind) => {
    const t = await credWorld();
    t.client.on(`GET /v1/me/credentials/${kind}`, () => {
      const found = t.hub.records.get(kind);
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
    t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
    const token = NEW_LOGIN[kind];
    const full = { ...token, token: 'full-login', kind: 'oauth_login', refresh_token: 'renews-it' };
    const { refresh_token: _refresh, token: _token, ...ended } = full;
    const replaced = async (body: object) => (await storeCredential(t.context, kind, body)).replacedLogin;
    expect(await replaced(token)).toBe(false); // the first login of the account
    for (const [former, body, said] of [
      [full, token, true],
      [full, full, false],
      [{ ...ended, relogin: 'renewal_refused' }, token, false], // it did not renew itself any more
      [token, token, false],
    ] as const) {
      await seed(t, kind, former);
      expect(await replaced(body)).toBe(said);
    }
  });

  it.each(SUBSCRIPTION_KINDS)(
    'keeps the words and the mailbox of the login a new token replaces (%s)',
    async (kind) => {
      const t = await credWorld();
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
      t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
      const words = { name: 'Seat', note: 'team', mailbox: MAILBOX, use: { pool: false, orgs: [t.me.id] } };
      await seed(t, kind, { ...NEW_LOGIN[kind], ...words });
      const next = { ...NEW_LOGIN[kind], token: 'another-token', email: 'new@example.com' };
      expect(await putCredential(t.context, kind, next)).toBe(2);
      const stored = await openCredential(t.credKey, t.hub.records.get(kind)!.record, t.me.identity.sigPublic());
      expect(parseJson(stored)).toEqual({ ...next, ...words });
    },
  );

  it.each(SUBSCRIPTION_KINDS.flatMap((kind) => [[kind, false] as const, [kind, true] as const]))(
    'never replaces another login that took the place of the one it read (%s, older hub: %s)',
    async (kind, older) => {
      const t = await credWorld();
      const put = `PUT /v1/me/credentials/${kind}`;
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
      const first = await seed(t, kind, NEW_LOGIN[kind]);
      let another = first;
      t.client.on(put, async () => {
        // deleted, and another one stored, since it was read
        t.hub.records.delete(kind);
        another = await seed(t, kind, NEW_LOGIN[kind], { id: uuid7(Date.now()) });
        throw older
          ? new HubError('version_conflict', 409)
          : new HubError('request_invalid', 400, { pointers: ['/record/header/id'] });
      });
      expect(await codeOf(() => putCredential(t.context, kind, NEW_LOGIN[kind]))).toBe('subscription_replaced');
      expect(another.header.id).not.toBe(first.header.id);
      expect(t.hub.records.get(kind)!.record).toEqual(another);
      expect(t.client.of(put)).toHaveLength(1);
    },
  );

  it('retries once after a version conflict or a stale epoch', async () => {
    const t = await credWorld();
    let conflicts = 1;
    t.client.on('PUT /v1/me/credentials/mailbox', (body) => {
      if (conflicts-- > 0) throw new HubError('version_conflict', 409);
      return t.hub.put('mailbox', body as never);
    });
    expect(await putCredential(t.context, 'mailbox', MAILBOX)).toBe(1);
    expect(t.client.of('PUT /v1/me/credentials/mailbox')).toHaveLength(2);
    t.client.on('PUT /v1/me/credentials/mailbox', () => {
      throw new HubError('epoch_stale', 400);
    });
    expect(await codeOf(() => putCredential(t.context, 'mailbox', MAILBOX))).toBe('epoch_stale');
    t.client.on('PUT /v1/me/credentials/mailbox', () => {
      throw new HubError('forbidden', 403);
    });
    expect(await codeOf(() => putCredential(t.context, 'mailbox', MAILBOX))).toBe('forbidden');
    t.client.on('PUT /v1/me/credentials/mailbox', () => {
      throw new TypeError('network');
    });
    expect(await codeOf(() => putCredential(t.context, 'mailbox', MAILBOX))).toBeUndefined();
  });

  it('replaces no record of another kind that took the place of the one it read', async () => {
    const t = await credWorld();
    const put = 'PUT /v1/me/credentials/mailbox';
    // an older hub names a conflict, a newer one the other ID: one write each time, and the other record stays
    for (const refused of [
      new HubError('version_conflict', 409),
      new HubError('request_invalid', 400, { pointers: ['/record/header/id'] }),
    ]) {
      await seed(t, 'mailbox', MAILBOX);
      let another: Sealed | null = null;
      t.client.on(put, async () => {
        another = await seed(t, 'mailbox', MAILBOX, { id: uuid7(Date.now()) });
        throw refused;
      });
      const sent = t.client.of(put).length;
      expect(await codeOf(() => putCredential(t.context, 'mailbox', MAILBOX))).toBe('version_conflict');
      expect(t.client.of(put)).toHaveLength(sent + 1);
      expect(t.hub.records.get('mailbox')!.record).toBe(another);
    }
  });

  it('refuses invalid bodies and unexpected answers, and takes a fresh ID when the stored one is unreadable', async () => {
    const t = await credWorld();
    expect(await codeOf(() => putCredential(t.context, 'mailbox', { ...MAILBOX, imap_port: 0 }))).toBe(
      'params_invalid',
    );
    t.client.on('PUT /v1/me/credentials/mailbox', () => ({ version: 9 }));
    expect(await codeOf(() => putCredential(t.context, 'mailbox', MAILBOX))).toBe('unavailable');
    t.client.on('PUT /v1/me/credentials/mailbox', () => null);
    expect(await codeOf(() => putCredential(t.context, 'mailbox', MAILBOX))).toBe('unavailable');
    t.hub.records.set('mailbox', { record: { header: 'x' } as never, version: 3, epoch: 1, updated_at: TS });
    t.client.on('PUT /v1/me/credentials/mailbox', (body) => ({
      version: (body as { record: { header: { version: number } } }).record.header.version,
    }));
    expect(await putCredential(t.context, 'mailbox', MAILBOX)).toBe(4);
    const sent = t.client.of('PUT /v1/me/credentials/mailbox').at(-1)!.body as { record: { header: { id: string } } };
    expect(sent.record.header.id).toMatch(/^[0-9a-f-]{36}$/);
    t.hub.records.set('mailbox', { record: { header: { id: 7 } } as never, version: 3, epoch: 1, updated_at: TS });
    expect(await putCredential(t.context, 'mailbox', MAILBOX)).toBe(4);
  });

  /** The world with the routes of a subscription's record by its kind. */
  async function subscriptionWorld(kind: (typeof LOGINS)[number][0]) {
    const t = await credWorld();
    t.client.on(`GET /v1/me/credentials/${kind}`, () => {
      const found = t.hub.records.get(kind);
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
    t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
    return t;
  }

  it.each(LOGINS)('repeats only over a continuation of the login it read (%s)', async (kind, body) => {
    const t = await subscriptionWorld(kind);
    const put = `PUT /v1/me/credentials/${kind}`;
    const [none, closed] = [null, { key: Secret.random() }];
    const other = { ...body, email: 'other@example.com' };
    type State = readonly [content: object, version: number, options?: { readonly key: Secret }] | null;
    /** Stores `before`, and `now` right before the first write reaches the hub; the outcome and the writes sent. */
    const raced = async (before: State, now: State) => {
      const store = async (state: State) => {
        t.hub.records.clear();
        if (state !== null) await seed(t, kind, state[0], { version: state[1], ...state[2] });
      };
      await store(before);
      let first = true;
      t.client.on(put, async (sent) => {
        if (!first) return t.hub.put(kind, sent as never);
        first = false;
        await store(now);
        throw new HubError('version_conflict', 409);
      });
      const sent = t.client.of(put).length;
      const code = await codeOf(() => putCredential(t.context, kind, body));
      return [code, t.hub.records.get(kind)?.version ?? 0, t.client.of(put).length - sent];
    };
    // renewed meanwhile: the new login replaces the renewed one
    expect(await raced([body, 2], [body, 3])).toEqual(['none', 4, 2]);
    // another account, or created anew in the same or a lower version: it stays as it is
    expect(await raced([body, 2], [other, 3])).toEqual(['subscription_replaced', 3, 1]);
    expect(await raced([body, 2], [body, 2])).toEqual(['subscription_replaced', 2, 1]);
    expect(await raced([body, 2], [body, 1])).toEqual(['subscription_replaced', 1, 1]);
    // one that does not open shows no continuation
    expect(await raced([body, 2, closed], [body, 3])).toEqual(['subscription_replaced', 3, 1]);
    expect(await raced([body, 2], [body, 3, closed])).toEqual(['subscription_replaced', 3, 1]);
    // a first login never turns into a replacement, and a removed one is not created again
    expect(await raced(none, [body, 1])).toEqual(['subscription_replaced', 1, 1]);
    expect(await raced([body, 2], none)).toEqual(['not_found', 0, 1]);
    expect(await raced(none, none)).toEqual(['none', 1, 2]);
  });

  it.each(LOGINS)('repeats over the very login it read when only the key was stale (%s)', async (kind, body) => {
    const t = await subscriptionWorld(kind);
    const put = `PUT /v1/me/credentials/${kind}`;
    const { sig } = await seed(t, kind, body);
    let stale = true;
    t.client.on(put, (sent) => {
      if (!stale) return t.hub.put(kind, sent as never);
      stale = false;
      throw new HubError('epoch_stale', 400);
    });
    expect(await putCredential(t.context, kind, body)).toBe(2);
    const sigs = t.client.of(put).map((call) => (call.body as { expected_sig?: string }).expected_sig);
    expect(sigs).toEqual([sig, sig]);
  });

  it.each(LOGINS)('writes nothing for a person who signed out while the login was read (%s)', async (kind, body) => {
    // during the first read, and during the read again after another writer renewed the login
    for (const [signOutAt, writes] of [
      [1, 0],
      [2, 1],
    ] as const) {
      const t = await subscriptionWorld(kind);
      const put = `PUT /v1/me/credentials/${kind}`;
      await seed(t, kind, body);
      let reads = 0;
      t.client.on(`GET /v1/me/credentials/${kind}`, () => {
        reads += 1;
        if (reads === signOutAt) t.store.reset();
        return { record: t.hub.records.get(kind)!.record };
      });
      t.client.on(put, async () => {
        await seed(t, kind, body, { version: 2 });
        throw new HubError('version_conflict', 409);
      });
      expect(await codeOf(() => putCredential(t.context, kind, body))).toBe('unauthorized');
      expect(t.client.of(put)).toHaveLength(writes);
    }
  });

  it.each(LOGINS)('stores nothing while a missing log keeps the login it replaces closed (%s)', async (kind, body) => {
    const t = await subscriptionWorld(kind);
    const put = `PUT /v1/me/credentials/${kind}`;
    const record = await seed(t, kind, { ...body, name: 'Seat' }, { author: await actor('stranger') });
    const own = t.store.getState().me.profile!;
    // the log of a further organization, which may name the author, is not read yet
    const further = { org_id: ORG, role: 'member', private: false, default_wg: WG };
    setProfile(t.store, { ...own, orgs: [...(own.orgs as object[]), further] });
    expect(await codeOf(() => putCredential(t.context, kind, body))).toBe('author_not_writer');
    expect(t.client.of(put)).toHaveLength(0);
    expect(t.hub.records.get(kind)!.record).toBe(record);
    // with every log there the author is nobody's device, so the new login takes the place of a record that never opens
    setProfile(t.store, own);
    expect(await putCredential(t.context, kind, body)).toBe(2);
  });

  it.each(LOGINS)('signs no login before the one it replaces (%s)', async (kind, body) => {
    const t = await subscriptionWorld(kind);
    const own = formatTime(t.clock.now);
    const [earlier, later] = [formatTime(t.clock.now - 60_000), formatTime(t.clock.now + 3_600_000)];
    const signed = async () => {
      await putCredential(t.context, kind, body);
      return (t.hub.records.get(kind)!.record.header as { ts: string }).ts;
    };
    expect(await signed()).toBe(own);
    await seed(t, kind, body, { ts: earlier });
    expect(await signed()).toBe(own);
    // signed by a clock that ran ahead, also when it does not open here
    await seed(t, kind, body, { ts: later });
    expect(await signed()).toBe(later);
    await seed(t, kind, body, { ts: later, key: Secret.random() });
    expect(await signed()).toBe(later);
    // a time nobody signed counts for nothing
    const record = await seed(t, kind, body);
    const forged = { ...record, header: { ...record.header, ts: later } };
    t.hub.records.set(kind, { record: forged as never, version: 1, epoch: 1, updated_at: TS });
    expect(await signed()).toBe(own);
  });

  it.each(LOGINS)('shows a login with more than the contract, and stores no token over it (%s)', async (kind, body) => {
    const t = await subscriptionWorld(kind);
    const wide = [
      ...MAILBOX_FORMS.map(({ mailbox, signsIn }) => ({ extra: { mailbox }, signsIn, alone: true })),
      ...LATER_FIELDS.map(({ extra, alone }) => ({ extra, signsIn: 'mailbox' in extra, alone })),
    ];
    for (const { extra, signsIn, alone } of wide) {
      const record = await seed(t, kind, { ...body, name: 'Seat', ...extra });
      const [entry] = await loadCredentials(t.context);
      expect(entry).toMatchObject({ kind, status: 'verified', code: null, summary: { email: body.email } });
      // the summary offers the automatic login, which needs a mailbox with a password
      expect((entry!.summary as { mailbox?: boolean }).mailbox).toBe(signsIn ? true : undefined);
      expect(JSON.stringify(entry)).not.toMatch(FORMS_SECRETS);
      const refused = alone ? 'not_written_whole' : 'newer_record';
      expect(await codeOf(() => putCredential(t.context, kind, body))).toBe(refused);
      expect(t.hub.records.get(kind)!.record).toBe(record);
    }
    expect(t.client.of(`PUT /v1/me/credentials/${kind}`)).toHaveLength(0);
  });

  it('signs a record of another kind at the own time', async () => {
    const t = await credWorld();
    await seed(t, 'mailbox', MAILBOX, { ts: formatTime(t.clock.now + 3_600_000) });
    await putCredential(t.context, 'mailbox', MAILBOX);
    expect(t.hub.records.get('mailbox')!.record.header).toMatchObject({ version: 2, ts: formatTime(t.clock.now) });
  });

  it.each(LOGINS)('writes nothing over a stored login without a signature to compare (%s)', async (kind, body) => {
    const t = await subscriptionWorld(kind);
    const put = `PUT /v1/me/credentials/${kind}`;
    const record = await seed(t, kind, body);
    for (const sig of [undefined, null, '', 'AAAA']) {
      t.hub.records.set(kind, { record: { ...record, sig } as never, version: 1, epoch: 1, updated_at: TS });
      expect(await codeOf(() => putCredential(t.context, kind, body))).toBe('signature_invalid');
    }
    expect(t.client.of(put)).toHaveLength(0);
    // a first login needs none
    t.hub.records.delete(kind);
    expect(await putCredential(t.context, kind, body)).toBe(1);
  });
});

describe('deleteCredential', () => {
  it('deletes, treats a missing record as done and passes other failures on', async () => {
    const t = await credWorld();
    await seed(t, 'mailbox', MAILBOX);
    await deleteCredential(t.context, 'mailbox');
    expect(t.hub.records.has('mailbox')).toBe(false);
    await deleteCredential(t.context, 'mailbox');
    t.client.on('DELETE /v1/me/credentials/mailbox', () => {
      throw new HubError('forbidden', 403);
    });
    expect(await codeOf(() => deleteCredential(t.context, 'mailbox'))).toBe('forbidden');
    t.client.on('DELETE /v1/me/credentials/mailbox', () => {
      throw new TypeError('network');
    });
    expect(await codeOf(() => deleteCredential(t.context, 'mailbox'))).toBeUndefined();
  });
});

describe('credentials slice', () => {
  it('keeps entries and at most three rotation notices', () => {
    const store = createStore();
    setCredentials(store, beginCredentials(store), []);
    expect(store.getState().credentials.entries).toEqual([]);
    for (let index = 0; index < MAX_NOTICES + 1; index += 1) {
      noteCredentialRotation(store, {
        result: { status: 'blocked', kinds: ['mailbox'] },
        at: index,
      });
    }
    const notices = store.getState().credentials.notices;
    expect(notices.map((notice) => notice.at)).toEqual([1, 2, 3]);
    const before = store.getState().credentials;
    dismissCredentialRotation(store, 999);
    expect(store.getState().credentials).toBe(before);
    dismissCredentialRotation(store, notices[0]!.id);
    expect(store.getState().credentials.notices.map((notice) => notice.at)).toEqual([2, 3]);
  });

  it('is a RequestError for client refusals', () => {
    expect(new RequestError('params_invalid').code).toBe('params_invalid');
  });
});

describe('mailboxBody', () => {
  it('builds the body of the form or null', async () => {
    const { mailboxBody } = await import('../../../src/core/credentials/records');
    const form = { ...MAILBOX, imap_port: ' 993 ', imap_host: ' imap.example.com ' };
    expect(mailboxBody(form)).toEqual(MAILBOX);
    expect(mailboxBody({ ...form, imap_port: 'x' })).toBeNull();
    expect(mailboxBody({ ...form, email: '' })).toBeNull();
  });
});
