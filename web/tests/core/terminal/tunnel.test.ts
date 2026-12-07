// The records of a terminal tunnel (`core/terminal/tunnel.ts`) against the runner's own records
// (`tunnel-vector.json`, written and checked by `tests/platform/runner/vnc/test_tunnel_vector.py`).
import { describe, expect, it } from 'vitest';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { utf8 } from '../../../src/core/encoding/bytes';
import {
  CHUNK,
  ClientTunnel,
  directionKey,
  nonceOf,
  RECORD_MAX,
  TunnelBroken,
  uuidBytes,
} from '../../../src/core/terminal/tunnel';
import vector from './tunnel-vector.json';

const key = b64uDecode(vector.key);

describe('tunnel records', () => {
  it('seals what the device opens, byte for byte as the runner', async () => {
    const tunnel = await ClientTunnel.create(key, vector.request_id);
    const sealed = [];
    for (const chunk of vector.chunks.c2d) sealed.push(b64uEncode(await tunnel.seal(utf8(chunk))));
    expect(sealed).toEqual(vector.records.c2d);
  });

  it('opens what the device sealed, in order', async () => {
    const tunnel = await ClientTunnel.create(key, vector.request_id);
    const opened = [];
    for (const record of vector.records.d2c)
      opened.push(new TextDecoder().decode(await tunnel.open(b64uDecode(record))));
    expect(opened).toEqual(vector.chunks.d2c);
  });

  it('refuses a record out of order, changed, of the other direction or no record at all', async () => {
    const records = vector.records.d2c.map((record) => b64uDecode(record));
    const skipped = await ClientTunnel.create(key, vector.request_id);
    await expect(skipped.open(records[1])).rejects.toBeInstanceOf(TunnelBroken);
    const changed = await ClientTunnel.create(key, vector.request_id);
    const flipped = Uint8Array.from(records[0]!);
    flipped[0] = flipped[0]! ^ 1;
    await expect(changed.open(flipped)).rejects.toBeInstanceOf(TunnelBroken);
    const reflected = await ClientTunnel.create(key, vector.request_id);
    await expect(reflected.open(b64uDecode(vector.records.c2d[0]!))).rejects.toBeInstanceOf(TunnelBroken);
    const other = await ClientTunnel.create(key, vector.request_id);
    for (const message of ['text', new Uint8Array(15), new Uint8Array(RECORD_MAX + 1), null]) {
      await expect(other.open(message)).rejects.toBeInstanceOf(TunnelBroken);
    }
  });

  it('refuses a chunk above the limit, a key of the wrong length and a request ID that is no UUID', async () => {
    const tunnel = await ClientTunnel.create(key, vector.request_id);
    await expect(tunnel.seal(new Uint8Array(CHUNK + 1))).rejects.toThrow(RangeError);
    expect(() => directionKey(new Uint8Array(31), vector.request_id, 'c2d')).toThrow(TypeError);
    expect(() => uuidBytes('not-a-uuid')).toThrow(TypeError);
  });

  it('numbers the nonces big endian from zero', () => {
    expect([...nonceOf(0)]).toEqual(new Array(12).fill(0));
    expect([...nonceOf(258)].slice(-2)).toEqual([1, 2]);
    expect([...uuidBytes(vector.request_id)].slice(0, 2)).toEqual([0x01, 0xa2]);
  });
});
