// A double of the one SSH server the browser terminal talks to (`sshd -i` of `agent_guest.attach`, OpenSSH 9.6), for
// the unit tests of `core/ssh/client.ts`: it answers as that server does - its version line and KEXINIT at once, the
// strict key exchange, `ssh-userauth` with a verified `publickey` request, a session channel that starts with a
// closed window and opens it before the pty reply (as OpenSSH does), pty, shell, window changes and data - and a test
// changes one step at a time (`options`, `intercept`) or sends any packet itself (`packet`, `raw`). The real server is
// in `sshd.test.ts` (run where `sshd` is installed and the tests run as root) and in the end-to-end test
// (`tests/platform/hub/stream/test_browser_terminal_e2e.py`), which keep this double honest.
import { concat, copy, equalBytes, utf8 } from '../../../src/core/encoding/bytes';
import { random, sha256, subtle } from '../../../src/core/crypto/subtle';
import { CIPHER, HOST_KEY, KEX, MSG, NONE, STRICT_SERVER } from '../../../src/core/ssh/client';
import { GcmDirection, gcmKey, IV_BYTES, PacketReader, sealPacket } from '../../../src/core/ssh/packets';
import { byte, mpint, nameList, Reader, string, uint32 } from '../../../src/core/ssh/wire';

export const SERVER_VERSION = 'SSH-2.0-OpenSSH_9.6p1 double';
export const SERVER_CHANNEL = 7;

export interface HostKey {
  readonly privateKey: CryptoKey;
  readonly blob: Uint8Array<ArrayBuffer>;
}

export async function hostKey(): Promise<HostKey> {
  const pair = (await subtle.generateKey({ name: 'Ed25519' }, false, ['sign', 'verify'])) as CryptoKeyPair;
  const raw = new Uint8Array(await subtle.exportKey('raw', pair.publicKey));
  return { privateKey: pair.privateKey, blob: concat(string(HOST_KEY), string(raw)) };
}

export interface ServerOptions {
  readonly host: HostKey;
  /** The public key blob the server lets in (its signature is verified). */
  readonly authorized: Uint8Array;
  readonly version?: string;
  readonly kex?: readonly string[];
  readonly hostKeys?: readonly string[];
  readonly ciphers?: readonly string[];
  /** The ciphers to the client when they differ from `ciphers`. */
  readonly ciphersBack?: readonly string[];
  readonly compression?: readonly string[];
  /** The compression to the client when it differs from `compression`. */
  readonly compressionBack?: readonly string[];
  readonly guessed?: boolean;
  /** Presented instead of the host key's blob. */
  readonly presented?: Uint8Array;
  /** The server's ephemeral public key as sent (default: a real one). */
  readonly ephemeral?: Uint8Array;
  /** Changes the signature blob before it is sent. */
  readonly signature?: (blob: Uint8Array) => Uint8Array;
  readonly maxPacket?: number;
  /** The window the server opens before the pty reply (OpenSSH: 2 MiB). */
  readonly window?: number;
  /** Takes a message of the client instead of the double; true when it did. */
  readonly intercept?: (type: number, message: Reader, server: SshServer) => boolean | Promise<boolean>;
}

export interface Received {
  readonly type: number;
  readonly payload: Uint8Array;
}

export class SshServer {
  readonly received: Received[] = [];
  readonly data: Uint8Array[] = [];
  readonly sizes: [number, number][] = [];
  term = '';
  user = '';
  client = -1;
  adjusted = 0;
  readonly #options: ServerOptions;
  readonly #send: (bytes: Uint8Array) => void;
  readonly #in = new PacketReader();
  #work: Promise<void> = Promise.resolve();
  #sendGcm: GcmDirection | null = null;
  #receiveGcm: GcmDirection | null = null;
  #next: { send: GcmDirection; receive: GcmDirection } | null = null;
  #clientVersion: Uint8Array | null = null;
  #clientKexinit: Uint8Array = new Uint8Array(0);
  #kexinit: Uint8Array = new Uint8Array(0);
  #sessionId: Uint8Array = new Uint8Array(0);

  constructor(options: ServerOptions, send: (bytes: Uint8Array) => void) {
    this.#options = options;
    this.#send = send;
  }

  get version(): string {
    return this.#options.version ?? SERVER_VERSION;
  }

  /** The version line and the KEXINIT, as `sshd` sends them at once. */
  async start(): Promise<void> {
    const options = this.#options;
    this.#kexinit = concat(
      byte(MSG.KEXINIT),
      random(16),
      nameList(options.kex ?? ['sntrup761x25519-sha512@openssh.com', KEX, 'ext-info-s', STRICT_SERVER]),
      nameList(options.hostKeys ?? [HOST_KEY]),
      nameList(options.ciphers ?? ['chacha20-poly1305@openssh.com', CIPHER]),
      nameList(options.ciphersBack ?? options.ciphers ?? ['chacha20-poly1305@openssh.com', CIPHER]),
      nameList(['umac-64-etm@openssh.com']),
      nameList(['umac-64-etm@openssh.com']),
      nameList(options.compression ?? [NONE, 'zlib@openssh.com']),
      nameList(options.compressionBack ?? options.compression ?? [NONE, 'zlib@openssh.com']),
      nameList([]),
      nameList([]),
      byte(options.guessed === true ? 1 : 0),
      uint32(0),
    );
    this.#send(utf8(`${this.version}\r\n`));
    await this.packet(this.#kexinit);
  }

  /** Sends bytes as they are. */
  raw(bytes: Uint8Array): void {
    this.#send(bytes);
  }

  /** One packet under the keys in use, not sent. */
  sealed(payload: Uint8Array): Promise<Uint8Array> {
    return sealPacket(payload, this.#sendGcm, random);
  }

  /** Sends one packet under the keys in use. */
  async packet(payload: Uint8Array): Promise<void> {
    this.#send(await this.sealed(payload));
  }

  /** A channel message to the client's channel. */
  channel(type: number, ...fields: Uint8Array[]): Promise<void> {
    return this.packet(concat(byte(type), uint32(this.client), ...fields));
  }

  output(text: string): Promise<void> {
    return this.channel(MSG.CHANNEL_DATA, string(text));
  }

  receive(chunk: Uint8Array): Promise<void> {
    this.#work = this.#work.then(() => this.#process(chunk));
    return this.#work;
  }

  /** Everything received so far is worked off. */
  settled(): Promise<void> {
    return this.#work;
  }

  async #process(chunk: Uint8Array): Promise<void> {
    this.#in.push(chunk);
    if (this.#clientVersion === null) {
      this.#clientVersion = this.#in.line();
      if (this.#clientVersion === null) return;
    }
    for (;;) {
      const payload = await this.#in.next(this.#receiveGcm);
      if (payload === null) return;
      this.received.push({ type: payload[0]!, payload });
      const taken = await this.#options.intercept?.(payload[0]!, new Reader(payload.subarray(1)), this);
      if (taken !== true) await this.#handle(payload[0]!, payload, new Reader(payload.subarray(1)));
    }
  }

  async #handle(type: number, payload: Uint8Array, message: Reader): Promise<void> {
    if (type === MSG.KEXINIT) this.#clientKexinit = payload;
    else if (type === MSG.ECDH_INIT) await this.#exchange(message.string());
    else if (type === MSG.NEWKEYS) this.#receiveGcm = this.#next!.receive;
    else if (type === MSG.SERVICE_REQUEST)
      await this.packet(concat(byte(MSG.SERVICE_ACCEPT), string(message.string())));
    else if (type === MSG.USERAUTH_REQUEST) await this.#login(payload, message);
    else if (type === MSG.CHANNEL_OPEN) {
      message.string();
      this.client = message.uint32();
      const maxPacket = this.#options.maxPacket ?? 32768;
      await this.channel(MSG.CHANNEL_OPEN_CONFIRMATION, uint32(SERVER_CHANNEL), uint32(0), uint32(maxPacket));
    } else if (type === MSG.CHANNEL_REQUEST) await this.#request(message);
    else if (type === MSG.CHANNEL_DATA) {
      message.uint32();
      this.data.push(copy(message.string()));
    } else if (type === MSG.CHANNEL_WINDOW_ADJUST) {
      message.uint32();
      this.adjusted += message.uint32();
    }
  }

  async #exchange(clientPublic: Uint8Array): Promise<void> {
    const options = this.#options;
    const pair = (await subtle.generateKey({ name: 'X25519' }, false, ['deriveBits'])) as CryptoKeyPair;
    const own = new Uint8Array(await subtle.exportKey('raw', pair.publicKey));
    const peer = await subtle.importKey('raw', copy(clientPublic), { name: 'X25519' }, false, []);
    const shared = new Uint8Array(await subtle.deriveBits({ name: 'X25519', public: peer }, pair.privateKey, 256));
    const secret = mpint(shared);
    const presented = options.presented ?? options.host.blob;
    const sent = options.ephemeral ?? own;
    const hash = await sha256(
      concat(
        string(this.#clientVersion!),
        string(this.version),
        string(this.#clientKexinit),
        string(this.#kexinit),
        string(presented),
        string(clientPublic),
        string(sent),
        secret,
      ),
    );
    const signed = new Uint8Array(await subtle.sign({ name: 'Ed25519' }, options.host.privateKey, hash));
    const blob = concat(string(HOST_KEY), string(signed));
    const signature = options.signature?.(blob) ?? blob;
    await this.packet(concat(byte(MSG.ECDH_REPLY), string(presented), string(sent), string(signature)));
    await this.packet(byte(MSG.NEWKEYS));
    const derive = (letter: string): Promise<Uint8Array> => sha256(concat(secret, hash, utf8(letter), hash));
    this.#sessionId = hash;
    this.#sendGcm = new GcmDirection(
      await gcmKey(await derive('D'), 'encrypt'),
      (await derive('B')).subarray(0, IV_BYTES),
    );
    this.#next = {
      send: this.#sendGcm,
      receive: new GcmDirection(await gcmKey(await derive('C'), 'decrypt'), (await derive('A')).subarray(0, IV_BYTES)),
    };
  }

  async #login(payload: Uint8Array, message: Reader): Promise<void> {
    this.user = message.text();
    const service = message.text();
    const method = message.text();
    const signedRequest = message.bool();
    const algorithm = message.text();
    const blob = message.string();
    const signature = new Reader(message.string());
    const body = payload.subarray(0, payload.length - (4 + 4 + HOST_KEY.length + 4 + 64));
    const key = await subtle.importKey('raw', copy(blob.subarray(19, 51)), { name: 'Ed25519' }, false, ['verify']);
    const named = service === 'ssh-connection' && method === 'publickey' && signedRequest && algorithm === HOST_KEY;
    const verified =
      signature.text() === HOST_KEY &&
      (await subtle.verify({ name: 'Ed25519' }, key, copy(signature.string()), concat(string(this.#sessionId), body)));
    const allowed = equalBytes(blob, this.#options.authorized);
    if (named && verified && allowed) await this.packet(byte(MSG.USERAUTH_SUCCESS));
    else await this.packet(concat(byte(MSG.USERAUTH_FAILURE), nameList(['publickey']), byte(0)));
  }

  async #request(message: Reader): Promise<void> {
    message.uint32();
    const name = message.text();
    const wants = message.bool();
    if (name === 'pty-req') {
      this.term = message.text();
      this.sizes.push([message.uint32(), message.uint32()]);
      await this.channel(MSG.CHANNEL_WINDOW_ADJUST, uint32(this.#options.window ?? 2 * 1024 * 1024));
    } else if (name === 'window-change') this.sizes.push([message.uint32(), message.uint32()]);
    if (wants) await this.channel(MSG.CHANNEL_SUCCESS);
  }
}
