// The data types of the SSH wire format (RFC 4251 section 5) for the SSH client of the browser terminal
// (`client.ts`, ADR-647): `byte`, `boolean`, `uint32`, `string`, `mpint` and `name-list`, written by the functions
// below and read by `Reader`. A `Reader` that runs out of bytes, and every other breach of the protocol, is an
// `SshError('protocol')`: the connection ends, nothing is guessed.
import { concat, fromUtf8, utf8 } from '../encoding/bytes';

/** Why an SSH connection failed (`SshClient`, `client.ts`). */
export type SshFailure = 'protocol' | 'host_key' | 'auth' | 'rekey';

export class SshError extends Error {
  readonly reason: SshFailure;

  constructor(reason: SshFailure) {
    super(reason);
    this.name = 'SshError';
    this.reason = reason;
  }
}

export const byte = (value: number): Uint8Array<ArrayBuffer> => Uint8Array.of(value);

export function uint32(value: number): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(4);
  new DataView(out.buffer).setUint32(0, value);
  return out;
}

/** `string`: the length and the bytes (a text is written as UTF-8). */
export function string(value: Uint8Array | string): Uint8Array<ArrayBuffer> {
  const raw = typeof value === 'string' ? utf8(value) : value;
  return concat(uint32(raw.length), raw);
}

/** `mpint` of an unsigned big-endian number: no leading zero bytes, one zero byte in front of a set top bit. */
export function mpint(unsigned: Uint8Array): Uint8Array<ArrayBuffer> {
  let start = 0;
  while (start < unsigned.length && unsigned[start] === 0) start += 1;
  const digits = unsigned.subarray(start);
  return string(digits.length > 0 && digits[0]! >= 0x80 ? concat(byte(0), digits) : digits);
}

export const nameList = (names: readonly string[]): Uint8Array<ArrayBuffer> => string(names.join(','));

/** Reads the fields of one message in order. */
export class Reader {
  readonly #data: Uint8Array;
  #at = 0;

  constructor(data: Uint8Array) {
    this.#data = data;
  }

  /** The next `length` bytes as they are. */
  bytes(length: number): Uint8Array {
    if (length > this.#data.length - this.#at) throw new SshError('protocol');
    this.#at += length;
    return this.#data.subarray(this.#at - length, this.#at);
  }

  byte(): number {
    return this.bytes(1)[0]!;
  }

  bool(): boolean {
    return this.byte() !== 0;
  }

  uint32(): number {
    const raw = this.bytes(4);
    return new DataView(raw.buffer, raw.byteOffset, 4).getUint32(0);
  }

  string(): Uint8Array {
    return this.bytes(this.uint32());
  }

  /** A `string` as text (names of algorithms, requests and channels are US-ASCII). */
  text(): string {
    return fromUtf8(this.string());
  }

  nameList(): string[] {
    return this.text().split(',');
  }

  /** The message must end here. */
  end(): void {
    if (this.#at !== this.#data.length) throw new SshError('protocol');
  }
}
