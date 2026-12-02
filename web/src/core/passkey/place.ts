// Where a new passkey was saved (06-web.md section 3.3), so that the message after a passkey without PRF output names
// the place and not only the browser. The table maps the AAGUID (`passkey/aaguid.ts`) of the places the message
// distinguishes, as listed by the community list passkeydeveloper/passkey-authenticator-aaguids; any other AAGUID or
// none is null ("not known"). Only the screens that show the message import this module.

export type PasskeyPlace =
  | 'google-password-manager'
  | 'icloud-keychain'
  | 'chrome-profile'
  | 'windows-hello'
  | '1password'
  | 'bitwarden'
  | 'dashlane';

const PLACES: Readonly<Record<string, PasskeyPlace>> = {
  'ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4': 'google-password-manager',
  'fbfc3007-154e-4ecc-8c0b-6e020557d7bd': 'icloud-keychain',
  'dd4ec289-e01d-41c9-bb89-70fa845d4bf2': 'icloud-keychain',
  'adce0002-35bc-c60a-648b-0b25f1f05503': 'chrome-profile',
  '08987058-cadc-4b81-b6e1-30de50dcbe96': 'windows-hello',
  '9ddd1817-af5a-4672-a2b9-3e3dd95000a9': 'windows-hello',
  '6028b017-b1d4-4c02-b4b3-afcdafc96bb2': 'windows-hello',
  'bada5566-a7aa-401f-bd96-45619a55120d': '1password',
  'd548826e-79b4-db40-a3d8-11116f7e8349': 'bitwarden',
  '531126d6-e717-415c-9320-3d9aa6981239': 'dashlane',
};

/** The place the message names for `aaguid`, or null when it is not one of the table. */
export function passkeyPlace(aaguid: string | null): PasskeyPlace | null {
  return aaguid === null ? null : (PLACES[aaguid] ?? null);
}
