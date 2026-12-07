// One connection of the browser terminal (`core/terminal/attach.ts`) through its real parts: the sealed device request
// and the device's sealed answers (`requests/client.ts`), the tunnel's records (`tunnel.ts`, the device's side made
// from the same keys) and the SSH client against the double of the VM's server (`../ssh/server.ts`). Only the hub's
// HTTP answers and the WebSocket are stand-ins.
import { afterEach, describe, expect, it } from 'vitest';
import { openRequest } from '../../../src/core/crypto/request';
import { random } from '../../../src/core/crypto/subtle';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { concat, fromUtf8, utf8 } from '../../../src/core/encoding/bytes';
import { HubError } from '../../../src/core/net/signedFetch';
import { SSH_KEY_RE } from '../../../src/core/requests/bodies';
import { string } from '../../../src/core/ssh/wire';
import { connectionKey } from '../../../src/core/ssh/key';
import { attachGranted, type AttachState, pairedAccess, POLICY_VIOLATION } from '../../../src/core/terminal/attach';
import { hostKey } from '../ssh/server';
import { closeAll, FakeSocket, lineOf, NONE, rig, type RigOptions, SESSION, settle, typed, until, WINDOW } from './rig';

afterEach(closeAll);

describe('a request the device granted already', () => {
  it('is joined at its tunnel without asking again', async () => {
    const states: AttachState[] = [];
    const sockets: FakeSocket[] = [];
    const attachment = attachGranted(
      {
        client: { upgradeProtocols: async () => ['agent-tunnel-v1', 'auth'] },
        socket: (url, protocols) => sockets[sockets.push(new FakeSocket(url, protocols)) - 1]!,
        origin: 'wss://hub.example',
      },
      { session: SESSION, cols: 80, rows: 24 },
      { onState: (state) => states.push(state), onData: () => undefined },
      {
        requestId: WINDOW,
        key: await connectionKey(),
        tunnelKey: b64uEncode(random(32)),
        hostKey: lineOf((await hostKey()).blob),
      },
    );
    await until(() => sockets.length === 1);
    expect(sockets[0]!.url).toBe(`wss://hub.example/v1/sessions/${SESSION}/terminal/${WINDOW}`);
    expect(states).toEqual([{ step: 'connecting' }]);
    sockets[0]!.onclose!({ code: POLICY_VIOLATION });
    attachment.close();
    expect(states.slice(1)).toEqual([{ step: 'ended', reason: 'not_joined' }]);
  });
});

describe('a connection of the browser terminal', () => {
  it('asks the device, joins the tunnel with a signed upgrade and attaches with the granted access', async () => {
    const made = await rig({ manualTimer: true });
    const { socket, server } = await made.attached();
    expect(made.steps()).toEqual(['requesting', 'connecting', 'attached']);
    // the device request: sealed to the device, its body the session, the view and the page's own public key
    const body = await openRequest(made.device.identity.kem, made.posted[0]!.envelope, made.t.me.identity.sigPublic());
    const request = JSON.parse(fromUtf8(body)) as Record<string, string>;
    expect(Object.keys(request).sort()).toEqual(['public_key', 'session', 'window']);
    expect([request.session, request.window, made.posted[0]!.slot]).toEqual([SESSION, WINDOW, WINDOW]);
    expect(request.public_key).toMatch(SSH_KEY_RE);
    // the tunnel: the hub's route of this request, the upgrade signed for exactly that target
    const target = `/v1/sessions/${SESSION}/terminal/${made.id()}`;
    expect([socket.url, socket.protocols, socket.binaryType]).toEqual([
      `wss://hub.example${target}`,
      ['agent-tunnel-v1', `auth:${target}`],
      'arraybuffer',
    ]);
    expect([server.user, server.term, server.sizes]).toEqual(['root', 'xterm-256color', [[100, 30]]]);
    // screen, keys and sizes; what leaves the page is sealed records only, each within the tunnel's chunk size
    await server.output('TUI screen');
    await until(() => made.screen === 'TUI screen');
    expect(made.attachment.write(utf8('typed-marker'))).toBe(true);
    expect(made.attachment.write(new Uint8Array(40_000).fill(0x61))).toBe(true);
    made.attachment.resize(120, 40);
    await until(() => typed(server).length === 12 + 40_000 && server.sizes.length === 2);
    expect(typed(server).startsWith('typed-marker')).toBe(true);
    expect(server.sizes[1]).toEqual([120, 40]);
    const wire = fromUtf8(concat(...socket.sent.map((record) => record.map((value) => value & 0x7f))));
    expect(wire).not.toContain('typed-marker');
    // once paired, the device's answers are read no more (no reads of the hub for the hours a connection lasts): a
    // further answer opens no second tunnel, and the start deadline no longer counts
    const reads = made.t.client.of(`GET /v1/device-requests/${made.id()}`).length;
    await made.respond({ step: 'terminal', key: b64uEncode(random(32)), host_key: lineOf(made.host.blob) });
    await made.respond({ step: 'done', reason: 'timeout' }, true);
    await settle(20);
    made.deadline.run();
    expect(made.t.client.of(`GET /v1/device-requests/${made.id()}`)).toHaveLength(reads);
    expect([made.sockets.length, made.last().step]).toEqual([1, 'attached']);
    // closing the view: ended once, the socket closed, the deadline stopped
    made.attachment.close();
    made.attachment.close();
    expect(made.states.slice(3)).toEqual([{ step: 'ended', reason: 'closed' }]);
    expect([socket.closed, made.deadline.stopped]).toEqual([true, 1]);
    expect(made.attachment.write(utf8('late'))).toBe(false);
  });

  it('lets a reader watch: the screen arrives, nothing typed is sent', async () => {
    const made = await rig();
    const { server } = await made.attached('read');
    await server.output('shown');
    await until(() => made.screen === 'shown');
    expect(made.attachment.write(utf8('nope'))).toBe(false);
    await settle(20);
    expect(typed(server)).toBe('');
  });

  it('starts with the size the view had when the tunnel was paired', async () => {
    const made = await rig();
    const attachment = made.start();
    expect(attachment.write(utf8('early'))).toBe(false);
    attachment.resize(90, 20);
    // an answer the device did not sign opens nothing
    await until(() => made.posted.length === 1);
    made.forge();
    await settle(30);
    expect([made.sockets, made.steps()]).toEqual([[], ['requesting']]);
    const socket = await made.terminal();
    // a second grant of the device while the tunnel is being joined opens no second tunnel
    const reads = made.t.client.of(`GET /v1/device-requests/${made.id()}`).length;
    await made.respond({ step: 'terminal', key: b64uEncode(random(32)), host_key: lineOf(made.host.blob) });
    await until(() => made.t.client.of(`GET /v1/device-requests/${made.id()}`).length > reads);
    await settle(20);
    expect(made.sockets).toHaveLength(1);
    const server = await made.pair(socket);
    await until(() => made.last().step === 'attached');
    expect(server.sizes).toEqual([[90, 20]]);
  });
});

describe('no terminal', () => {
  it("is said when the device does not offer it or is not the user's", async () => {
    for (const options of [{ features: ['github_app'] }, { features: null }, { listed: false }] as RigOptions[]) {
      const made = await rig(options);
      made.start();
      expect(await made.reason()).toBe('no_terminal');
      expect(made.posted).toEqual([]);
    }
    const foreign = await rig();
    foreign.t.client.on('GET /v1/me/devices', () => ({
      devices: [
        {
          device_id: 'd',
          kind: 'org',
          org_id: 'o',
          wg_ids: [],
          online: true,
          last_seen_at: null,
          features: ['terminal'],
        },
      ],
    }));
    foreign.start({ device: 'd' });
    expect(await foreign.reason()).toBe('device_not_assigned');
    const down = await rig();
    down.t.client.routes.delete('GET /v1/me/devices');
    down.start();
    expect(await down.reason()).toBe('not_found');
  });

  it("is said with the device's failure, the reason of its final answer or the end of the request", async () => {
    const failed = await rig();
    failed.start();
    await until(() => failed.posted.length === 1);
    await failed.respond({ step: 'failed', code: 'no_terminal' }, true);
    expect(await failed.reason()).toBe('no_terminal');
    const done = await rig();
    done.start();
    await until(() => done.posted.length === 1);
    await done.respond({ step: 'done', reason: 'unpaired' }, true);
    expect(await done.reason()).toBe('unpaired');
    for (const [state, reason] of [
      ['expired', 'timeout'],
      ['failed', 'request_failed'],
    ] as const) {
      const made = await rig();
      made.view.state = state;
      made.start();
      expect(await made.reason()).toBe(reason);
      expect(made.sockets).toEqual([]);
    }
  });

  it('is said when the device does not answer in time, and when the view closes while it asks', async () => {
    const late = await rig({ manualTimer: true });
    late.start();
    await until(() => late.posted.length === 1);
    late.deadline.run();
    expect(await late.reason()).toBe('timeout');
    const closed = await rig();
    const attachment = closed.start();
    attachment.close();
    await settle(30);
    expect(closed.states).toEqual([{ step: 'requesting' }, { step: 'ended', reason: 'closed' }]);
    expect(closed.t.client.calls.filter((call) => call.target.startsWith('/v1/device-requests/'))).toEqual([]);
  });
});

describe('the tunnel', () => {
  it("is refused when the hub's pairing is not for this session with a known access", async () => {
    const messages = [
      JSON.stringify({ type: 'paired', session: WINDOW, access: 'write' }),
      JSON.stringify({ type: 'paired', session: SESSION, access: 'admin' }),
      JSON.stringify({ type: 'joined', session: SESSION, access: 'read' }),
      '[]',
      'not json',
    ];
    for (const message of messages) {
      const made = await rig();
      made.start();
      const socket = await made.terminal();
      socket.onmessage!({ data: message });
      expect(await made.reason()).toBe('refused');
      expect(socket.closed).toBe(true);
    }
    const early = await rig();
    early.start();
    (await early.terminal()).onmessage!({ data: new ArrayBuffer(32) }); // a record before the pairing
    expect(await early.reason()).toBe('refused');
    const twice = await rig();
    const { socket } = await twice.attached();
    socket.onmessage!({ data: JSON.stringify({ type: 'paired', session: SESSION, access: 'write' }) });
    expect(await twice.reason()).toBe('refused');
  });

  it('ends with its reason when the socket closes, a record does not open or the device ends its side', async () => {
    // before the pairing a browser cannot tell a refusal from a hub it does not reach: both are `not_joined`
    for (const code of [POLICY_VIOLATION, 1006]) {
      const early = await rig();
      early.start();
      (await early.terminal()).onclose!({ code });
      expect(await early.reason()).toBe('not_joined');
    }
    // the hub's recheck of the person's right closes an open tunnel with a policy violation
    const refused = await rig();
    (await refused.attached()).socket.onclose!({ code: POLICY_VIOLATION });
    expect(await refused.reason()).toBe('refused');
    const lost = await rig();
    (await lost.attached()).socket.onclose!({ code: 1006 });
    expect(await lost.reason()).toBe('lost');
    const broken = await rig();
    (await broken.attached()).socket.onmessage!({ data: new ArrayBuffer(40) });
    expect(await broken.reason()).toBe('broken');
    const gone = await rig();
    await gone.attached();
    gone.deviceSend(NONE); // an empty chunk: the device's side of the stream ended
    expect(await gone.reason()).toBe('closed');
    const failing = await rig();
    const attached = await failing.attached();
    attached.socket.failing = true;
    expect(failing.attachment.write(utf8('x'))).toBe(true);
    expect(await failing.reason()).toBe('lost');
  });

  it('is not joined with a host key of another form, without a signed upgrade, or once the view closed', async () => {
    const odd = await rig();
    odd.start();
    await odd.terminal(lineOf(concat(string('ssh-ed25518'), odd.host.blob.subarray(15))));
    expect(await odd.reason()).toBe('host_key');
    expect(odd.sockets).toEqual([]);
    const unsigned = await rig({ protocols: () => Promise.reject(new HubError('unauthorized', 401)) });
    unsigned.start();
    await unsigned.terminal();
    expect(await unsigned.reason()).toBe('unauthorized');
    let release: (protocols: string[]) => void = () => undefined;
    const waiting = await rig({ protocols: () => new Promise((resolve) => (release = resolve)) });
    const attachment = waiting.start();
    await until(() => waiting.posted.length === 1);
    await waiting.respond({ step: 'terminal', key: b64uEncode(random(32)), host_key: lineOf(waiting.host.blob) });
    await until(() => waiting.last().step === 'connecting');
    await settle(10);
    attachment.close();
    release(['agent-tunnel-v1', 'auth']);
    await settle(10);
    expect([waiting.sockets, waiting.last()]).toEqual([[], { step: 'ended', reason: 'closed' }]);
  });

  it("ends when the VM's server is not the one of the sealed answer", async () => {
    const other = await hostKey();
    const made = await rig({ server: { presented: other.blob } });
    made.start();
    const socket = await made.terminal();
    await made.pair(socket);
    expect(await made.reason()).toBe('host_key');
    expect(made.steps()).not.toContain('attached');
  });
});

describe('pairedAccess', () => {
  it('reads the access of this session only', () => {
    const message = (fields: object) => JSON.stringify({ type: 'paired', session: SESSION, access: 'read', ...fields });
    expect(pairedAccess(message({}), SESSION)).toBe('read');
    expect(pairedAccess(message({ access: 'write' }), SESSION)).toBe('write');
    expect(pairedAccess(message({ access: 1 }), SESSION)).toBeNull();
    expect(pairedAccess(message({ type: 'other' }), SESSION)).toBeNull();
    expect(pairedAccess(message({}), WINDOW)).toBeNull();
    expect(pairedAccess('null', SESSION)).toBeNull();
    expect(pairedAccess('{', SESSION)).toBeNull();
  });
});
