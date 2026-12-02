You take part in a measured comparison of browser work. Work alone and efficiently.

Task (public download): open https://www.iana.org/assignments/media-types/media-types.xhtml in the platform browser and answer this question:
Find the CSV file of the 'font' media types registry on this page, download it with the browser (browser_download), read the downloaded file and answer: how many font media types does it list, and what are their names (column Name)?

Start: request_operation type browser.open with params {"url": "https://www.iana.org/assignments/media-types/media-types.xhtml", "idle_seconds": 900}. While its status is
pending, wait with get_operation (wait_seconds 30) until it succeeds (up to 25 minutes; the platform may queue the
browser VM). Note its ready_ms. Then work on the open browser.

Rules:
- Use only the platform browser tools (mcp__platform__browser_*) for the web. Do not use WebSearch, the work VM
  (workvm_*), curl, subagents or any other way to reach a website, and do not guess.
- Read only: no sign-in, no form that changes anything. Open every page you use with browser_navigate (or by a
  click/select in the browser), so that it is part of the browser's action record.
- Note the seq of every browser tool answer for your trace.
- When you are done, close the browser with request_operation type browser.close.
- Use the page helpers below for reading (follow the skill). Copy a helper's expression unchanged, replace only
  __ARGS__ with your JSON arguments, and write its name into "helper" of the trace entry.

<skill>
# Page helpers for the platform browser (pilot)

Use these when a task reads structured content from public pages with the platform browser. They do not replace the
`browser_*` tools; they make reading cheaper.

1. **Act with the browser tools, read with the helpers.** Open every page with `browser_navigate` (one call per page,
   so the record keeps its URL and picture), click, select and type with the tools as usual. Pass `snapshot: false`
   when you will read the page with a helper instead of the snapshot.
2. **Read with `browser_evaluate`.** Take the helper's expression (the list you were given, `dist/HELPERS.md` or
   `dist/helpers.json`), replace `__ARGS__` with one JSON object (`{}` for none) and pass it as `expression` with
   `snapshot: false`. Do not edit the code and do not remove the leading `/*dfx-bu:<name>@<sha8>*/`: it names the
   helper in the action record.
3. **Pick the smallest helper:** `items` for repeated cards (quotes, products, results) with field selectors, `tables`
   for `<table>` data, `pager` for the next page's URL, `downloads` for file links, `links` for link lists, `text` for
   prose, `wait_for` after an action that renders late, `page_info` for size and scroll.
4. **No hidden fetches.** The helpers never fetch, click or navigate. Do not write your own `fetch()`, XHR or
   navigation into `browser_evaluate`: a page you use must be opened with `browser_navigate` so it is in the record.
5. **Downloads** go through `browser_download` (a `url` from `downloads`, or a `target`), then `Read` the file.
6. When a helper fails (`ok: false` with the page error, e.g. `no element matches`), take one `browser_snapshot` and
   choose a better selector.

Arguments (all optional unless stated): `selector` (scope; default `main`/`article`/`body`), `text {max_chars}`,
`links {match, same_origin, limit}`, `tables {index, max_rows}`, `items {item (required), fields, limit}` with field
specs `"css"`, `"css@attr"`, `"css*"` (all matches), `""` (the item), `pager {}`, `downloads {ext, match, limit}`,
`wait_for {selector (required), visible, timeout_ms}`, `page_info {}`.
</skill>

<helpers>
downloads: /*dfx-bu:downloads@ab4782ae*/(async()=>{
const clip = (s, n) => {
s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
return(async (a) => {
const ext = (a.ext || ['csv', 'tsv', 'json', 'xml', 'txt', 'pdf', 'zip', 'gz', 'xlsx', 'xls']).map((x) => String(x).toLowerCase());
const re = a.match ? new RegExp(a.match, 'i') : null;
const out = [];
for (const e of root(a.selector).querySelectorAll('a[href]')) {
const u = new URL(e.href);
const x = (u.pathname.split('/').pop().split('.').slice(1).pop() || '').toLowerCase();
if (!ext.includes(x) && !e.hasAttribute('download')) continue;
const text = clip(e.innerText || e.title, 120);
if (re && !re.test(text) && !re.test(e.href)) continue;
out.push({ text, href: e.href, ext: x || null });
if (out.length >= Math.min(Number(a.limit) || 100, 500)) break;
}
return out;
})(__ARGS__)})()
items: /*dfx-bu:items@4c829c3b*/(async()=>{
const clip = (s, n) => {
s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
return(async (a) => {
const one = (el, spec) => {
const all = spec.endsWith('*');
if (all) spec = spec.slice(0, -1);
const [sel, attr] = spec.split('@');
const read = (n) => (attr ? (attr === 'href' || attr === 'src' ? n[attr] || n.getAttribute(attr) : n.getAttribute(attr)) : clip(n.innerText, 500));
if (all) return [...(sel ? el.querySelectorAll(sel) : [el])].map(read);
const n = sel ? el.querySelector(sel) : el;
return n ? read(n) : null;
};
const out = [];
for (const el of root(a.selector).querySelectorAll(a.item)) {
const o = {};
for (const [k, spec] of Object.entries(a.fields || {})) o[k] = one(el, String(spec));
out.push(o);
if (out.length >= Math.min(Number(a.limit) || 200, 1000)) break;
}
return out;
})(__ARGS__)})()
links: /*dfx-bu:links@04483a10*/(async()=>{
const clip = (s, n) => {
s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (!e || !e.isConnected) return false;
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
return(async (a) => {
const re = a.match ? new RegExp(a.match, 'i') : null;
const seen = new Set();
const out = [];
for (const e of root(a.selector).querySelectorAll('a[href]')) {
if (!shown(e)) continue;
const href = e.href;
const text = clip(e.innerText || e.getAttribute('aria-label') || e.title, 120);
if (re && !re.test(text) && !re.test(href)) continue;
if (a.same_origin && new URL(href).origin !== location.origin) continue;
if (seen.has(href + text)) continue;
seen.add(href + text);
out.push({ text, href });
if (out.length >= Math.min(Number(a.limit) || 100, 500)) break;
}
return out;
})(__ARGS__)})()
page_info: /*dfx-bu:page_info@02d761c2*/(async()=>{
return(async (a) => {
const d = document.documentElement;
return {
url: location.href, title: document.title, ready: document.readyState,
w: innerWidth, h: innerHeight, sx: scrollX, sy: scrollY, pw: d.scrollWidth, ph: d.scrollHeight,
};
})(__ARGS__)})()
pager: /*dfx-bu:pager@6b85e22f*/(async()=>{
const clip = (s, n) => {
s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const shown = (e) => {
if (!e || !e.isConnected) return false;
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
return(async (a) => {
const pick = (rel, words) => {
const r = document.querySelector(`a[rel~=${rel}][href],link[rel~=${rel}][href]`);
if (r) return r.href;
const re = new RegExp('^(' + words + ')$', 'i');
for (const e of document.querySelectorAll('a[href],button,[role=link],[role=button]')) {
const s = clip(e.innerText || e.getAttribute('aria-label') || e.title, 40).replace(/[\s→←]+/g, ' ').trim();
if (!re.test(s) || !shown(e)) continue;
if (e.disabled || e.getAttribute('aria-disabled') === 'true' || /disabled/.test(e.className)) return null;
return e.href || null;
}
return null;
};
return { next: pick('next', 'next|next page|›|»|>|weiter|nächste|suivant'), prev: pick('prev', 'previous|prev|‹|«|<|zurück|vorherige|précédent') };
})(__ARGS__)})()
tables: /*dfx-bu:tables@64957ffd*/(async()=>{
const clip = (s, n) => {
s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (!e || !e.isConnected) return false;
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
return(async (a) => {
const max = Math.min(Number(a.max_rows) || 200, 1000);
const all = [...root(a.selector).querySelectorAll('table')].filter(shown);
const picked = Number.isInteger(a.index) ? [all[a.index]].filter(Boolean) : all;
return picked.map((t) => {
const cells = (r) => [...r.cells].map((c) => clip(c.innerText, 200));
let rows = [...t.rows].filter(shown);
let headers = [];
const head = t.tHead && t.tHead.rows.length ? t.tHead.rows[t.tHead.rows.length - 1] : null;
if (head) headers = cells(head);
else if (rows.length && [...rows[0].cells].every((c) => c.tagName === 'TH')) headers = cells(rows[0]);
rows = rows.filter((r) => r !== head && !(t.tHead && t.tHead.contains(r)) && !(t.tFoot && t.tFoot.contains(r)));
if (!head && headers.length) rows = rows.slice(1);
const body = rows.map(cells).filter((r) => r.some((c) => c));
return {
index: all.indexOf(t), id: t.id || null, caption: t.caption ? clip(t.caption.innerText, 200) : null,
headers, rows: body.slice(0, max), total_rows: body.length,
};
});
})(__ARGS__)})()
text: /*dfx-bu:text@49b5d644*/(async()=>{
const clip = (s, n) => {
s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (!e || !e.isConnected) return false;
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
return(async (a) => {
const max = Math.min(Number(a.max_chars) || 6000, 20000);
const out = [];
const block = /^(P|DIV|SECTION|ARTICLE|LI|TR|H[1-6]|BLOCKQUOTE|PRE|DT|DD|FIGCAPTION|CAPTION|HEADER|FOOTER|NAV)$/;
const inner = 'p,div,section,article,li,tr,h1,h2,h3,h4,h5,h6,blockquote,pre,dt,dd,figcaption,caption,header,footer,nav,table,ul,ol';
const walk = (n) => {
if (n.nodeType !== 1 || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|SVG)$/.test(n.tagName) || !shown(n)) return;
if (n.tagName === 'TR') {
out.push('| ' + [...n.cells].map((c) => clip(c.innerText, 80)).join(' | ') + ' |');
return;
}
const leaf = !n.querySelector(inner);
if (leaf && block.test(n.tagName)) {
const s = clip(n.innerText, 400);
if (s) out.push((/^H[1-6]$/.test(n.tagName) ? '#'.repeat(+n.tagName[1]) + ' ' : n.tagName === 'LI' ? '- ' : '') + s);
return;
}
if (leaf) {
const s = clip(n.innerText, 400);
if (s) out.push(s);
return;
}
for (const c of n.children) walk(c);
};
walk(root(a.selector));
const lines = out.filter((s, i) => s !== out[i - 1]);
let text = lines.join('\n');
if (text.length > max) text = text.slice(0, max - 13) + '\n[…truncated]';
return { url: location.href, title: document.title, chars: text.length, text };
})(__ARGS__)})()
wait_for: /*dfx-bu:wait_for@644a645f*/(async()=>{
const shown = (e) => {
if (!e || !e.isConnected) return false;
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
return(async (a) => {
const t0 = Date.now();
const limit = Math.min(Math.max(a.timeout_ms == null ? 10000 : Number(a.timeout_ms) || 0, 0), 15000);
for (;;) {
const e = document.querySelector(a.selector);
if (e && (!a.visible || shown(e))) return { found: true, ms: Date.now() - t0 };
if (Date.now() - t0 >= limit) return { found: false, ms: Date.now() - t0 };
await new Promise((r) => setTimeout(r, 200));
}
})(__ARGS__)})()
</helpers>

Finish with exactly one fenced json block and nothing after it:
```json
{"answer": {"font_count": <int>, "font_names": ["<name>", ...]},
 "ready_ms": <int, from browser.open>,
 "pages_used": ["<every URL whose content your answer depends on>"],
 "trace": [{"seq": <int>, "tool": "<browser tool>", "url": "<url after the call>", "helper": "<helper or null>"}]}
```
