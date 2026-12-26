export const readFileSync = (p) => { const r = new XMLHttpRequest(); r.open('GET', `/raw?f=${encodeURIComponent(p)}`, false); r.send(); return r.responseText; };
export const join = (...a) => a.join('/');
export const resolve = join;
export const dirname = (p) => p.replace(/\/[^/]*$/, '');
export const fileURLToPath = (u) => new URL(u).pathname.replace(/^\/@fs/, '');
export default { readFileSync, join, resolve, dirname };
