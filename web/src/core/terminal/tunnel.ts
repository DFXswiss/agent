// The records of a terminal tunnel on the browser's side (ADR-106 section 3, ADR-544, KONZEPT E-56 change of
// 2026-12-04), twin of `agent_runner.vnc.tunnel`: the device draws a fresh 32-byte tunnel key for the request and sends
// it inside the sealed response (`step: "terminal"`); each direction has its own key, `HKDF-SHA256(key, salt = the
// request ID's 16 bytes, info = "agent-vnc-v1\0" + direction)` with `c2d` (client to device) or `d2c`; a record is one
// binary WebSocket message `AES-256-GCM(k_direction, nonce, chunk)` whose nonce is the record's number in its
// direction (12 bytes big endian, from 0, never sent). A record the hub drops, repeats, reorders or changes does not
// open and ends the tunnel (`TunnelBroken`). A chunk holds 1 to `CHUNK` bytes of the SSH stream; an empty chunk ends
// its direction. The keys are non-extractable `CryptoKey`s; the hub never sees what the records carry.
import { concat, utf8 } from '../encoding/bytes';
import { open, seal, TAG_BYTES } from '../crypto/aead';
import { hkdfAesKey } from '../crypto/kdf';

export const KEY_BYTES = 32;
export const CHUNK = 16 * 1024;
export const RECORD_MAX = CHUNK + TAG_BYTES;
const INFO = utf8('agent-vnc-v1\u0000');
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A record that does not open, or a message that is no record. */
export class TunnelBroken extends Error {
  constructor() {
    super('record_invalid');
    this.name = 'TunnelBroken';
  }
}

/** The 16 bytes of a UUID in its text form. */
export function uuidBytes(id: string): Uint8Array<ArrayBuffer> {
  if (!UUID_RE.test(id)) throw new TypeError('request id');
  const hex = id.replaceAll('-', '');
  return Uint8Array.from({ length: 16 }, (_, index) => parseInt(hex.slice(index * 2, index * 2 + 2), 16));
}

/** The key of one direction (`c2d` or `d2c`). */
export function directionKey(key: Uint8Array, requestId: string, direction: 'c2d' | 'd2c'): Promise<CryptoKey> {
  if (key.length !== KEY_BYTES) throw new TypeError('tunnel key length');
  return hkdfAesKey(key, concat(INFO, utf8(direction)), uuidBytes(requestId));
}

/** The nonce of record `number`. */
export function nonceOf(number: number): Uint8Array<ArrayBuffer> {
  const nonce = new Uint8Array(12);
  new DataView(nonce.buffer).setBigUint64(4, BigInt(number));
  return nonce;
}

/** The client's side of a tunnel: `seal` what it sends and `open` what it receives, each strictly in order. */
export class ClientTunnel {
  #sent = 0;
  #received = 0;

  private constructor(
    private readonly sendKey: CryptoKey,
    private readonly receiveKey: CryptoKey,
  ) {}

  static async create(key: Uint8Array, requestId: string): Promise<ClientTunnel> {
    return new ClientTunnel(await directionKey(key, requestId, 'c2d'), await directionKey(key, requestId, 'd2c'));
  }

  /** The record of the next chunk (0 to `CHUNK` bytes; an empty one ends this direction). */
  async seal(chunk: Uint8Array): Promise<Uint8Array<ArrayBuffer>> {
    if (chunk.length > CHUNK) throw new RangeError('chunk too large');
    const number = this.#sent++;
    return seal(this.sendKey, nonceOf(number), chunk, new Uint8Array(0));
  }

  /** The chunk of the next record; `TunnelBroken` for anything that does not open as the next record. */
  async open(record: unknown): Promise<Uint8Array<ArrayBuffer>> {
    if (!(record instanceof Uint8Array) || record.length < TAG_BYTES || record.length > RECORD_MAX) {
      throw new TunnelBroken();
    }
    const number = this.#received++; // taken before the await: records open in the order they arrived
    try {
      return await open(this.receiveKey, nonceOf(number), record, new Uint8Array(0));
    } catch {
      throw new TunnelBroken(); // `decrypt_failed`: forged, dropped, repeated or reordered
    }
  }
}
