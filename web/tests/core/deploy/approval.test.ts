// The approval page's core (ADR-849 section 7, `core/deploy/approval.ts`): every reason it refuses to offer signing
// for, the counting of the signatures on the platform (the gate's T7 as far as the page sees it: distinct fingerprints
// of signatures that verify over exactly the text - the same key twice is one, two keys of one person are two), the
// device's newest status, and one signature end to end: the gesture with one approval passkey over exactly the shown
// text, verified, sealed to the device and the reader, and stored - again with the same bytes after a lost reply.
import { describe, expect, it, vi } from 'vitest';
import { CERT_VERSION_ACCESS, CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import { Identity, x25519KeyPair } from '../../../src/core/crypto/keys';
import { sha256 } from '../../../src/core/crypto/subtle';
import {
  type Agents,
  agentsOf,
  assemble,
  covers,
  loadApproval,
  offered,
  PROPOSAL_AHEAD_MS,
  readOn,
  sign,
  store,
  unsignedKeys,
  validAddress,
} from '../../../src/core/deploy/approval';
import { type Listed, openEntry, sealEntry, signatureEntry } from '../../../src/core/deploy/mailbox';
import {
  allowedSignersLine,
  ed25519KeyBlob,
  fingerprint,
  NS_PRD,
  NS_STATUS,
  skKeyBlob,
  verifyApproval,
} from '../../../src/core/deploy/sshsig';
import { type DeployTarget, prepareTarget, sealTarget, storeTarget } from '../../../src/core/deploy/targets';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { utf8 } from '../../../src/core/encoding/bytes';
import { HubError } from '../../../src/core/net/signedFetch';
import type { ApprovalKey } from '../../../src/core/release/approvalKeys';
import { setProfile } from '../../../src/core/store/slices/me';
import type { TasksContext } from '../../../src/core/tasks/pull';
import type { LogFields } from '../../../src/core/log/entries';
import type { VerifiedLog } from '../../../src/core/log/verify';
import { type Actor, actors, idOf, seed, T0, World } from '../log/world';
import { FakeClient, taskWorld } from '../tasks/world';
import { TargetsHub } from './targets-hub';
import {
  approvalAuthenticator,
  approvalText,
  BASE,
  device,
  type Device,
  failure,
  header,
  NOW,
  proposal,
  requestIdOf,
  TARGET,
} from './world';

const WG = '0193d5c4-8f00-7000-8000-0000000000a1';
const ME = '0193d5c4-8f00-7000-8000-0000000000a2';
const RP = 'agent.dfx.swiss';
const ORIGIN = 'https://agent.dfx.swiss';
/** The logs of a reader that name no agent: every Ed25519 key is the key of a person. */
const NO_AGENT: Agents = async () => 'none';

async function targetOf(by: Device, changes: Partial<DeployTarget> = {}): Promise<DeployTarget> {
  const reader = await x25519KeyPair(new Uint8Array(32).fill(8));
  return {
    id: TARGET,
    wg: WG,
    deviceSigLine: by.line,
    deviceKey: by.sig.publicKey,
    deviceKem: by.kem.publicKey,
    readerKem: reader.publicKey,
    ask: [],
    asked: 0,
    version: 1,
    createdBy: ME,
    createdAt: '2026-12-19T09:00:00.000Z',
    retiredAt: null,
    fingerprints: { deviceSig: '', deviceKem: '', reader: '' },
    secret: {
      label: 'Example service',
      repository: 'example-org/service',
      environment: 'prd',
      branch: 'main',
      target: 'host-a/api/service',
      release: false,
    },
    code: null,
    reader,
    ...changes,
  };
}

/** A mailbox: entries appended in order, each with its `seq`. */
function mailbox() {
  const entries: Listed[] = [];
  const add = (entry: unknown) => {
    entries.push({ seq: entries.length + 1, received: '2026-12-19T09:00:05.000Z', entry });
    return entries.length;
  };
  return { entries, add };
}

async function world() {
  const by = await device();
  const target = await targetOf(by);
  const box = mailbox();
  const text = approvalText();
  const id = await requestIdOf(text);
  const put = async (body: string, options: Parameters<typeof proposal>[3] = {}) =>
    box.add(await proposal(by, target.readerKem, body, options));
  const status = async (body: string, signer: Device = by) =>
    box.add(
      await sealEntry(
        header('status', { deployed: '' }),
        { sig: await signer.sign(body, NS_STATUS), text: body, v: 1 },
        { reader: target.readerKem } as never,
      ),
    );
  /** A signature of `text` by the Ed25519 key `approver` (the agent tool's `deploy sign`), sealed as the page seals. */
  const signature = async (approver: Device, over = text, request = id, claimed?: string) => {
    const sig = await approver.sign(over, NS_PRD);
    const print = claimed ?? (await fingerprint(ed25519KeyBlob(approver.sig.publicKey)));
    return box.add(await signatureEntry(target, request, print, sig, NOW));
  };
  const view = (now = NOW, changed = target, agents = NO_AGENT) =>
    assemble(changed, box.entries, id, now, ORIGIN, agents);
  return { by, target, box, text, id, put, status, signature, view };
}

const kinds = (refusals: readonly { kind: string }[]) => refusals.map((item) => item.kind);

describe('the request of the page', () => {
  it('offers signing for a request the device signed, the gate takes and the target names', async () => {
    const made = await world();
    await made.put(made.text);
    const found = await made.view();
    expect(found.refusals).toEqual([]);
    expect(offered(found)).toBe(true);
    expect(found.proposal?.request?.commit).toBe('0123456789abcdef0123456789abcdef01234567');
    expect(found.proposal?.request?.base).toBe(BASE);
    expect(found.fingerprints).toEqual([]);
    expect(found.status).toBeNull();
  });

  it('refuses a request its mailbox does not hold, and a retired target', async () => {
    const made = await world();
    expect(kinds((await made.view()).refusals)).toEqual(['not_found']);
    await made.put(made.text);
    const retired = await made.view(NOW, { ...made.target, retiredAt: '2026-12-19T09:30:00.000Z' });
    expect(kinds(retired.refusals)).toEqual(['retired']);
    expect(offered(retired)).toBe(false);
  });

  it('refuses a proposal whose box does not open with the reader key', async () => {
    const made = await world();
    const other = await x25519KeyPair(new Uint8Array(32).fill(9));
    made.box.add(await proposal(made.by, other.publicKey, made.text));
    const found = await made.view();
    expect(kinds(found.refusals)).toEqual(['unreadable']);
    expect(found.proposal?.text).toBeNull();
  });

  it('refuses a proposal whose device signature does not verify and shows nothing of its text', async () => {
    const made = await world();
    const stranger = await device('stranger');
    await made.put(made.text, { sig: await stranger.sign(made.text) });
    const found = await made.view();
    expect(kinds(found.refusals)).toEqual(['device_signature']);
    expect(found.proposal).toMatchObject({ text: null, request: null });
    // the device's own key in the wrong namespace does not verify either
    const again = await world();
    await again.put(again.text, { sig: await again.by.sign(again.text, NS_STATUS) });
    expect(kinds((await again.view()).refusals)).toEqual(['device_signature']);
  });

  it('refuses a proposal whose meta names another expiry than its text', async () => {
    const made = await world();
    await made.put(made.text, { meta: { not_after: '2026-12-20T08:00:00Z' } });
    expect(kinds((await made.view()).refusals)).toEqual(['meta']);
  });

  it('refuses a text the gate refuses, with the gate reason', async () => {
    const made = await world();
    const text = approvalText({ branch: 'develop' });
    await made.put(text);
    const found = await assemble(made.target, made.box.entries, await requestIdOf(text), NOW, ORIGIN, NO_AGENT);
    expect(found.refusals).toEqual([{ kind: 'text', reason: 'environment_branch' }]);
    expect(found.proposal?.text).toBe(text);
    expect(offered(found)).toBe(false);
  });

  it('refuses a request for another repository or target than this deploy target', async () => {
    for (const change of [{ repository: 'example-org/other' }, { target: 'host-b/api/service' }]) {
      const made = await world();
      const text = approvalText(change);
      await made.put(text);
      const found = await assemble(made.target, made.box.entries, await requestIdOf(text), NOW, ORIGIN, NO_AGENT);
      expect(kinds(found.refusals)).toEqual(['target_mismatch']);
    }
  });

  it('refuses an expired request, and one the gate refuses for its time', async () => {
    const made = await world();
    await made.put(made.text);
    expect(kinds((await made.view(Date.UTC(2026, 11, 20, 9, 0, 1))).refusals)).toEqual(['expired']);
    const early = await made.view(Date.UTC(2026, 11, 19, 8, 54, 59));
    expect(early.refusals).toEqual([{ kind: 'text', reason: 'issued_in_future' }]);
  });

  it('refuses a request a newer proposal of the device superseded, never one a stranger posted', async () => {
    const made = await world();
    await made.put(made.text);
    const stranger = await device('stranger');
    const newer = approvalText({ commit: 'f'.repeat(40) });
    await made.put(newer, { sig: await stranger.sign(newer) });
    expect((await made.view()).refusals).toEqual([]);
    await made.put(approvalText({ commit: 'e'.repeat(40) }));
    expect(kinds((await made.view()).refusals)).toEqual(['superseded']);
  });

  it('counts a later proposal as superseding only once its header matches its text and it names this target', async () => {
    const made = await world();
    await made.put(made.text);
    // an older text of the device the hub sealed again under another header
    const older = approvalText({ commit: 'f'.repeat(40) });
    await made.put(older, { meta: { request: 'c'.repeat(64) } });
    await made.put(approvalText({ commit: 'd'.repeat(40) }), { meta: { not_after: '2026-12-20T08:00:00Z' } });
    // the same text of this request again under another header, and a text the gate refuses
    await made.put(made.text, { meta: { request: 'c'.repeat(64) } });
    await made.put(approvalText({ branch: 'develop' }));
    // a request of another target of the device
    await made.put(approvalText({ commit: 'e'.repeat(40), target: 'host-b/api/service' }));
    const found = await made.view();
    expect(found.refusals).toEqual([]);
    expect(found.proposal?.seq).toBe(1);
  });

  it('refuses for its meta a proposal whose text is the request under a header that names another', async () => {
    const made = await world();
    await made.put(made.text, { meta: { request: 'c'.repeat(64) } });
    const found = await made.view();
    expect(kinds(found.refusals)).toEqual(['meta']);
    expect(found.proposal?.text).toBe(made.text);
    // and a header that names the request over another text
    const other = await world();
    await other.put(approvalText({ commit: 'f'.repeat(40) }), { meta: { request: other.id } });
    expect(kinds((await other.view()).refusals)).toEqual(['meta']);
  });

  it("refuses a request the device's newest signed status names deployed, and shows what it counted", async () => {
    const made = await world();
    await made.put(made.text);
    const status = (request: string, lines: string[] = []) =>
      ['dfx-deploy-status-v1', 'target host-a/api/service', 'time 2026-12-19T09:30:00Z', `deployed ${BASE}`]
        .concat(`request ${request}`, ...lines)
        .join('\n')
        .concat('\n');
    await made.status(status('none', [`rejected ${made.id} host-a/api/service x: 1 of 2 keys [ops=SHA256:x]`]));
    const waiting = await made.view();
    expect(waiting.refusals).toEqual([]);
    expect(waiting.status?.results.map((line) => line.kind)).toEqual(['rejected']);
    // a status a stranger signed is no status of the device
    await made.status(status(made.id), await device('stranger'));
    expect((await made.view()).refusals).toEqual([]);
    await made.status(status(made.id, [`approved ${made.id} x ops=SHA256:x,dev=SHA256:y`]));
    const deployed = await made.view();
    expect(kinds(deployed.refusals)).toEqual(['deployed']);
    expect(deployed.status?.status.deployed).toBe(BASE);
    expect(deployed.status?.results.map((line) => line.kind)).toEqual(['approved']);
  });

  it('takes no status of another target and skips entries without a header or meta', async () => {
    const made = await world();
    await made.put(made.text);
    made.box.add(null);
    made.box.add({ header: { kind: 'proposal' } });
    await made.status(
      'dfx-deploy-status-v1\ntarget host-b/api/service\ntime 2026-12-19T09:30:00Z\n' +
        `deployed ${BASE}\nrequest ${made.id}\n`,
    );
    const found = await made.view();
    expect(found.status).toBeNull();
    expect(found.refusals).toEqual([]);
    expect(offered(found)).toBe(true);
  });

  const STATUS = `dfx-deploy-status-v1\ntarget host-a/api/service\ntime 2026-12-19T09:30:00Z\ndeployed ${BASE}\nrequest none\n`;

  it('has read enough once it holds the proposal, a status and every entry since the request can be proposed', async () => {
    const made = await world();
    const stranger = await device('stranger');
    const at = (minutes: number) =>
      new Date(Date.parse('2026-12-20T09:00:00Z') - PROPOSAL_AHEAD_MS + minutes * 60_000).toISOString();
    await made.put(made.text);
    await made.put(made.text, { sig: await stranger.sign(made.text) });
    await made.put(approvalText({ commit: 'f'.repeat(40) }), { meta: { request: made.id } });
    await made.status(STATUS);
    await made.status(STATUS, stranger);
    const [own, forged, other, status, foreign] = made.box.entries.map((item) => ({ ...item, received: at(1) }));
    const older = { seq: 0, received: at(-1), entry: { header: { kind: 'signature', meta: {} } } };
    const enough = (list: readonly (Listed | undefined)[], id = made.id) =>
      covers(id, Promise.resolve(made.target))(list as Listed[]);
    expect(await enough([own, status, older])).toBe(true);
    // the oldest entry read is one of the time the request can have been proposed in
    expect(await enough([own, status])).toBe(false);
    expect(await enough([own, older])).toBe(false);
    expect(await enough([status, older])).toBe(false);
    expect(await enough([own, status, older], 'e'.repeat(64))).toBe(false);
    // a proposal or a status that does not verify, or a text of another request, hides an older one that does
    expect(await enough([own, foreign, older])).toBe(false);
    expect(await enough([forged, status, older])).toBe(false);
    expect(await enough([other, status, older])).toBe(false);
    // page by page: what was found on one page counts on the next
    const paged = covers(made.id, Promise.resolve(made.target));
    expect(await paged([foreign!, forged!])).toBe(false);
    expect(await paged([foreign!, forged!, own!])).toBe(false);
    expect(await paged([foreign!, forged!, own!, status!])).toBe(false);
    expect(await paged([foreign!, forged!, own!, status!, older])).toBe(true);
  });

  it('refuses while the read of the mailbox stopped before it had everything of the request', async () => {
    const made = await world();
    await made.put(made.text);
    const found = await assemble(made.target, made.box.entries, made.id, NOW, ORIGIN, NO_AGENT, true);
    expect(kinds(found.refusals)).toEqual(['cut']);
    expect(found.cut).toBe(true);
    expect(offered(found)).toBe(false);
  });
});

describe('the signatures on the platform', () => {
  it('counts the same key twice once and two keys of one person twice', async () => {
    const made = await world();
    await made.put(made.text);
    const first = await device('first approver');
    const second = await device('second approver');
    await made.signature(first);
    await made.signature(first);
    expect((await made.view()).fingerprints).toHaveLength(1);
    await made.signature(second);
    const found = await made.view();
    expect(found.fingerprints).toHaveLength(2);
    expect(found.signatures).toHaveLength(3);
    expect(found.signatures.every((item) => item.fingerprint !== null)).toBe(true);
  });

  it('counts nothing that does not verify over exactly the text, or names another key than its own', async () => {
    const made = await world();
    await made.put(made.text);
    const approver = await device('approver');
    const other = await device('other');
    await made.signature(approver, approvalText({ commit: 'f'.repeat(40) }));
    await made.signature(approver, made.text, made.id, await fingerprint(ed25519KeyBlob(other.sig.publicKey)));
    const found = await made.view();
    expect(found.signatures.map((item) => item.fingerprint)).toEqual([null, null]);
    expect(found.fingerprints).toEqual([]);
    // the signatures of another request are not this request's
    await made.signature(approver, made.text, 'a'.repeat(64));
    expect((await made.view()).signatures).toHaveLength(2);
  });

  it('counts the key of an agent only as the logs of the reader prove it, and names an unread log', async () => {
    const made = await world();
    await made.put(made.text);
    const agent = await device('agent');
    const person = await device('person');
    await made.signature(agent);
    await made.signature(person);
    const print = await fingerprint(ed25519KeyBlob(agent.sig.publicKey));
    const own = await fingerprint(ed25519KeyBlob(person.sig.publicKey));
    const asked: string[] = [];
    const saying =
      (standing: 'proven' | 'unproven' | 'unread'): Agents =>
      async (raw) => {
        asked.push(b64uEncode(raw));
        return b64uEncode(raw) === b64uEncode(agent.sig.publicKey) ? standing : 'none';
      };
    const proven = await made.view(NOW, made.target, saying('proven'));
    expect(proven.fingerprints).toEqual([print, own]);
    expect(proven.signatures.map((item) => item.reason)).toEqual([null, null]);
    // the reader is asked for exactly the keys that signed
    expect(asked).toEqual([b64uEncode(agent.sig.publicKey), b64uEncode(person.sig.publicKey)]);
    for (const [standing, reason] of [
      ['unproven', 'agent_unproven'],
      ['unread', 'log_unavailable'],
    ] as const) {
      const found = await made.view(NOW, made.target, saying(standing));
      expect(found.fingerprints).toEqual([own]);
      expect(found.signatures).toEqual([
        { seq: 2, fingerprint: null, claimed: print, reason },
        { seq: 3, fingerprint: own, claimed: own, reason: null },
      ]);
    }
  });

  it('counts nothing while the proposal does not verify', async () => {
    const made = await world();
    await made.put(made.text, { sig: await (await device('stranger')).sign(made.text) });
    await made.signature(await device('approver'));
    expect((await made.view()).fingerprints).toEqual([]);
  });
});

describe('one signature with an approval passkey', () => {
  async function ready() {
    const made = await world();
    await made.put(made.text);
    const auth = await approvalAuthenticator(RP, ORIGIN);
    const toKey = async (kind: ApprovalKey['kind'], raw: { id: string; point: string }): Promise<ApprovalKey> => {
      const point = b64uDecode(raw.point);
      return {
        kind,
        credentialId: raw.id,
        createdAt: NOW,
        fingerprint: await fingerprint(skKeyBlob(point, RP)),
        line: allowedSignersLine(point, RP),
        point,
      };
    };
    // a passkey the person signs in with, and a dedicated key: both sign in the same way
    const first = await toKey('sign-in', await auth.add(new Uint8Array([1, 1, 1])));
    const second = await toKey('dedicated', await auth.add(new Uint8Array([2, 2, 2])));
    const client = new FakeClient();
    const hub = new TargetsHub(client, WG, ME);
    hub.serve(TARGET);
    const context = { client, now: () => NOW };
    return { ...made, auth, first, second, client, hub, context };
  }

  it('signs exactly the shown text with exactly the chosen key, verifies it, seals it for the device and the reader', async () => {
    const made = await ready();
    const view = await made.view();
    const kept = await sign(made.context, made.auth.credentials, view, made.first, RP, ORIGIN);
    const options = made.auth.state.lastGet!;
    expect(options.userVerification).toBe('required');
    expect(options.allowCredentials).toHaveLength(1);
    expect(options).not.toHaveProperty('extensions');
    expect(await verifyApproval(kept.signature, utf8(made.text), ORIGIN)).toBe(made.first.fingerprint);
    expect(kept.entry.header.meta).toEqual({ fingerprint: made.first.fingerprint, request: made.id });
    const forDevice = await openEntry(kept.entry, 'signature', TARGET, 'device', made.by.kem);
    expect(forDevice.body.sig).toBe(kept.signature);
    const forReader = await openEntry(kept.entry, 'signature', TARGET, 'reader', made.target.reader!);
    expect(forReader.body.sig).toBe(kept.signature);
    expect(await store(made.context, kept)).toBe(1);
    // a lost reply: the same bytes again answer the same seq
    expect(await store(made.context, kept)).toBe(1);
    expect(made.hub.signatures.map((item) => JSON.stringify(item.body))).toEqual([
      JSON.stringify(kept.entry),
      JSON.stringify(kept.entry),
    ]);
  });

  it('then counts the key once, shows it signed, offers only the other key, and two keys of the person count two', async () => {
    const made = await ready();
    made.box.add((await sign(made.context, made.auth.credentials, await made.view(), made.first, RP, ORIGIN)).entry);
    const once = await made.view();
    expect(once.fingerprints).toEqual([made.first.fingerprint]);
    expect(unsignedKeys([made.first, made.second], once)).toEqual([made.second]);
    // the key that signed is refused before any gesture
    const gestures = made.auth.state.gestures;
    expect(await failure(() => sign(made.context, made.auth.credentials, once, made.first, RP, ORIGIN))).toBe(
      'forbidden',
    );
    expect(made.auth.state.gestures).toBe(gestures);
    made.box.add((await sign(made.context, made.auth.credentials, once, made.second, RP, ORIGIN)).entry);
    const twice = await made.view();
    expect(new Set(twice.fingerprints)).toEqual(new Set([made.first.fingerprint, made.second.fingerprint]));
    expect(unsignedKeys([made.first, made.second], twice)).toEqual([]);
  });

  it('offers no gesture for a refused request, and refuses an answer of another credential', async () => {
    const made = await ready();
    const expired = await made.view(Date.UTC(2026, 11, 21));
    expect(await failure(() => sign(made.context, made.auth.credentials, expired, made.first, RP, ORIGIN))).toBe(
      'forbidden',
    );
    expect(made.auth.state.gestures).toBe(0);
    // a view read before the expiry signs nothing once the gesture comes after it
    const later = { ...made.context, now: () => Date.UTC(2026, 11, 21) };
    expect(
      await failure(async () => sign(later, made.auth.credentials, await made.view(), made.first, RP, ORIGIN)),
    ).toBe('forbidden');
    expect(made.auth.state.gestures).toBe(0);
    // and a request that expires while the ceremony runs is not signed either
    let clock = NOW;
    const during = { now: () => clock };
    const get = made.auth.credentials.get;
    const slow = {
      ...made.auth.credentials,
      get: async (options: Parameters<typeof get>[0]) => {
        clock = Date.UTC(2026, 11, 21);
        return get(options);
      },
    };
    expect(await failure(async () => sign(during, slow, await made.view(), made.first, RP, ORIGIN))).toBe('forbidden');
    expect(made.auth.state.gestures).toBe(1);
    made.auth.state.wrongId = true;
    expect(
      await failure(async () => sign(made.context, made.auth.credentials, await made.view(), made.first, RP, ORIGIN)),
    ).toBe('credential_invalid');
  });

  it('refuses a signature whose key is not the one the person listed', async () => {
    const made = await ready();
    const listed = { ...made.first, fingerprint: made.second.fingerprint };
    const view = await made.view();
    expect(await failure(() => sign(made.context, made.auth.credentials, view, listed, RP, ORIGIN))).toBe(
      'signature_invalid',
    );
  });

  it('does not count a passkey signature made for another origin', async () => {
    const made = await ready();
    const kept = await sign(made.context, made.auth.credentials, await made.view(), made.first, RP, ORIGIN);
    expect(await failure(() => verifyApproval(kept.signature, utf8(made.text), 'https://example.org'))).toBe(
      'signature_invalid',
    );
    made.box.add(kept.entry);
    const elsewhere = await assemble(made.target, made.box.entries, made.id, NOW, 'https://example.org', NO_AGENT);
    expect(elsewhere.fingerprints).toEqual([]);
  });
});

describe('what the verified logs of the reader say of an Ed25519 key that signed', () => {
  const ELSEWHERE = '0193d5c4-8f00-7000-8000-0000000000fe';

  /** alice with bob, whose agent `bot` has full access and whose agent `plain` has no kind in the log; the agent keys
   *  are those of the signers `device('bot')` and `device('plain')`. */
  async function logs() {
    const [alice, bob] = await actors('alice', 'bob');
    const agentOf = async (name: string): Promise<Actor> => ({
      name,
      id: await idOf(name),
      identity: await Identity.fromRaw(await seed(`kem ${name}`), await sha256(utf8(`${name} sig`))),
    });
    const [bot, plain] = [await agentOf('bot'), await agentOf('plain')];
    const made = await World.create(alice);
    await made.admitUser(alice, bob);
    made.add(bot, plain);
    const certified = async (agent: Actor, gen: number, version: number, access?: 'full') => {
      const pub = agent.identity.public();
      const named = { agent: agent.id, pub, user: bob.id, gen };
      const cert = await signCert(bob.identity.sig.privateKey, named, version, access);
      return { type: 'agent_add', subject: agent.id, user: bob.id, pub, gen, cert, alongside: true } as const;
    };
    const full = { ...(await certified(bot, 1, CERT_VERSION_ACCESS, 'full')), access: 'full' } as const;
    await made.batch(bob, [full]);
    await made.batch(bob, [(await certified(plain, 2, CERT_VERSION_REPLACING)) as LogFields]);
    // another organization of bob, in which the agent is revoked
    const other = new World(ELSEWHERE, await idOf('wg elsewhere'));
    other.add(bob, bot);
    await other.batch(bob, [
      { type: 'genesis', subject: bob.id, pub: bob.identity.public(), default_wg: other.defaultWg, private: true },
    ]);
    await other.batch(bob, [full]);
    const kept = other.log!;
    await other.batch(bob, [{ type: 'remove', subject: bot.id }]);
    return { made, kept, revoked: other.log!, alice, keys: [await device('bot'), await device('plain')] as const };
  }

  type Held = Record<string, { log: VerifiedLog | null; blocked: object | null }>;
  /** What a read of a log does: it may verify the log into the store `byId`. */
  type Refresh = (org: string, byId: Held) => Promise<boolean>;

  function reader(org: string, held: Held, refresh: Refresh = async () => false) {
    const refreshed: string[] = [];
    const byId: Held = Object.fromEntries(Object.entries(held).map(([id, entry]) => [id, { id, ...entry }]));
    const orgs = Object.keys(held).map((id) => ({ org_id: id, default_wg: id, private: true }));
    const context = {
      refreshLog: (id: string) => {
        refreshed.push(id);
        return refresh(id, byId);
      },
      store: { getState: () => ({ me: { userId: ME, profile: { orgs } }, orgs: { byId, platform: null } }) },
    } as unknown as TasksContext;
    return { agents: agentsOf(context, org), refreshed };
  }

  it('counts the own key of an active agent with full access that no log of the reader revokes', async () => {
    const { made, kept, alice, keys } = await logs();
    const [bot, plain] = keys;
    const held = { [made.org]: { log: made.log, blocked: null }, [ELSEWHERE]: { log: kept, blocked: null } };
    const both = reader(made.org, held);
    expect(await both.agents(bot.sig.publicKey)).toBe('proven');
    // an agent whose kind of access no log states, and the key of a person
    expect(await both.agents(plain.sig.publicKey)).toBe('unproven');
    expect(await both.agents(alice.identity.sig.publicKey)).toBe('none');
    expect(both.refreshed).toEqual([]);
  });

  it('counts no agent that another log of the reader revokes', async () => {
    const { made, revoked, keys } = await logs();
    const held = { [made.org]: { log: made.log, blocked: null }, [ELSEWHERE]: { log: revoked, blocked: null } };
    expect(await reader(made.org, held).agents(keys[0].sig.publicKey)).toBe('unproven');
  });

  it('names a log it could not read as that, and asks for it only when the key of an agent signed', async () => {
    const { made, kept, alice, keys } = await logs();
    const [bot] = keys;
    const own = { log: made.log, blocked: null };
    // the log of the organization of the target itself
    const none = reader(made.org, { [made.org]: { log: null, blocked: null } });
    expect(await none.agents(bot.sig.publicKey)).toBe('unread');
    // another log of the reader that is not verified: asked for once, and it stays missing or the read fails
    const stays: Refresh = async () => false;
    const fails: Refresh = async () => Promise.reject(new HubError('unavailable', 503));
    for (const refresh of [stays, fails]) {
      const missing = reader(made.org, { [made.org]: own, [ELSEWHERE]: { log: null, blocked: null } }, refresh);
      expect(await missing.agents(alice.identity.sig.publicKey)).toBe('none');
      expect(missing.refreshed).toEqual([]);
      expect(await missing.agents(bot.sig.publicKey)).toBe('unread');
      expect(missing.refreshed).toEqual([ELSEWHERE]);
    }
    // it is verified by that read
    const verifies: Refresh = async (id, byId) => {
      byId[id] = { log: kept, blocked: null };
      return true;
    };
    const late = reader(made.org, { [made.org]: own, [ELSEWHERE]: { log: null, blocked: null } }, verifies);
    expect(await late.agents(bot.sig.publicKey)).toBe('proven');
    expect(late.refreshed).toEqual([ELSEWHERE]);
    // a log that is blocked is not asked for again
    const blocked = reader(made.org, { [made.org]: own, [ELSEWHERE]: { log: null, blocked: { code: 'log_fork' } } });
    expect(await blocked.agents(bot.sig.publicKey)).toBe('unread');
    expect(blocked.refreshed).toEqual([]);
  });
});

describe('the address and the reader', () => {
  it('takes a UUIDv7 and 64 lower-case hex characters only', () => {
    expect(validAddress(TARGET, 'a'.repeat(64))).toBe(true);
    expect(validAddress(TARGET, 'A'.repeat(64))).toBe(false);
    expect(validAddress('x', 'a'.repeat(64))).toBe(false);
    expect(validAddress(TARGET, undefined)).toBe(false);
  });

  const contextOf = (client: FakeClient, orgs: unknown[] = []): TasksContext =>
    ({
      client,
      now: () => NOW,
      refreshLog: async () => false,
      ingest: async () => undefined,
      store: { getState: () => ({ me: { userId: ME, profile: { orgs } }, orgs: { byId: {}, platform: null } }) },
    }) as unknown as TasksContext;

  it("is forbidden for a person who does not read the target's workgroup, whom the hub answers not_found", async () => {
    // the hub's answer to such a person on the target and on its mailbox (tests/platform/hub/deploy/test_targets.py)
    const client = new FakeClient();
    client.on(`GET /v1/deploy-targets/${TARGET}`, () => {
      throw new HubError('not_found', 404);
    });
    client.on(`GET /v1/deploy-targets/${TARGET}/entries`, () => {
      throw new HubError('not_found', 404);
    });
    expect(await failure(() => loadApproval(contextOf(client), TARGET, 'a'.repeat(64), ORIGIN))).toBe('forbidden');
    // another failure keeps its own code
    client.on(`GET /v1/deploy-targets/${TARGET}`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await failure(() => loadApproval(contextOf(client), TARGET, 'a'.repeat(64), ORIGIN))).toBe('unavailable');
  });

  it('is forbidden when no verified log of the person holds the workgroup', async () => {
    const client = new FakeClient();
    const made = await world();
    client.on(`GET /v1/deploy-targets/${TARGET}`, () => ({ target: { id: TARGET, wg: WG, record: {} } }));
    expect(await failure(() => loadApproval(contextOf(client), TARGET, made.id, ORIGIN))).toBe('forbidden');
  });

  it('is not_found for an address of another form, before any read', async () => {
    const client = new FakeClient();
    expect(await failure(() => loadApproval(contextOf(client), 'x', 'a'.repeat(64), ORIGIN))).toBe('not_found');
  });
});

describe('loading the page from the hub and the verified log', () => {
  const OTHER = '0193d5c4-8f00-7000-8000-0000000000ff';

  async function stored() {
    const t = await taskWorld();
    t.clock.now = NOW;
    // an organization of the person whose log is not loaded yet comes first
    setProfile(t.store, {
      orgs: [
        { org_id: OTHER, default_wg: OTHER, private: true },
        { org_id: t.org, default_wg: t.wg, private: true },
      ],
    });
    const hub = new TargetsHub(t.client, t.wg, t.me.id);
    const by = await device();
    const prepared = await prepareTarget(
      {
        label: 'Example service',
        repository: 'example-org/service',
        target: 'host-a/api/service',
        deviceSig: by.line,
        deviceKem: b64uEncode(by.kem.publicKey),
        ask: [],
      },
      T0,
    );
    const target = await storeTarget(t.context, t.org, t.wg, await sealTarget(t.context, t.org, t.wg, prepared));
    const text = approvalText();
    hub.append(target.id, await proposal(by, target.readerKem, text, { target: target.id }));
    const id = await requestIdOf(text);
    const route = `GET /v1/deploy-targets/${target.id}`;
    const load = (address = target.id) => loadApproval(t.context, address, id, ORIGIN);
    return { t, hub, by, target, id, route, load };
  }

  it('reads on behind a newer status that does not verify, to the status of the device', async () => {
    const made = await stored();
    const [own] = made.hub.entries.get(made.target.id)!;
    const text =
      'dfx-deploy-status-v1\ntarget host-a/api/service\ntime 2026-12-18T09:00:00Z\n' +
      `deployed ${BASE}\nrequest none\n`;
    const status = async (signer: Device) =>
      sealEntry(
        header('status', { deployed: '' }, made.target.id),
        { sig: await signer.sign(text, NS_STATUS), text, v: 1 },
        { reader: made.target.readerKem } as never,
      );
    const old = '2026-12-18T09:00:05.000Z';
    const filler = { header: { kind: 'signature', meta: { request: 'd'.repeat(64) } } };
    // the eleventh entry from the newest is the device's status: the first page holds the proposal, a forged status and
    // an entry from before the request
    const list = [{ entry: await status(made.by), received: old }];
    for (let index = 0; index < 8; index += 1) list.push({ entry: filler as never, received: old });
    list.push({ ...own!, entry: own!.entry as never });
    list.push({ entry: await status(await device('stranger')), received: own!.received });
    made.hub.entries.set(
      made.target.id,
      list.map((item, index) => ({ ...item, seq: index + 1 })),
    );
    const { view, mailbox: read } = await made.load();
    expect(view.status).toMatchObject({ seq: 1, status: { deployed: BASE } });
    expect(view.refusals).toEqual([]);
    expect(read.cut).toBe(false);
    expect(made.t.client.of(`${made.route}/entries`)).toHaveLength(2);
  });

  it('opens the target in the organization whose log holds its workgroup, loading a log it does not know yet', async () => {
    const made = await stored();
    const { place, view } = await made.load();
    expect(place).toEqual({ org: made.t.org, wg: made.t.wg });
    expect(made.t.context.refreshLog).toHaveBeenCalledWith(OTHER);
    expect(offered(view)).toBe(true);
  });

  it('reads on from the last entry it knows, from the first of an empty mailbox, and stays cut', async () => {
    const made = await stored();
    const { mailbox: held } = await made.load();
    expect(held.entries.map((item) => item.seq)).toEqual([1]);
    made.hub.append(made.target.id, { any: 'entry' });
    const on = await readOn(made.t.context, made.target.id, held);
    expect(on.entries.map((item) => item.seq)).toEqual([1, 2]);
    expect(on.cut).toBe(false);
    const empty = await readOn(made.t.context, made.target.id, { entries: [], cut: true });
    expect(empty.entries.map((item) => item.seq)).toEqual([1, 2]);
    expect(empty.cut).toBe(true);
    const reads = made.t.client.of(`${made.route}/entries`).map((call) => call.target.split('?')[1]);
    expect(reads.slice(-2)).toEqual(['after=1&limit=10', 'after=0&limit=10']);
  });

  it('reads the mailbox side by side with the target, not after it', async () => {
    const made = await stored();
    const row = made.t.client.routes.get(made.route)!;
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    made.t.client.on(made.route, async (body, target) => {
      await held;
      return row(body, target);
    });
    const loading = made.load();
    await vi.waitFor(() => expect(made.t.client.of(`${made.route}/entries`)).toHaveLength(1));
    release();
    expect(offered((await loading).view)).toBe(true);
  });

  it('is forbidden for a workgroup no log of the person holds, and for a person the log lets not read it', async () => {
    const made = await stored();
    const row = made.hub.row(made.target.id);
    made.t.client.on(made.route, () => ({ target: { ...row, wg: OTHER } }));
    expect(await failure(() => made.load())).toBe('forbidden');
    const again = await stored();
    again.t.store.update('me', (me) => ({ ...me, userId: null }));
    expect(await failure(() => again.load())).toBe('forbidden');
  });

  it('is unavailable for an answer without a workgroup or of another target, and names why a record does not open', async () => {
    const made = await stored();
    made.t.client.on(made.route, () => null);
    expect(await failure(() => made.load())).toBe('unavailable');
    const other = await stored();
    other.t.client.on(`GET /v1/deploy-targets/${OTHER}`, () => ({ target: other.hub.row(other.target.id) }));
    expect(await failure(() => other.load(OTHER))).toBe('unavailable');
    const broken = await stored();
    broken.hub.row(broken.target.id).record = {};
    const code = await failure(() => broken.load());
    expect(code).not.toBe('none');
    expect(code).not.toBe('unavailable');
  });
});
