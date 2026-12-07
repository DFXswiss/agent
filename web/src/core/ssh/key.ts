// The keys of an SSH connection of the browser terminal (KONZEPT E-56 change of 2026-12-04, ADR-647, E-50).
//
// `connectionKey` makes the Ed25519 key of one connection in the page. Its private part is a non-extractable
// `CryptoKey`: the page can sign with it and nothing can read it out - not this code, not a script injected into the
// page, not the hub; it exists only in this page for this one connection and is never stored. Only its public line
// (`ssh-ed25519 <base64>`, as `agent_guest.attach` takes it) leaves the page, inside the sealed device request.
//
// `publicBlob` reads such a line - the VM's host key of the sealed device response - into the wire form the SSH
// client compares with what the server presents (`client.ts`).
import { concat } from '../encoding/bytes';
import { subtle } from '../crypto/subtle';
import { Reader, SshError, string } from './wire';

export const KEY_TYPE = 'ssh-ed25519';
export const PUBLIC_BYTES = 32;
const LINE_RE = /^ssh-ed25519 ([A-Za-z0-9+/]{68})$/;

export interface ConnectionKey {
  /** Non-extractable; signs the user authentication of this connection. */
  readonly privateKey: CryptoKey;
  /** The public key in SSH's wire form (`string "ssh-ed25519", string key`). */
  readonly blob: Uint8Array;
  /** The public line `ssh-ed25519 <base64>` without a comment. */
  readonly line: string;
}

/** A fresh key for one connection (module comment). */
export async function connectionKey(): Promise<ConnectionKey> {
  const pair = (await subtle.generateKey({ name: 'Ed25519' }, false, ['sign', 'verify'])) as CryptoKeyPair;
  const blob = concat(string(KEY_TYPE), string(new Uint8Array(await subtle.exportKey('raw', pair.publicKey))));
  return { privateKey: pair.privateKey, blob, line: `${KEY_TYPE} ${btoa(String.fromCharCode(...blob))}` };
}

/** The wire form of a public line `ssh-ed25519 <base64>`; `host_key` for anything else. */
export function publicBlob(line: string): Uint8Array<ArrayBuffer> {
  const found = LINE_RE.exec(line);
  if (found === null) throw new SshError('host_key');
  const blob = Uint8Array.from(atob(found[1]!), (char) => char.charCodeAt(0));
  try {
    const fields = new Reader(blob);
    const named = fields.text() === KEY_TYPE;
    const sized = fields.string().length === PUBLIC_BYTES;
    fields.end();
    if (named && sized) return blob;
  } catch {
    // not the form: refused below
  }
  throw new SshError('host_key');
}
