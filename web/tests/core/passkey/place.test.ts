// `attestedAaguid` and `passkeyPlace` (06-web.md section 3.3): the AAGUID of the attested credential data names the
// place the message shows; anything unusual is "not known".
import { describe, expect, it } from 'vitest';
import { attestedAaguid } from '../../../src/core/passkey/aaguid';
import { passkeyPlace } from '../../../src/core/passkey/place';
import { attestedAuthenticatorData } from '../account/authenticator';

const GOOGLE = 'ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4';
const ZERO = '00000000-0000-0000-0000-000000000000';
const of = (data: ArrayBuffer | ArrayBufferView) => ({ response: { getAuthenticatorData: () => data } });

describe('attestedAaguid', () => {
  it('reads the AAGUID behind flag AT, from an ArrayBuffer or a view', () => {
    expect(attestedAaguid(of(attestedAuthenticatorData(GOOGLE).buffer))).toBe(GOOGLE);
    const shifted = new Uint8Array(60);
    shifted.set(attestedAuthenticatorData(GOOGLE), 3);
    expect(attestedAaguid(of(shifted.subarray(3)))).toBe(GOOGLE);
  });

  it('is null without the method, on a failure, without flag AT, when too short or all zeros', () => {
    expect(attestedAaguid({ response: {} })).toBeNull();
    expect(
      attestedAaguid({
        response: {
          getAuthenticatorData: () => {
            throw new Error('InvalidStateError');
          },
        },
      }),
    ).toBeNull();
    expect(attestedAaguid(of(attestedAuthenticatorData(GOOGLE, 0x05)))).toBeNull();
    expect(attestedAaguid(of(attestedAuthenticatorData(GOOGLE).subarray(0, 52)))).toBeNull();
    expect(attestedAaguid(of(attestedAuthenticatorData(ZERO)))).toBeNull();
  });
});

describe('passkeyPlace', () => {
  it.each([
    [GOOGLE, 'google-password-manager'],
    ['fbfc3007-154e-4ecc-8c0b-6e020557d7bd', 'icloud-keychain'],
    ['dd4ec289-e01d-41c9-bb89-70fa845d4bf2', 'icloud-keychain'],
    ['adce0002-35bc-c60a-648b-0b25f1f05503', 'chrome-profile'],
    ['08987058-cadc-4b81-b6e1-30de50dcbe96', 'windows-hello'],
    ['9ddd1817-af5a-4672-a2b9-3e3dd95000a9', 'windows-hello'],
    ['6028b017-b1d4-4c02-b4b3-afcdafc96bb2', 'windows-hello'],
    ['bada5566-a7aa-401f-bd96-45619a55120d', '1password'],
    ['d548826e-79b4-db40-a3d8-11116f7e8349', 'bitwarden'],
    ['531126d6-e717-415c-9320-3d9aa6981239', 'dashlane'],
  ])('names %s as %s', (aaguid, place) => {
    expect(passkeyPlace(aaguid)).toBe(place);
  });

  it('is null for another AAGUID and for none', () => {
    expect(passkeyPlace('12345678-1234-1234-1234-123456789abc')).toBeNull();
    expect(passkeyPlace(null)).toBeNull();
  });
});
