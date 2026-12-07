// The SSH client of the browser terminal (KONZEPT E-56 change of 2026-12-04, ADR-647): one SSH-2 connection from the
// page to the `sshd -i` the device starts in the session's VM (`agent_guest.attach`, ADR-544), so the terminal in the
// web page is end-to-end encrypted like the local window - the hub and the runner pass on SSH's ciphertext.
//
// It is the smallest client that speaks to that one server, on WebCrypto only (04-crypto.md section 1), and it offers
// exactly one algorithm of each kind; a server that does not take them is refused:
//
// - key exchange `curve25519-sha256` (RFC 8731) with the strict key exchange of OpenSSH (`kex-strict-c-v00@openssh.com`
//   / `kex-strict-s-v00@openssh.com`, required): until the keys are in use, nothing but the three messages of the
//   exchange is taken;
// - host key `ssh-ed25519` (RFC 8709): the key the server presents must be, byte for byte, the host key of the sealed
//   device response, and its signature over the exchange hash must verify (`host_key` otherwise) - there is no
//   "trust on first use" and no other key;
// - cipher `aes256-gcm@openssh.com` in both directions (`packets.ts`), no compression;
// - user authentication `publickey` with the Ed25519 key the page made for this one connection (`key.ts`: its private
//   part is a non-extractable `CryptoKey`), as the user the server allows (`auth` when it refuses);
// - one `session` channel with a pty and the `shell` request (the server's forced command runs, whatever is asked),
//   `window-change` for a new size, flow control in both directions.
//
// Not built, on purpose: a second key exchange (a server that asks for one, or a direction that reaches its packet
// limit, ends the connection with `rekey`; the terminal connects anew), other channels, forwarding of any kind,
// requests of the server (each is refused), passwords, host key algorithms or ciphers of another kind.
//
// The client is driven by its caller: `receive` takes the bytes of the server in order, `handlers.send` gets the bytes
// for the server in order. Everything unexpected ends the connection (`onEnd`, once) and nothing more is handed on.
import { concat, copy, equalBytes, fromUtf8, utf8 } from '../encoding/bytes';
import { random, sha256, subtle } from '../crypto/subtle';
import type { ConnectionKey } from './key';
import { GcmDirection, gcmKey, IV_BYTES, PacketReader, sealPacket } from './packets';
import { byte, mpint, nameList, Reader, SshError, type SshFailure, string, uint32 } from './wire';

export const VERSION = 'SSH-2.0-agent_web_1';
export const KEX = 'curve25519-sha256';
export const STRICT_CLIENT = 'kex-strict-c-v00@openssh.com';
export const STRICT_SERVER = 'kex-strict-s-v00@openssh.com';
export const HOST_KEY = 'ssh-ed25519';
export const CIPHER = 'aes256-gcm@openssh.com';
/** Named because the list must not be empty; never used, the cipher authenticates itself. */
export const MAC = 'hmac-sha2-256';
export const NONE = 'none';
/** The channel's number on this side. */
export const LOCAL_CHANNEL = 0;
/** Bytes the server may send before this side adjusts the window, and the largest data packet taken. */
export const WINDOW = 2 * 1024 * 1024;
export const MAX_PACKET = 32 * 1024;
/** Typed or pasted bytes kept while the server's window is closed; more is not taken (`write` answers false). */
export const PENDING_MAX = 1024 * 1024;
export const MAX_SIZE = 1000;

export const MSG = {
  DISCONNECT: 1,
  IGNORE: 2,
  DEBUG: 4,
  SERVICE_REQUEST: 5,
  SERVICE_ACCEPT: 6,
  KEXINIT: 20,
  NEWKEYS: 21,
  ECDH_INIT: 30,
  ECDH_REPLY: 31,
  USERAUTH_REQUEST: 50,
  USERAUTH_FAILURE: 51,
  USERAUTH_SUCCESS: 52,
  USERAUTH_BANNER: 53,
  GLOBAL_REQUEST: 80,
  REQUEST_FAILURE: 82,
  CHANNEL_OPEN: 90,
  CHANNEL_OPEN_CONFIRMATION: 91,
  CHANNEL_WINDOW_ADJUST: 93,
  CHANNEL_DATA: 94,
  CHANNEL_EXTENDED_DATA: 95,
  CHANNEL_EOF: 96,
  CHANNEL_CLOSE: 97,
  CHANNEL_REQUEST: 98,
  CHANNEL_SUCCESS: 99,
  CHANNEL_FAILURE: 100,
} as const;

/** How a connection ended: `closed` by the server (the program ended, a detach) or by `close()`, else why it failed. */
export type SshEnd = 'closed' | SshFailure;

export interface SshConfig {
  /** The server's host key in its wire form (`key.ts: publicBlob` of the sealed device response). */
  readonly hostKey: Uint8Array;
  /** The key of this connection. */
  readonly key: ConnectionKey;
  readonly user: string;
  /** The terminal type of the pty (`xterm-256color`). */
  readonly term: string;
  readonly cols: number;
  readonly rows: number;
}

export interface SshHandlers {
  /** Bytes for the server, in order. */
  readonly send: (bytes: Uint8Array) => void;
  /** Output of the program on the pty. */
  readonly onData: (bytes: Uint8Array) => void;
  /** The pty is there and the program runs: keys are taken from now on. */
  readonly onReady: () => void;
  /** The connection ended (once). */
  readonly onEnd: (end: SshEnd) => void;
}

type State = 'version' | 'kexinit' | 'ecdh' | 'newkeys' | 'service' | 'auth' | 'open' | 'pty' | 'shell' | 'ready';

const size = (value: number): number => Math.min(MAX_SIZE, Math.max(1, Math.floor(value)));

/** Whether `signature` (the wire form) is the host key's Ed25519 signature of `hash`. */
async function signedByHost(hostKey: Uint8Array, signature: Uint8Array, hash: Uint8Array): Promise<boolean> {
  try {
    const key = new Reader(hostKey);
    const signed = new Reader(signature);
    const named = key.text() === HOST_KEY && signed.text() === HOST_KEY;
    const imported = await subtle.importKey('raw', copy(key.string()), { name: 'Ed25519' }, false, ['verify']);
    return named && (await subtle.verify({ name: 'Ed25519' }, imported, copy(signed.string()), copy(hash)));
  } catch {
    return false;
  }
}

export class SshClient {
  readonly #config: SshConfig;
  readonly #handlers: SshHandlers;
  readonly #in = new PacketReader();
  #state: State = 'version';
  #ended = false;
  #work: Promise<void> = Promise.resolve();
  #out: Promise<void> = Promise.resolve();
  #sendGcm: GcmDirection | null = null;
  #receiveGcm: GcmDirection | null = null;
  #next: { readonly send: GcmDirection; readonly receive: GcmDirection } | null = null;
  #serverVersion: Uint8Array = new Uint8Array(0);
  #clientKexinit: Uint8Array = new Uint8Array(0);
  #serverKexinit: Uint8Array = new Uint8Array(0);
  #ephemeral: CryptoKeyPair | null = null;
  #clientPublic: Uint8Array = new Uint8Array(0);
  #sessionId: Uint8Array = new Uint8Array(0);
  #remote = 0;
  #window = 0;
  #maxPacket = 0;
  #consumed = 0;
  #pending: Uint8Array[] = [];
  #pendingBytes = 0;
  #cols: number;
  #rows: number;
  /** The size the server was told last (0 before the pty is asked for). */
  #ptyCols = 0;
  #ptyRows = 0;

  constructor(config: SshConfig, handlers: SshHandlers) {
    this.#config = config;
    this.#handlers = handlers;
    this.#cols = size(config.cols);
    this.#rows = size(config.rows);
  }

  /** Sends the version line and the offer of the key exchange. */
  start(): void {
    this.#clientKexinit = concat(
      byte(MSG.KEXINIT),
      random(16),
      nameList([KEX, STRICT_CLIENT]),
      nameList([HOST_KEY]),
      nameList([CIPHER]),
      nameList([CIPHER]),
      nameList([MAC]),
      nameList([MAC]),
      nameList([NONE]),
      nameList([NONE]),
      nameList([]),
      nameList([]),
      byte(0),
      uint32(0),
    );
    this.#post(this.#queue(() => Promise.resolve(utf8(`${VERSION}\r\n`))));
    this.#post(this.#send(this.#clientKexinit));
  }

  /** Takes the next bytes of the server; resolves when they are worked off. */
  receive(chunk: Uint8Array): Promise<void> {
    this.#work = this.#work.then(() => this.#process(chunk)).catch((error: unknown) => this.#fail(error));
    return this.#work;
  }

  /** Typed or pasted bytes for the program; false when they are not taken (not ready, ended, or too much waits). */
  write(data: Uint8Array): boolean {
    const fits = data.length > 0 && this.#pendingBytes + data.length <= PENDING_MAX;
    if (this.#state !== 'ready' || this.#ended || !fits) return false;
    this.#pending.push(copy(data));
    this.#pendingBytes += data.length;
    this.#post(this.#flush());
    return true;
  }

  /**
   * The new size of the terminal. Before the pty is asked for, the pty starts with it; while the pty or the program
   * is being started, it is sent as soon as the program runs; afterwards at once.
   */
  resize(cols: number, rows: number): void {
    this.#cols = size(cols);
    this.#rows = size(rows);
    if (this.#state === 'ready' && !this.#ended) this.#post(this.#sized());
  }

  /** Tells the server the size of the terminal when it is not the size the pty has. */
  async #sized(): Promise<void> {
    if (this.#cols === this.#ptyCols && this.#rows === this.#ptyRows) return;
    this.#ptyCols = this.#cols;
    this.#ptyRows = this.#rows;
    const change = concat(
      string('window-change'),
      byte(0),
      uint32(this.#cols),
      uint32(this.#rows),
      uint32(0),
      uint32(0),
    );
    await this.#send(concat(byte(MSG.CHANNEL_REQUEST), uint32(this.#remote), change));
  }

  /** Ends the connection from this side (the caller closes the transport, which ends the server). */
  close(): void {
    this.#finish('closed');
  }

  #finish(end: SshEnd): void {
    if (this.#ended) return;
    this.#ended = true;
    this.#pending = [];
    this.#handlers.onEnd(end);
  }

  #fail(error: unknown): void {
    this.#finish(error instanceof SshError ? error.reason : 'protocol');
  }

  /** A send nobody awaits: its failure ends the connection. */
  #post(sent: Promise<void>): void {
    sent.catch((error: unknown) => this.#fail(error));
  }

  /** Sends the bytes `make` gives after everything sent before them (nothing once the connection ended). */
  #queue(make: () => Promise<Uint8Array>): Promise<void> {
    const sent = this.#out.then(async () => {
      const bytes = await make();
      if (!this.#ended) this.#handlers.send(bytes);
    });
    this.#out = sent.catch(() => undefined);
    return sent;
  }

  /** Seals and sends `payload` under the keys in use when its turn comes. */
  #send(payload: Uint8Array): Promise<void> {
    return this.#queue(() => sealPacket(payload, this.#sendGcm, random));
  }

  async #process(chunk: Uint8Array): Promise<void> {
    if (this.#ended) return;
    this.#in.push(chunk);
    if (this.#state === 'version') {
      const line = this.#in.line();
      if (line === null) return;
      if (!fromUtf8(line).startsWith('SSH-2.0-')) throw new SshError('protocol');
      this.#serverVersion = line;
      this.#state = 'kexinit';
    }
    for (;;) {
      const payload = await this.#in.next(this.#receiveGcm);
      if (payload === null || this.#ended) return;
      await this.#handle(payload, new Reader(payload));
    }
  }

  async #handle(payload: Uint8Array, message: Reader): Promise<void> {
    const type = message.byte();
    // strict key exchange: until the keys are in use, only the messages of the exchange
    if (this.#receiveGcm === null) return this.#exchange(type, payload, message);
    if (type === MSG.DISCONNECT) return this.#finish('closed');
    if (type === MSG.IGNORE || type === MSG.DEBUG) return;
    if (type === MSG.KEXINIT) throw new SshError('rekey');
    if (type === MSG.GLOBAL_REQUEST) {
      message.string();
      if (message.bool()) await this.#send(byte(MSG.REQUEST_FAILURE));
      return;
    }
    if (this.#state === 'service' || this.#state === 'auth') return this.#login(type);
    return this.#channel(type, message);
  }

  async #exchange(type: number, payload: Uint8Array, message: Reader): Promise<void> {
    if (this.#state === 'kexinit' && type === MSG.KEXINIT) {
      message.bytes(16);
      const [kex, hostKeys, toServer, toClient, , , packToServer, packToClient] = Array.from({ length: 10 }, () =>
        message.nameList(),
      ) as [string[], string[], string[], string[], string[], string[], string[], string[]];
      const guessed = message.bool();
      message.uint32();
      message.end();
      const needed: [string[], string][] = [
        [kex, KEX],
        [kex, STRICT_SERVER],
        [hostKeys, HOST_KEY],
        [toServer, CIPHER],
        [toClient, CIPHER],
        [packToServer, NONE],
        [packToClient, NONE],
        [[String(guessed)], 'false'], // no guessed packet follows
      ];
      if (!needed.every(([offered, name]) => offered.includes(name))) throw new SshError('protocol');
      this.#serverKexinit = payload;
      this.#ephemeral = (await subtle.generateKey({ name: 'X25519' }, false, ['deriveBits'])) as CryptoKeyPair;
      this.#clientPublic = new Uint8Array(await subtle.exportKey('raw', this.#ephemeral.publicKey));
      await this.#send(concat(byte(MSG.ECDH_INIT), string(this.#clientPublic)));
      this.#state = 'ecdh';
    } else if (this.#state === 'ecdh' && type === MSG.ECDH_REPLY) {
      const hostKey = message.string();
      const serverPublic = message.string();
      const signature = message.string();
      message.end();
      if (!equalBytes(hostKey, this.#config.hostKey)) throw new SshError('host_key');
      await this.#keys(hostKey, serverPublic, signature);
      this.#state = 'newkeys';
    } else if (this.#state === 'newkeys' && type === MSG.NEWKEYS) {
      message.end();
      await this.#send(byte(MSG.NEWKEYS));
      this.#sendGcm = this.#next!.send;
      this.#receiveGcm = this.#next!.receive;
      await this.#send(concat(byte(MSG.SERVICE_REQUEST), string('ssh-userauth')));
      this.#state = 'service';
    } else throw new SshError('protocol');
  }

  /** The shared secret, the exchange hash with the host's signature over it, and the keys of both directions. */
  async #keys(hostKey: Uint8Array, serverPublic: Uint8Array, signature: Uint8Array): Promise<void> {
    const shared = await subtle
      .importKey('raw', copy(serverPublic), { name: 'X25519' }, false, [])
      .then((key) => subtle.deriveBits({ name: 'X25519', public: key }, this.#ephemeral!.privateKey, 256))
      .then((bits) => new Uint8Array(bits))
      .catch(() => new Uint8Array(32)); // a point the browser refuses counts like the all-zero secret
    if (shared.every((value) => value === 0)) throw new SshError('protocol');
    const secret = mpint(shared);
    const hash = await sha256(
      concat(
        string(VERSION),
        string(this.#serverVersion),
        string(this.#clientKexinit),
        string(this.#serverKexinit),
        string(hostKey),
        string(this.#clientPublic),
        string(serverPublic),
        secret,
      ),
    );
    if (!(await signedByHost(hostKey, signature, hash))) throw new SshError('host_key');
    const derive = (letter: string): Promise<Uint8Array> => sha256(concat(secret, hash, utf8(letter), hash));
    this.#sessionId = hash;
    this.#next = {
      send: new GcmDirection(await gcmKey(await derive('C'), 'encrypt'), (await derive('A')).subarray(0, IV_BYTES)),
      receive: new GcmDirection(await gcmKey(await derive('D'), 'decrypt'), (await derive('B')).subarray(0, IV_BYTES)),
    };
  }

  async #login(type: number): Promise<void> {
    if (this.#state === 'service' && type === MSG.SERVICE_ACCEPT) {
      const request = concat(
        byte(MSG.USERAUTH_REQUEST),
        string(this.#config.user),
        string('ssh-connection'),
        string('publickey'),
        byte(1),
        string(HOST_KEY),
        string(this.#config.key.blob),
      );
      const signed = concat(string(this.#sessionId), request);
      const signature = new Uint8Array(await subtle.sign({ name: 'Ed25519' }, this.#config.key.privateKey, signed));
      await this.#send(concat(request, string(concat(string(HOST_KEY), string(signature)))));
      this.#state = 'auth';
    } else if (this.#state === 'auth' && type === MSG.USERAUTH_SUCCESS) {
      const open = concat(string('session'), uint32(LOCAL_CHANNEL), uint32(WINDOW), uint32(MAX_PACKET));
      await this.#send(concat(byte(MSG.CHANNEL_OPEN), open));
      this.#state = 'open';
    } else if (this.#state === 'auth' && type === MSG.USERAUTH_FAILURE) throw new SshError('auth');
    else if (this.#state !== 'auth' || type !== MSG.USERAUTH_BANNER) throw new SshError('protocol');
  }

  #request(name: string, rest: Uint8Array = new Uint8Array(0)): Promise<void> {
    return this.#send(concat(byte(MSG.CHANNEL_REQUEST), uint32(this.#remote), string(name), byte(1), rest));
  }

  async #channel(type: number, message: Reader): Promise<void> {
    const opening = this.#state === 'open';
    if (message.uint32() !== LOCAL_CHANNEL || opening !== (type === MSG.CHANNEL_OPEN_CONFIRMATION)) {
      throw new SshError('protocol');
    }
    if (opening) {
      this.#remote = message.uint32();
      this.#window = message.uint32();
      this.#maxPacket = message.uint32();
      if (this.#maxPacket === 0) throw new SshError('protocol');
      this.#ptyCols = this.#cols;
      this.#ptyRows = this.#rows;
      const pty = concat(string(this.#config.term), uint32(this.#cols), uint32(this.#rows), uint32(0), uint32(0));
      await this.#request('pty-req', concat(pty, string(byte(0))));
      this.#state = 'pty';
    } else if (type === MSG.CHANNEL_SUCCESS && this.#state === 'pty') {
      await this.#request('shell');
      this.#state = 'shell';
    } else if (type === MSG.CHANNEL_SUCCESS && this.#state === 'shell') {
      this.#state = 'ready';
      this.#handlers.onReady();
      await this.#sized(); // a size that changed while the pty and the program were started
    } else if (type === MSG.CHANNEL_WINDOW_ADJUST) {
      this.#window += message.uint32();
      await this.#flush();
    } else if (type === MSG.CHANNEL_DATA) await this.#output(message.string());
    else if (type === MSG.CHANNEL_EXTENDED_DATA) {
      message.uint32();
      await this.#output(message.string());
    } else if (type === MSG.CHANNEL_REQUEST) {
      message.string();
      if (message.bool()) await this.#send(concat(byte(MSG.CHANNEL_FAILURE), uint32(this.#remote)));
    } else if (type === MSG.CHANNEL_CLOSE) this.#finish('closed');
    else if (type !== MSG.CHANNEL_EOF) throw new SshError('protocol');
  }

  async #output(data: Uint8Array): Promise<void> {
    this.#handlers.onData(data);
    this.#consumed += data.length;
    if (this.#consumed < WINDOW / 2) return;
    const adjust = concat(byte(MSG.CHANNEL_WINDOW_ADJUST), uint32(this.#remote), uint32(this.#consumed));
    this.#consumed = 0;
    await this.#send(adjust);
  }

  /** Sends what waits, as far as the server's window allows. */
  async #flush(): Promise<void> {
    while (this.#pending.length > 0 && this.#window > 0) {
      const head = this.#pending[0]!;
      const length = Math.min(head.length, this.#window, this.#maxPacket);
      if (length === head.length) this.#pending.shift();
      else this.#pending[0] = head.subarray(length);
      this.#window -= length;
      this.#pendingBytes -= length;
      await this.#send(concat(byte(MSG.CHANNEL_DATA), uint32(this.#remote), string(head.subarray(0, length))));
    }
  }
}
