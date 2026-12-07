// The binary packets of SSH (`core/ssh/packets.ts`): in clear and under aes256-gcm@openssh.com.
import { describe, expect, it } from 'vitest';
import { concat, fromHex, toHex, utf8 } from '../../../src/core/encoding/bytes';
import { subtle } from '../../../src/core/crypto/subtle';
import {
  GcmDirection,
  gcmKey,
  LINE_MAX,
  PACKET_MAX,
  PacketReader,
  sealPacket,
  TAG_BYTES,
} from '../../../src/core/ssh/packets';
import { SshError, uint32 } from '../../../src/core/ssh/wire';

const KEY = fromHex('00'.repeat(31) + '01');
const IV = fromHex('aabbccdd00000000000000ff');
const zeros = (length: number): Uint8Array => new Uint8Array(length);

async function directions(iv = IV, limit?: number): Promise<{ seal: GcmDirection; open: GcmDirection }> {
  return {
    seal: new GcmDirection(await gcmKey(KEY, 'encrypt'), iv, limit),
    open: new GcmDirection(await gcmKey(KEY, 'decrypt'), iv, limit),
  };
}

describe('packets in clear', () => {
  it('pads to a multiple of eight with at least four bytes', async () => {
    for (const size of [0, 1, 2, 3, 4, 7, 8, 100]) {
      const packet = await sealPacket(new Uint8Array(size).fill(9), null, zeros);
      expect(packet.length % 8).toBe(0);
      const padding = packet[4]!;
      expect(padding).toBeGreaterThanOrEqual(4);
      expect(padding).toBeLessThan(12);
      expect(packet.length).toBe(4 + 1 + size + padding);
      const reader = new PacketReader();
      reader.push(packet);
      expect(toHex((await reader.next(null))!)).toBe('09'.repeat(size));
      expect(await reader.next(null)).toBeNull();
    }
  });

  it('reads packets from any split of the bytes', async () => {
    const first = await sealPacket(utf8('first'), null, zeros);
    const second = await sealPacket(utf8('second'), null, zeros);
    const reader = new PacketReader();
    reader.push(first.subarray(0, 3));
    expect(await reader.next(null)).toBeNull();
    reader.push(first.subarray(3, 9));
    expect(await reader.next(null)).toBeNull();
    reader.push(concat(first.subarray(9), second));
    expect(toHex((await reader.next(null))!)).toBe(toHex(utf8('first')));
    expect(toHex((await reader.next(null))!)).toBe(toHex(utf8('second')));
    expect(await reader.next(null)).toBeNull();
  });

  it('refuses a packet of a wrong form', async () => {
    const refused = async (bytes: Uint8Array): Promise<void> => {
      const reader = new PacketReader();
      reader.push(bytes);
      await expect(reader.next(null)).rejects.toEqual(new SshError('protocol'));
    };
    await refused(uint32(PACKET_MAX + 4)); // too long
    await refused(uint32(4)); // too short
    await refused(uint32(13)); // not a multiple of the block
    await refused(concat(uint32(12), Uint8Array.of(3), zeros(11))); // too little padding
    await refused(concat(uint32(12), Uint8Array.of(12), zeros(11))); // more padding than packet
  });
});

describe('the version line', () => {
  it('is read without its line end, whatever the split', () => {
    const reader = new PacketReader();
    reader.push(utf8('SSH-2.0-serv'));
    expect(reader.line()).toBeNull();
    reader.push(utf8('er\r\nSSH-2.0-plain\n\nrest'));
    expect(toHex(reader.line()!)).toBe(toHex(utf8('SSH-2.0-server')));
    expect(toHex(reader.line()!)).toBe(toHex(utf8('SSH-2.0-plain')));
    expect(reader.line()).toHaveLength(0);
    expect(reader.line()).toBeNull();
  });

  it('is refused when it is too long', () => {
    const open = new PacketReader();
    open.push(new Uint8Array(LINE_MAX + 1).fill(0x41));
    expect(() => open.line()).toThrow(SshError);
    const closed = new PacketReader();
    closed.push(concat(new Uint8Array(LINE_MAX + 1).fill(0x41), utf8('\n')));
    expect(() => closed.line()).toThrow(SshError);
    const fits = new PacketReader();
    fits.push(concat(new Uint8Array(LINE_MAX).fill(0x41), utf8('\n')));
    expect(fits.line()).toHaveLength(LINE_MAX);
  });
});

describe('packets under aes256-gcm@openssh.com', () => {
  it('keeps the length in clear as additional data, pads to sixteen and counts the nonce with carry', async () => {
    const { seal } = await directions();
    const payload = utf8('payload');
    const first = await sealPacket(payload, seal, zeros);
    const second = await sealPacket(payload, seal, zeros);
    expect(first.length).toBe(4 + 16 + TAG_BYTES);
    expect(toHex(first.subarray(0, 4))).toBe('00000010');
    // opened by hand: the nonce is the IV, then the IV with its last eight bytes counted on (ff -> 0100)
    const key = await subtle.importKey('raw', KEY, { name: 'AES-GCM' }, false, ['decrypt']);
    const open = async (packet: Uint8Array, iv: string): Promise<string> => {
      const params = { name: 'AES-GCM', iv: fromHex(iv), additionalData: packet.slice(0, 4) };
      return toHex(new Uint8Array(await subtle.decrypt(params, key, packet.slice(4))));
    };
    const inner = `08${toHex(payload)}${'00'.repeat(8)}`;
    expect(await open(first, 'aabbccdd00000000000000ff')).toBe(inner);
    expect(await open(second, 'aabbccdd0000000000000100')).toBe(inner);
    await expect(open(second, 'aabbccdd00000000000000ff')).rejects.toThrow();
  });

  it('wraps the counter without touching the fixed part of the nonce', async () => {
    const { seal, open } = await directions(fromHex('aabbccddffffffffffffffff'));
    const reader = new PacketReader();
    for (const text of ['one', 'two']) reader.push(await sealPacket(utf8(text), seal, zeros));
    expect(toHex((await reader.next(open))!)).toBe(toHex(utf8('one')));
    expect(toHex((await reader.next(open))!)).toBe(toHex(utf8('two')));
    const key = await subtle.importKey('raw', KEY, { name: 'AES-GCM' }, false, ['encrypt']);
    const again = new GcmDirection(key, fromHex('aabbccddffffffffffffffff'));
    await again.seal(uint32(16), zeros(16));
    const wrapped = await again.seal(uint32(16), zeros(16));
    const params = { name: 'AES-GCM', iv: fromHex('aabbccdd0000000000000000'), additionalData: uint32(16) };
    expect(toHex(wrapped)).toBe(toHex(new Uint8Array(await subtle.encrypt(params, key, new Uint8Array(16)))));
  });

  it('opens packets in order only, from any split, and refuses a changed one', async () => {
    const { seal, open } = await directions();
    const first = await sealPacket(utf8('first'), seal, zeros);
    const second = await sealPacket(utf8('second'), seal, zeros);
    const reader = new PacketReader();
    reader.push(first.subarray(0, 20));
    expect(await reader.next(open)).toBeNull();
    reader.push(concat(first.subarray(20), second));
    expect(toHex((await reader.next(open))!)).toBe(toHex(utf8('first')));
    expect(toHex((await reader.next(open))!)).toBe(toHex(utf8('second')));

    const swapped = await directions();
    const one = await sealPacket(utf8('one'), swapped.seal, zeros);
    const two = await sealPacket(utf8('two'), swapped.seal, zeros);
    const disordered = new PacketReader();
    disordered.push(concat(two, one));
    await expect(disordered.next(swapped.open)).rejects.toEqual(new SshError('protocol'));

    const tampered = await directions();
    const packet = await sealPacket(utf8('data'), tampered.seal, zeros);
    packet[packet.length - 1] = packet[packet.length - 1]! ^ 1;
    const changed = new PacketReader();
    changed.push(packet);
    await expect(changed.next(tampered.open)).rejects.toEqual(new SshError('protocol'));
  });

  it('refuses a length that is no multiple of sixteen, an IV of another size and a direction at its limit', async () => {
    const { seal, open } = await directions(IV, 1);
    const reader = new PacketReader();
    reader.push(concat(uint32(24), zeros(40)));
    await expect(reader.next(open)).rejects.toEqual(new SshError('protocol'));
    expect(() => new GcmDirection(null as unknown as CryptoKey, zeros(11))).toThrow(SshError);
    await sealPacket(utf8('last'), seal, zeros);
    await expect(sealPacket(utf8('one more'), seal, zeros)).rejects.toEqual(new SshError('rekey'));
    const full = new PacketReader();
    full.push(concat(uint32(16), zeros(32), uint32(16), zeros(32)));
    await expect(full.next(open)).rejects.toEqual(new SshError('protocol')); // opened (and refused) with the last nonce
    await expect(full.next(open)).rejects.toEqual(new SshError('rekey'));
  });
});
