// The worlds read fixtures of `contracts/` with `node:fs`: here the dev server gives them.
export const join = (...parts) => new URL(parts.join('/'), 'http://x').pathname;
export const readFileSync = (path) => {
  const r = new XMLHttpRequest();
  r.open('GET', `/@fs${path}?raw=1`.replace('?raw=1', ''), false);
  r.send();
  if (r.status !== 200) throw new Error(`${path}: ${r.status}`);
  return r.responseText;
};
export const readdirSync = () => [];
export const existsSync = () => false;
// `node:crypto` is imported by the push world only, which no scene uses.
export const webcrypto = globalThis.crypto;
export const createHash = () => ({ update() { return this; }, digest: () => '0'.repeat(64) });
export const randomBytes = (n) => globalThis.crypto.getRandomValues(new Uint8Array(n));
export default { join, readFileSync, readdirSync, existsSync, webcrypto, createHash, randomBytes };
