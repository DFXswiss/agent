// `node:fs` and `node:path` of the test worlds in the browser: the dev server answers the file
export const readFileSync = (path) => { const x = new XMLHttpRequest(); x.open('GET', `/@fs${path}`, false); x.send(); if (x.status !== 200) throw new Error(`${x.status} ${path}`); return x.responseText; };
export const join = (...parts) => { const out = []; for (const p of parts.join('/').split('/')) { if (p === '..') out.pop(); else if (p !== '' && p !== '.') out.push(p); } return `/${out.join('/')}`; };
