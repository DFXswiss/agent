// The pairing link of an AI agent (11-agent-access.md section 5.1): `<origin>/connect#p=<pairing id>&f=<fingerprint>&
// c=<loopback port>&a=<agent name>&h=<computer name>`. The fragment never reaches the hub; it is parsed strictly:
// exactly these five parameters, each once (form encoding: `%XX`, `+` is a space), `p` a UUIDv7, `f` the 22-character
// key fingerprint (16 bytes b64u), `c` a decimal port 1024–65535 without leading zeros, `a` and `h` texts of the label
// rules (`crypto/agent.ts`). Anything else is no link (null): the page says it is not valid.
//
// A pairing from another computer (ADR-067, section 5.4) has `m=remote` instead of `c`: exactly `p`, `f`, `m`, `a`,
// `h`. The mode of the link must agree with the hub's `remote` (`pairing.ts`), so neither a changed link nor a hub
// that flips the flag turns one mode into the other.
//
// Either mode may carry one optional `t`: the agent's personal message to the user (rule E-28, KOR-64), 1–500
// characters under the label rules (`isMessageText`). Like the name it only travels in the fragment, proves nothing
// and is shown as plain text; a link without `t` is exactly as before.
//
// Either mode may carry one optional `v` (ADR-5003): the newest form of the agent's certificate the agent tool reads,
// one digit from 3. A tool before it sends none and gets the form it knows (`pairing.ts`). It decides no right: the kind
// of access is what the page signs, whatever the link says.
import { displayName } from '../account/genesis';
import { isLabelText, isMessageText, FINGERPRINT_BYTES } from '../crypto/agent';
import { isB64u } from '../encoding/b64u';
import { isUuid7 } from '../encoding/ids';

export const PORT_MIN = 1024;
export const PORT_MAX = 65535;
export const LINK_KEYS = ['p', 'f', 'c', 'a', 'h'] as const;
export const REMOTE_LINK_KEYS = ['p', 'f', 'm', 'a', 'h'] as const;
export const MODE_REMOTE = 'remote';
/** The optional parameter of the agent's personal message (E-28). */
export const MESSAGE_KEY = 't';
/** The optional parameter of the newest certificate form the agent tool reads (ADR-5003). */
export const FORM_KEY = 'v';
const FORM_RE = /^[3-9]$/;

/** `loopback`: the agent listens on this computer; `remote`: it runs on another computer (ADR-067). */
export type PairingMode = 'loopback' | 'remote';
const FINGERPRINT_LENGTH = Math.ceil((FINGERPRINT_BYTES * 4) / 3);
const PORT_RE = /^[1-9][0-9]{3,4}$/;

export interface PairingLink {
  readonly mode: PairingMode;
  readonly pairingId: string;
  readonly fingerprint: string;
  /** The loopback port (`c`); null for a remote pairing. */
  readonly port: number | null;
  /** The agent's name and computer as the link states them (they prove nothing). */
  readonly name: string;
  readonly host: string;
  /** The agent's personal message as the link states it (`t`), or null. */
  readonly message: string | null;
  /** The newest certificate form the agent tool reads (`v`); absent for a tool that names none. */
  readonly form?: number;
}

/** The port of `c`, or null outside 1024–65535 or not in canonical decimal form. */
export function parsePort(text: string): number | null {
  if (!PORT_RE.test(text)) return null;
  const port = Number(text);
  return port >= PORT_MIN && port <= PORT_MAX ? port : null;
}

/** The pairing of a fragment (without `#`), or null if it is not exactly a valid pairing link. */
export function parsePairingLink(fragment: string): PairingLink | null {
  const params = new URLSearchParams(fragment);
  const messages = params.getAll(MESSAGE_KEY);
  if (messages.length > 1 || (messages.length === 1 && !isMessageText(messages[0]))) return null;
  params.delete(MESSAGE_KEY);
  const forms = params.getAll(FORM_KEY);
  if (forms.length > 1 || (forms.length === 1 && !FORM_RE.test(forms[0]!))) return null;
  params.delete(FORM_KEY);
  const entries = [...params];
  const values = new Map(entries);
  const mode: PairingMode = values.has('m') ? 'remote' : 'loopback';
  const keys = mode === 'remote' ? REMOTE_LINK_KEYS : LINK_KEYS;
  if (entries.length !== keys.length || values.size !== keys.length) return null;
  if (!keys.every((key) => values.has(key))) return null;
  const [p, f, c, a, h] = keys.map((key) => values.get(key)!);
  // `c` of a loopback link is the port; `m` of a remote link must be exactly `remote`
  const port = mode === 'remote' ? null : parsePort(c!);
  const modeValid = mode === 'remote' ? c === MODE_REMOTE : port !== null;
  if (!modeValid || !isUuid7(p) || f!.length !== FINGERPRINT_LENGTH || !isB64u(f)) return null;
  if (!isLabelText(a) || !isLabelText(h)) return null;
  const form = forms.length === 0 ? {} : { form: Number(forms[0]) };
  return { mode, pairingId: p, fingerprint: f, port, name: a, host: h, message: messages[0] ?? null, ...form };
}

/** The fragment of a pairing link (the inverse of `parsePairingLink`). */
export function pairingFragment(link: PairingLink): string {
  const mode: [string, string] = link.mode === 'remote' ? ['m', MODE_REMOTE] : ['c', String(link.port)];
  return new URLSearchParams([
    ['p', link.pairingId],
    ['f', link.fingerprint],
    mode,
    ['a', link.name],
    ['h', link.host],
    ...(link.message === null ? [] : [[MESSAGE_KEY, link.message] as [string, string]]),
    ...(link.form === undefined ? [] : [[FORM_KEY, String(link.form)] as [string, string]]),
  ]).toString();
}

/** The invitation of an AI agent (11-agent-access.md section 5.2): the invitation code, then the pairing. */
export interface InviteFragment {
  /** The invitation code text (the part before the first `&`). */
  readonly code: string;
  /** The pairing that follows the code; null for a plain invitation. */
  readonly pairing: PairingLink | null;
  /** The display name the agent proposes (`u`), or null (the name field is shown). */
  readonly displayName: string | null;
  /** False when parameters follow the code but are not exactly a valid pairing (with an optional `u`). */
  readonly valid: boolean;
}

const DISPLAY_NAME_KEY = 'u';

/**
 * `/invite#<code>[&p=…&f=…&c=…&a=…&h=…[&t=<message>][&v=<form>][&u=<display name>]]` (11-agent-access.md section 5.2): the code stays the
 * first part; parameters after it must be exactly a pairing link and at most one display name. A name that is not
 * 1–80 characters after trimming makes the fragment invalid like a broken pairing.
 */
export function parseInviteFragment(fragment: string): InviteFragment {
  const split = fragment.indexOf('&');
  if (split < 0) return { code: fragment, pairing: null, displayName: null, valid: true };
  const code = fragment.slice(0, split);
  const invalid = { code, pairing: null, displayName: null, valid: false } as const;
  const params = new URLSearchParams(fragment.slice(split + 1));
  const names = params.getAll(DISPLAY_NAME_KEY);
  if (names.length > 1) return invalid;
  params.delete(DISPLAY_NAME_KEY);
  const pairing = parsePairingLink(params.toString());
  if (pairing === null) return invalid;
  if (names.length === 0) return { code, pairing, displayName: null, valid: true };
  const name = displayName(names[0]!);
  return name === null ? invalid : { code, pairing, displayName: name, valid: true };
}
