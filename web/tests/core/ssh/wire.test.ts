// The SSH wire types (`core/ssh/wire.ts`, RFC 4251 section 5) with the examples of the RFC.
import { describe, expect, it } from 'vitest';
import { fromHex, toHex } from '../../../src/core/encoding/bytes';
import { byte, mpint, nameList, Reader, SshError, string, uint32 } from '../../../src/core/ssh/wire';

describe('writing', () => {
  it('writes bytes, numbers, strings and name lists', () => {
    expect(toHex(byte(7))).toBe('07');
    expect(toHex(uint32(0x29b7f4aa))).toBe('29b7f4aa');
    expect(toHex(string('testing'))).toBe('0000000774657374696e67');
    expect(toHex(string(fromHex('0102')))).toBe('000000020102');
    expect(toHex(nameList([]))).toBe('00000000');
    expect(toHex(nameList(['zlib', 'none']))).toBe('000000097a6c69622c6e6f6e65');
  });

  it('writes an mpint as the RFC does', () => {
    expect(toHex(mpint(fromHex('')))).toBe('00000000');
    expect(toHex(mpint(fromHex('0000')))).toBe('00000000');
    expect(toHex(mpint(fromHex('09a378f9b2e332a7')))).toBe('0000000809a378f9b2e332a7');
    expect(toHex(mpint(fromHex('80')))).toBe('000000020080');
    expect(toHex(mpint(fromHex('000080')))).toBe('000000020080');
    expect(toHex(mpint(fromHex('00007f')))).toBe('000000017f');
  });
});

describe('reading', () => {
  it('reads the fields in order and checks the end', () => {
    const reader = new Reader(fromHex('0701000000ff00000003616263000000036f6e650000000361626300'));
    expect(reader.byte()).toBe(7);
    expect(reader.bool()).toBe(true);
    expect(reader.uint32()).toBe(255);
    expect(toHex(reader.string())).toBe('616263');
    expect(reader.nameList()).toEqual(['one']);
    expect(reader.text()).toBe('abc');
    expect(() => reader.end()).toThrow(SshError);
    expect(reader.bool()).toBe(false);
    reader.end();
    expect(toHex(new Reader(fromHex('aabbcc')).bytes(2))).toBe('aabb');
  });

  it('refuses a field that runs past the end', () => {
    for (const read of [
      () => new Reader(fromHex('')).byte(),
      () => new Reader(fromHex('000000')).uint32(),
      () => new Reader(fromHex('0000000561')).string(),
      () => new Reader(fromHex('ffffffff61')).string(),
    ]) {
      expect(read).toThrow(SshError);
    }
    expect(new SshError('auth')).toMatchObject({ name: 'SshError', reason: 'auth', message: 'auth' });
  });
});
