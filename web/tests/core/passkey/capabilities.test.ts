// `prfSupport` (06-web.md section 3.3): only an explicit `extension:prf: false` is "unsupported".
import { afterEach, describe, expect, it, vi } from 'vitest';
import { prfSupport } from '../../../src/core/passkey/capabilities';

afterEach(() => vi.unstubAllGlobals());

const answering = (value: unknown) => ({ getClientCapabilities: async () => value });

describe('prfSupport', () => {
  it('reads extension:prf of getClientCapabilities', async () => {
    expect(await prfSupport(answering({ 'extension:prf': false }))).toBe('unsupported');
    expect(await prfSupport(answering({ 'extension:prf': true, conditionalCreate: true }))).toBe('supported');
  });

  it('is unknown without the method, on a failure or an answer without a boolean', async () => {
    expect(await prfSupport(undefined)).toBe('unknown');
    expect(await prfSupport({})).toBe('unknown');
    expect(
      await prfSupport({
        getClientCapabilities: async () => {
          throw new Error('NotSupportedError');
        },
      }),
    ).toBe('unknown');
    expect(await prfSupport(answering(null))).toBe('unknown');
    expect(await prfSupport(answering('x'))).toBe('unknown');
    expect(await prfSupport(answering({}))).toBe('unknown');
    expect(await prfSupport(answering({ 'extension:prf': 'no' }))).toBe('unknown');
  });

  it('asks the page PublicKeyCredential by default, with it as this', async () => {
    expect(await prfSupport()).toBe('unknown');
    const credential = {
      flag: false,
      async getClientCapabilities(this: { flag: boolean }) {
        return { 'extension:prf': this.flag };
      },
    };
    vi.stubGlobal('PublicKeyCredential', credential);
    expect(await prfSupport()).toBe('unsupported');
  });
});
