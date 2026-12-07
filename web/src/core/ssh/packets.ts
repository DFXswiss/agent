// The binary packets of SSH (RFC 4253 section 6) for the SSH client of the browser terminal (`client.ts`, ADR-647):
// before the key exchange in clear, after it with `aes256-gcm@openssh.com` (RFC 5647 as OpenSSH uses it, PROTOCOL
// section 1.6) - the only cipher this client offers.
//
// A packet is `uint32 packet_length, byte padding_length, payload, padding`. In clear the whole packet is a multiple
// of 8 bytes. Under AES-GCM the length stays in clear and is the additional data; `padding_length, payload, padding`
// is a multiple of 16 bytes, encrypted, and followed by the 16-byte tag. The nonce of a direction is its 12-byte IV
// of the key exchange whose last 8 bytes count the packets (big endian, with carry). There is no other MAC and no
// compression. A direction that sealed or opened `PACKET_LIMIT` packets ends the connection (`rekey`): this client
// does not exchange keys a second time, a new connection does.
import { concat, copy } from '../encoding/bytes';
import { subtle } from '../crypto/subtle';
import { Reader, SshError, uint32 } from './wire';

export const TAG_BYTES = 16;
export const IV_BYTES = 12;
/** The longest `packet_length` taken (OpenSSH's own bound). */
export const PACKET_MAX = 256 * 1024;
/** The longest version line (RFC 4253 section 4.2). */
export const LINE_MAX = 255;
/** Packets of one direction under one key; far below the bound of AES-GCM (2^32 blocks per nonce space). */
export const PACKET_LIMIT = 2 ** 31;
const CLEAR_BLOCK = 8;
const GCM_BLOCK = 16;
const MIN_PADDING = 4;

/** One direction under `aes256-gcm@openssh.com`: its key and the nonce of its next packet. */
export class GcmDirection {
  readonly #key: CryptoKey;
  readonly #iv: Uint8Array<ArrayBuffer>;
  #left: number;

  constructor(key: CryptoKey, iv: Uint8Array, limit = PACKET_LIMIT) {
    if (iv.length !== IV_BYTES) throw new SshError('protocol');
    this.#key = key;
    this.#iv = copy(iv);
    this.#left = limit;
  }

  /** The AES-GCM parameters of the next packet with `length` as additional data; the nonce then counts on. */
  #next(length: Uint8Array): AesGcmParams {
    if (this.#left === 0) throw new SshError('rekey');
    this.#left -= 1;
    const iv = copy(this.#iv);
    for (let index = IV_BYTES - 1; index >= IV_BYTES - 8; index -= 1) {
      this.#iv[index] = (this.#iv[index]! + 1) & 0xff;
      if (this.#iv[index] !== 0) break;
    }
    return { name: 'AES-GCM', iv, additionalData: copy(length) };
  }

  async seal(length: Uint8Array, inner: Uint8Array): Promise<Uint8Array<ArrayBuffer>> {
    return new Uint8Array(await subtle.encrypt(this.#next(length), this.#key, copy(inner)));
  }

  /** The opened `padding_length, payload, padding`; a packet that does not open is `protocol`. */
  async open(length: Uint8Array, sealed: Uint8Array): Promise<Uint8Array<ArrayBuffer>> {
    const params = this.#next(length);
    try {
      return new Uint8Array(await subtle.decrypt(params, this.#key, copy(sealed)));
    } catch {
      throw new SshError('protocol');
    }
  }
}

/** A non-extractable AES-256-GCM key of one direction from its 32 bytes. */
export function gcmKey(raw: Uint8Array, usage: 'encrypt' | 'decrypt'): Promise<CryptoKey> {
  return subtle.importKey('raw', copy(raw), { name: 'AES-GCM' }, false, [usage]);
}

/** The packet of `payload`: in clear without `gcm`, else sealed. `random(n)` gives the padding. */
export async function sealPacket(
  payload: Uint8Array,
  gcm: GcmDirection | null,
  random: (length: number) => Uint8Array,
): Promise<Uint8Array<ArrayBuffer>> {
  const block = gcm === null ? CLEAR_BLOCK : GCM_BLOCK;
  const counted = 1 + payload.length + (gcm === null ? 4 : 0);
  let padding = block - (counted % block);
  if (padding < MIN_PADDING) padding += block;
  const inner = concat(Uint8Array.of(padding), payload, random(padding));
  const length = uint32(inner.length);
  return concat(length, gcm === null ? inner : await gcm.seal(length, inner));
}

/** The bytes received so far, read as the version line and then packet by packet. */
export class PacketReader {
  #buffer: Uint8Array<ArrayBuffer> = new Uint8Array(0);

  push(chunk: Uint8Array): void {
    this.#buffer = concat(this.#buffer, chunk);
  }

  /** The first line without its line end, null while it is incomplete; `protocol` when it is too long. */
  line(): Uint8Array | null {
    const end = this.#buffer.indexOf(0x0a);
    if (end < 0 ? this.#buffer.length > LINE_MAX : end > LINE_MAX) throw new SshError('protocol');
    if (end < 0) return null;
    const line = this.#buffer.subarray(0, end > 0 && this.#buffer[end - 1] === 0x0d ? end - 1 : end);
    this.#buffer = this.#buffer.slice(end + 1);
    return line;
  }

  /** The payload of the next packet, null while it is incomplete; `protocol` for a packet of a wrong form. */
  async next(gcm: GcmDirection | null): Promise<Uint8Array | null> {
    if (this.#buffer.length < 4) return null;
    const lengthBytes = this.#buffer.subarray(0, 4);
    const length = new Reader(lengthBytes).uint32();
    const block = gcm === null ? CLEAR_BLOCK : GCM_BLOCK;
    const counted = length + (gcm === null ? 4 : 0);
    if (length > PACKET_MAX || length < 1 + MIN_PADDING || counted % block !== 0) throw new SshError('protocol');
    const total = 4 + length + (gcm === null ? 0 : TAG_BYTES);
    if (this.#buffer.length < total) return null;
    const body = this.#buffer.subarray(4, total);
    const inner = gcm === null ? body : await gcm.open(lengthBytes, body);
    this.#buffer = this.#buffer.slice(total);
    const padding = inner[0]!;
    if (padding < MIN_PADDING || padding >= inner.length) throw new SshError('protocol');
    return inner.subarray(1, inner.length - padding);
  }
}
