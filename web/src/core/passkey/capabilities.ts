// Whether this browser can pass the PRF extension to a passkey at all, asked before a passkey is created
// (06-web.md section 3.3, "warning before the passkey"): WebAuthn Level 3 `PublicKeyCredential.getClientCapabilities()`
// names extensions as `extension:<id>`. Only an explicit `false` is a "no"; `true` says the browser forwards PRF, not that
// the place where the passkey ends up (a password manager, an older device) delivers it, so gesture 2 still decides
// (KOR-22). A browser without the method, or one that fails or answers something else, is "unknown" and gets no warning.

export type PrfSupport = 'supported' | 'unsupported' | 'unknown';

/** `PublicKeyCredential` as far as this check reads it (structural, so test doubles fit). */
export interface CapabilitySource {
  readonly getClientCapabilities?: () => Promise<unknown>;
}

/** What the browser says about the PRF extension; `source` defaults to the page's `PublicKeyCredential`. */
export async function prfSupport(
  source: CapabilitySource | undefined = (globalThis as { PublicKeyCredential?: CapabilitySource }).PublicKeyCredential,
): Promise<PrfSupport> {
  if (typeof source?.getClientCapabilities !== 'function') return 'unknown';
  let capabilities: unknown;
  try {
    capabilities = await source.getClientCapabilities();
  } catch {
    return 'unknown';
  }
  if (typeof capabilities !== 'object' || capabilities === null) return 'unknown';
  const prf = (capabilities as Record<string, unknown>)['extension:prf'];
  if (prf === false) return 'unsupported';
  return prf === true ? 'supported' : 'unknown';
}
