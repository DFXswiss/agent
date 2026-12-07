// The world of the browser terminal for the tests of `core/terminal/attach.ts` and of its view: the hub answers of a
// device that offers the terminal (the device list, the sealed request taken, the device's sealed answers), a stand-in
// for the WebSocket, and behind it the device's end of the tunnel (the same records, the device's direction) with the
// double of the VM's SSH server (`../ssh/server.ts`).
import { expect, vi } from 'vitest';
import { open as aeadOpen, seal as aeadSeal } from '../../../src/core/crypto/aead';
import { openRequest, sealResponse } from '../../../src/core/crypto/request';
import { random } from '../../../src/core/crypto/subtle';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { concat, fromUtf8, utf8 } from '../../../src/core/encoding/bytes';
import { formatTime } from '../../../src/core/encoding/time';
import { setLog } from '../../../src/core/store/slices/orgs';
import { noteResponse } from '../../../src/core/store/slices/requests';
import {
  attach,
  type Attachment,
  type AttachState,
  START_MS,
  type TunnelSocket,
} from '../../../src/core/terminal/attach';
import { CHUNK, directionKey, nonceOf } from '../../../src/core/terminal/tunnel';
import { actor, T0 } from '../log/world';
import { hostKey, type ServerOptions, SshServer } from '../ssh/server';
import { taskWorld } from '../tasks/world';

export const SESSION = '0190f000-0000-7000-8000-0000000000e1';
export const WINDOW = '0190f000-0000-7000-8000-0000000000e2';
export const NONE = new Uint8Array(0);
export const lineOf = (blob: Uint8Array): string => `ssh-ed25519 ${btoa(String.fromCharCode(...blob))}`;
export const settle = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));
export const until = (check: () => boolean): Promise<void> =>
  vi.waitFor(
    () => {
      if (!check()) throw new Error('not yet');
    },
    { timeout: 5000, interval: 2 },
  );

export class FakeSocket implements TunnelSocket {
  binaryType = '';
  onmessage: ((event: { readonly data: unknown }) => void) | null = null;
  onclose: ((event: { readonly code: number }) => void) | null = null;
  readonly sent: Uint8Array[] = [];
  closed = false;
  failing = false;
  onSent: (record: Uint8Array) => void = () => undefined;

  constructor(
    readonly url: string,
    readonly protocols: string[],
  ) {}

  send(data: Uint8Array<ArrayBuffer>): void {
    if (this.failing) throw new Error('the socket is gone');
    this.sent.push(data);
    this.onSent(data);
  }

  close(): void {
    this.closed = true;
  }
}

const open: Attachment[] = [];

/** Ends every connection a test left open. */
export function closeAll(): void {
  for (const attachment of open.splice(0)) attachment.close();
}

export interface RigOptions {
  readonly features?: readonly string[] | null;
  readonly listed?: boolean;
  readonly server?: Partial<ServerOptions>;
  readonly manualTimer?: boolean;
  readonly protocols?: () => Promise<string[]>;
}

export async function rig(options: RigOptions = {}) {
  const t = await taskWorld();
  const device = await actor('org-device');
  await t.world.admitDevice(t.me, device, [t.wg]);
  setLog(t.store, t.org, t.world.log!);
  const host = await hostKey();
  const tunnelKey = random(32);
  const responses: unknown[] = [];
  const posted: { envelope: { header: { id: string } }; slot: string }[] = [];
  const view = { state: 'delivered' };
  const item = {
    device_id: device.id,
    kind: 'org',
    org_id: t.org,
    wg_ids: [t.wg],
    online: true,
    last_seen_at: null,
    ...(options.features !== null && { features: options.features ?? ['terminal'] }),
  };
  t.client.on('GET /v1/me/devices', () => ({ devices: options.listed === false ? [] : [item] }));
  t.client.on('POST /v1/device-requests', (body) => {
    const request = body as (typeof posted)[number];
    posted.push(request);
    const id = request.envelope.header.id;
    t.client.on(`GET /v1/device-requests/${id}`, () => ({
      request_id: id,
      kind: 'terminal.attach',
      device_id: device.id,
      state: view.state,
      created_at: formatTime(T0),
      expires_at: formatTime(T0 + 3600_000),
      responses: [...responses],
    }));
    return { request_id: id, state: 'pending' };
  });
  const states: AttachState[] = [];
  const sockets: FakeSocket[] = [];
  const deadline: { run: () => void; stopped: number } = { run: () => undefined, stopped: 0 };
  const made = {
    t,
    device,
    host,
    posted,
    states,
    sockets,
    deadline,
    view,
    screen: '',
    server: null as SshServer | null,
    attachment: null as unknown as Attachment,
    /** The device's next record of the tunnel with `bytes` as its chunk (set by `pair`). */
    deviceSend: (bytes: Uint8Array): void => void bytes,
    id: () => posted[0]!.envelope.header.id,
    steps: () => states.map((state) => state.step),
    /** The newest state `start` reported (before the first one, and for a view that reports its own: requesting). */
    last: (): AttachState => states.at(-1) ?? { step: 'requesting' },
    /** The WebSocket the page opens (a view's test puts it in the place of the browser's `WebSocket`). */
    socket: (url: string, protocols: string[]): FakeSocket => {
      const socket = new FakeSocket(url, protocols);
      sockets.push(socket);
      return socket;
    },
    reason: async (): Promise<string> => {
      await until(() => made.last().step === 'ended');
      return (made.last() as { reason: string }).reason;
    },
    /** A device answer, sealed to the user and signed by the device; the page is told that it is there. */
    respond: async (body: unknown, final = false): Promise<void> => {
      const seq = responses.length + 1;
      const header = {
        v: 1,
        id: `0190f000-0000-7000-8000-00000000010${seq}`,
        user: t.me.id,
        device: device.id,
        kind: 'terminal.attach',
        in_reply_to: made.id(),
        seq,
        final,
        ts: formatTime(T0),
        enc_alg: 'HPKE-X25519-A256GCM',
      };
      const plain = utf8(JSON.stringify(body));
      const envelope = await sealResponse(header, t.me.identity.kemPublic(), plain, device.identity.sig.privateKey);
      responses.push({ seq, envelope, created_at: formatTime(T0) });
      noteResponse(t.store, made.id(), seq);
    },
    /** An answer that is not the device's (a hub that makes one up): listed, but it does not verify. */
    forge: (): void => {
      const seq = responses.length + 1;
      responses.push({ seq, envelope: { header: {}, ct: '', sig: '' }, created_at: formatTime(T0) });
      noteResponse(t.store, made.id(), seq);
    },
    /** The device's `terminal` answer and the socket the page then opens. */
    terminal: async (hostLine = lineOf(host.blob)): Promise<FakeSocket> => {
      await until(() => posted.length === 1);
      await made.respond({ step: 'terminal', key: b64uEncode(tunnelKey), host_key: hostLine });
      await until(() => sockets.length === 1 || made.last().step === 'ended');
      return sockets[0]!;
    },
    /** The device's end of the tunnel behind `socket` with the VM's server, paired by the hub with `access`. */
    pair: async (socket: FakeSocket, access = 'write'): Promise<SshServer> => {
      const sealKey = await directionKey(tunnelKey, made.id(), 'd2c');
      const openKey = await directionKey(tunnelKey, made.id(), 'c2d');
      let sealed = 0;
      let opened = 0;
      let inbound: Promise<void> = Promise.resolve();
      let outbound: Promise<void> = Promise.resolve();
      const body = await openRequest(device.identity.kem, posted[0]!.envelope, t.me.identity.sigPublic());
      const request = JSON.parse(fromUtf8(body)) as { public_key: string };
      const authorized = Uint8Array.from(atob(request.public_key.split(' ')[1]!), (char) => char.charCodeAt(0));
      made.deviceSend = (bytes) => {
        const record = aeadSeal(sealKey, nonceOf(sealed++), bytes, NONE);
        outbound = outbound.then(async () => socket.onmessage?.({ data: (await record).buffer }));
      };
      const server = new SshServer({ host, authorized, ...options.server }, (bytes) => made.deviceSend(bytes));
      socket.onSent = (record) => {
        const chunk = aeadOpen(openKey, nonceOf(opened++), record, NONE);
        inbound = inbound.then(async () => {
          expect(record.length).toBeLessThanOrEqual(CHUNK + 16);
          await server.receive(await chunk);
        });
      };
      made.server = server;
      socket.onmessage!({ data: JSON.stringify({ type: 'paired', session: SESSION, access }) });
      for (const record of socket.sent.splice(0)) socket.onSent(record);
      await server.start();
      return server;
    },
    start: (input: { device?: string; cols?: number; rows?: number } = {}): Attachment => {
      made.attachment = attach(
        {
          context: t.context,
          client: { upgradeProtocols: options.protocols ?? (async (target) => ['agent-tunnel-v1', `auth:${target}`]) },
          socket: made.socket,
          origin: 'wss://hub.example',
          ...(options.manualTimer === true && {
            timer: {
              start: (run: () => void, ms: number) => {
                expect(ms).toBe(START_MS);
                deadline.run = run;
                return 'deadline';
              },
              stop: (handle: unknown) => {
                expect(handle).toBe('deadline');
                deadline.stopped += 1;
              },
            },
          }),
        },
        {
          session: SESSION,
          device: input.device ?? device.id,
          window: WINDOW,
          cols: input.cols ?? 100,
          rows: input.rows ?? 30,
        },
        { onState: (state) => states.push(state), onData: (bytes) => (made.screen += fromUtf8(bytes)) },
      );
      open.push(made.attachment);
      return made.attachment;
    },
    attached: async (access = 'write'): Promise<{ socket: FakeSocket; server: SshServer }> => {
      made.start();
      const socket = await made.terminal();
      const server = await made.pair(socket, access);
      await until(() => ['attached', 'ended'].includes(made.last().step));
      expect(made.last()).toEqual({ step: 'attached', access });
      return { socket, server };
    },
  };
  return made;
}

export const typed = (server: SshServer): string => fromUtf8(concat(...server.data));
