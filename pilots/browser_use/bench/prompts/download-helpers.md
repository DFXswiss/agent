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
   for `<table>` data, `pager` for the next page, `downloads` for file links, `links` for link lists, `text` for prose,
   `page_info` for size and scroll. To wait until content has rendered, use the tool `browser_wait` with a text that
   appears with it (for example `{"text": "Showing 1 to"}` for an Ajax table); there is no waiting helper.
4. **Read what is visible.** The helpers read rendered, visible content only. Do not write your own `fetch()`, XHR,
   navigation or reads of a page's in-memory data into `browser_evaluate`: a page you use must be opened with
   `browser_navigate`, and data you use should be on screen (filter, page or scroll with the tools), so that the record
   shows it.
5. **Downloads** go through `browser_download` (a `url` from `downloads`, or a `target`), then `Read` the file.
6. **Answers are bounded.** Every answer stays within 20000 characters of JSON (`browser_evaluate` returns at most
   24000); `truncated: true` says rows, items or text were left out: narrow `selector`, `match` or `limit`. A limit
   below 1 or not a number gives the default. Links whose URL does not parse are left out of `downloads` and
   `same_origin` lists and give `null` in `items`.
7. When a helper fails (`ok: false` with the page error, e.g. `no element matches`), take one `browser_snapshot` and
   choose a better selector.

Arguments (all optional unless stated) and answers:

| Helper | Arguments | Answer |
|---|---|---|
| `page_info` | – | `{url, title, ready, w, h, sx, sy, pw, ph}` |
| `text` | `selector`, `max_chars` (≤ 16000) | `{url, title, chars, truncated, text}` |
| `links` | `selector`, `match`, `same_origin`, `limit` (≤ 500) | `{links: [{text, href}], truncated}` |
| `tables` | `selector`, `index`, `max_rows` (≤ 1000) | `{tables: [{index, id, caption, headers, rows, total_rows}], truncated}` |
| `items` | `item` (required), `fields`, `selector`, `limit` (≤ 1000) | `{items: [{field: value}], truncated}` |
| `pager` | – | `{next, prev, next_control, prev_control}` |
| `downloads` | `selector`, `ext`, `match`, `limit` (≤ 500) | `{downloads: [{text, href, ext}], truncated}` |

`selector` scopes the search (default `main`/`article`/`body`); for `tables` it may also name the table itself
(`#example`). Field specs of `items`: `"css"` (text), `"css@attr"` (attribute; `href`/`src` as absolute URLs),
`"css*"` (texts of all matches), `""` (the item itself). `pager`: `next` is the URL of the next page; `next: null`
with `next_control: true` is a control without an http(s) URL of another page (a script button, a `#`,
`javascript:` or `mailto:` link, or a URL longer than 4000 characters: click it with `browser_click`);
`next_control: false` means no usable control (none, or disabled on itself or a parent, as on the last page).
</skill>

<helpers>
downloads: /*dfx-bu:downloads@83a5db39*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
const LIMIT = 20000;
const ROOM = 64;
const count = (v, dflt, max) => {
const n = typeof v === 'number' || typeof v === 'string' ? Math.trunc(Number(v)) : NaN;
return n >= 1 ? Math.min(n, max) : dflt;
};
const url = (href) => {
try {
return new URL(href, location.href);
} catch {
return null;
}
};
const fit = (list, room) => {
let used = 0;
let kept = 0;
for (const x of list) {
used += JSON.stringify(x).length + 1;
if (used > room) break;
kept += 1;
}
const cut = kept < list.length;
list.length = kept;
return cut;
};
return(async (a) => {
const ext = (a.ext || ['csv', 'tsv', 'json', 'xml', 'txt', 'pdf', 'zip', 'gz', 'xlsx', 'xls']).map((x) => String(x).toLowerCase());
const re = a.match ? new RegExp(a.match, 'i') : null;
const limit = count(a.limit, 100, 500);
const out = [];
let more = false;
for (const e of root(a.selector).querySelectorAll('a[href]:not(svg a)')) {
if (!shown(e)) continue;
const u = url(e.href);
if (!u) continue;
const x = (u.pathname.split('/').pop().split('.').slice(1).pop() || '').toLowerCase();
if (!ext.includes(x) && !e.hasAttribute('download')) continue;
const text = clip(e.innerText || e.title, 120);
if (re && !re.test(text) && !re.test(e.href)) continue;
if (out.length >= limit) {
more = true;
break;
}
out.push({ text, href: e.href, ext: x || null });
}
return { downloads: out, truncated: fit(out, LIMIT - ROOM) || more };
})(__ARGS__)})()
items: /*dfx-bu:items@6e116256*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
const LIMIT = 20000;
const ROOM = 64;
const count = (v, dflt, max) => {
const n = typeof v === 'number' || typeof v === 'string' ? Math.trunc(Number(v)) : NaN;
return n >= 1 ? Math.min(n, max) : dflt;
};
const url = (href) => {
try {
return new URL(href, location.href);
} catch {
return null;
}
};
const fit = (list, room) => {
let used = 0;
let kept = 0;
for (const x of list) {
used += JSON.stringify(x).length + 1;
if (used > room) break;
kept += 1;
}
const cut = kept < list.length;
list.length = kept;
return cut;
};
return(async (a) => {
const one = (el, spec) => {
const all = spec.endsWith('*');
if (all) spec = spec.slice(0, -1);
const [sel, attr] = spec.split('@');
const read = (n) => {
if (!attr) return clip(n.innerText, 500);
const v = n.getAttribute(attr);
return v !== null && (attr === 'href' || attr === 'src') ? url(v)?.href ?? null : v;
};
if (all) return [...(sel ? el.querySelectorAll(sel) : [el])].map(read);
const n = sel ? el.querySelector(sel) : el;
return n ? read(n) : null;
};
const limit = count(a.limit, 200, 1000);
const out = [];
let more = false;
for (const el of root(a.selector).querySelectorAll(a.item)) {
if (!shown(el)) continue;
if (out.length >= limit) {
more = true;
break;
}
const o = {};
for (const [k, spec] of Object.entries(a.fields || {})) o[k] = one(el, String(spec));
out.push(o);
}
return { items: out, truncated: fit(out, LIMIT - ROOM) || more };
})(__ARGS__)})()
links: /*dfx-bu:links@286664fb*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
const LIMIT = 20000;
const ROOM = 64;
const count = (v, dflt, max) => {
const n = typeof v === 'number' || typeof v === 'string' ? Math.trunc(Number(v)) : NaN;
return n >= 1 ? Math.min(n, max) : dflt;
};
const url = (href) => {
try {
return new URL(href, location.href);
} catch {
return null;
}
};
const fit = (list, room) => {
let used = 0;
let kept = 0;
for (const x of list) {
used += JSON.stringify(x).length + 1;
if (used > room) break;
kept += 1;
}
const cut = kept < list.length;
list.length = kept;
return cut;
};
return(async (a) => {
const re = a.match ? new RegExp(a.match, 'i') : null;
const limit = count(a.limit, 100, 500);
const seen = new Set();
const out = [];
let more = false;
for (const e of root(a.selector).querySelectorAll('a[href]:not(svg a)')) {
if (!shown(e)) continue;
const href = e.href;
const text = clip(e.innerText || e.getAttribute('aria-label') || e.title, 120);
if (re && !re.test(text) && !re.test(href)) continue;
if (a.same_origin && url(href)?.origin !== location.origin) continue;
if (seen.has(href + text)) continue;
if (out.length >= limit) {
more = true;
break;
}
seen.add(href + text);
out.push({ text, href });
}
return { links: out, truncated: fit(out, LIMIT - ROOM) || more };
})(__ARGS__)})()
page_info: /*dfx-bu:page_info@514cc745*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
return(async (a) => {
const d = document.documentElement;
return {
url: clip(location.href, 2000), title: clip(document.title, 500), ready: document.readyState,
w: innerWidth, h: innerHeight, sx: scrollX, sy: scrollY, pw: d.scrollWidth, ph: d.scrollHeight,
};
})(__ARGS__)})()
pager: /*dfx-bu:pager@354cba9e*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const shown = (e) => {
if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
return(async (a) => {
const cap = (u) => (u && u.length > 4000 ? null : u);
const off = (e) => !!e.closest('[disabled],[aria-disabled=true],.disabled');
const here = (u) => u.split('#')[0] === location.href.split('#')[0];
const target = (u) => (u && /^https?:/i.test(u) && !here(u) ? u : null);
const pick = (rel, words) => {
const r = document.querySelector(`a[rel~=${rel}][href],link[rel~=${rel}][href]`);
if (r && !off(r)) return [target(r.href), true];
const re = new RegExp('^(' + words + ')$', 'i');
for (const e of document.querySelectorAll('a[href]:not(svg a),button,[role=link],[role=button]')) {
const s = clip(e.innerText || e.getAttribute('aria-label') || e.title, 40).replace(/[→←]/g, '').trim();
if (!re.test(s) || !shown(e)) continue;
if (off(e)) break;
return [target(e.href), true];
}
return [null, false];
};
const [next, nextControl] = pick('next', 'next|next page|›|»|>|weiter|nächste|suivant');
const [prev, prevControl] = pick('prev', 'previous|prev|‹|«|<|zurück|vorherige|précédent');
return { next: cap(next), prev: cap(prev), next_control: nextControl, prev_control: prevControl };
})(__ARGS__)})()
tables: /*dfx-bu:tables@546e94a5*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
const LIMIT = 20000;
const ROOM = 64;
const count = (v, dflt, max) => {
const n = typeof v === 'number' || typeof v === 'string' ? Math.trunc(Number(v)) : NaN;
return n >= 1 ? Math.min(n, max) : dflt;
};
const fit = (list, room) => {
let used = 0;
let kept = 0;
for (const x of list) {
used += JSON.stringify(x).length + 1;
if (used > room) break;
kept += 1;
}
const cut = kept < list.length;
list.length = kept;
return cut;
};
return(async (a) => {
const max = count(a.max_rows, 200, 1000);
const r = root(a.selector);
const all = [...(r.matches('table') ? [r] : []), ...r.querySelectorAll('table')].filter(shown);
const picked = Number.isInteger(a.index) ? [all[a.index]].filter(Boolean) : all;
let truncated = false;
const tables = picked.map((t) => {
const cells = (r) => [...r.cells].map((c) => clip(c.innerText, 200));
const head = t.tHead && t.tHead.rows.length ? t.tHead.rows[t.tHead.rows.length - 1] : null;
let rows = [...t.rows].filter((r) => shown(r) && !(t.tHead && t.tHead.contains(r)) && !(t.tFoot && t.tFoot.contains(r)));
let headers = head ? cells(head) : [];
if (!head && rows.length && [...rows[0].cells].every((c) => c.tagName === 'TH')) {
headers = cells(rows[0]);
rows = rows.slice(1);
}
const body = rows.map(cells).filter((r) => r.some((c) => c));
if (body.length > max) truncated = true;
return {
index: all.indexOf(t), id: t.id || null, caption: t.caption ? clip(t.caption.innerText, 200) : null,
headers, rows: body.slice(0, max), total_rows: body.length,
};
});
let room = LIMIT - ROOM;
const kept = [];
for (const t of tables) {
const rows = t.rows;
t.rows = [];
const base = JSON.stringify(t).length + 1;
if (base > room) {
truncated = true;
break;
}
room -= base;
if (fit(rows, room)) truncated = true;
room -= JSON.stringify(rows).length - 2;
t.rows = rows;
kept.push(t);
}
return { tables: kept, truncated };
})(__ARGS__)})()
text: /*dfx-bu:text@9905255c*/(async()=>{
const clip = (s, n) => {
s = String(s).replace(/\s+/g, ' ').trim();
return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
const root = (sel) => {
const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
if (!r) throw new Error('no element matches ' + sel);
return r;
};
const shown = (e) => {
if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const s = getComputedStyle(e);
return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
const LIMIT = 20000;
const ROOM = 64;
const count = (v, dflt, max) => {
const n = typeof v === 'number' || typeof v === 'string' ? Math.trunc(Number(v)) : NaN;
return n >= 1 ? Math.min(n, max) : dflt;
};
return(async (a) => {
const max = count(a.max_chars, 6000, 16000);
const out = [];
const block = /^(P|DIV|SECTION|ARTICLE|LI|TR|H[1-6]|BLOCKQUOTE|PRE|DT|DD|FIGCAPTION|CAPTION|HEADER|FOOTER|NAV)$/;
const inner = 'p,div,section,article,li,tr,h1,h2,h3,h4,h5,h6,blockquote,pre,dt,dd,figcaption,caption,header,footer,nav,table,ul,ol';
const walk = (n) => {
if (/^(script|style|noscript|template|svg|math)$/i.test(n.tagName) || !shown(n)) return;
if (n.tagName === 'TR') {
out.push('| ' + [...n.cells].map((c) => clip(c.innerText, 80)).join(' | ') + ' |');
return;
}
if (n.querySelector(inner)) {
for (const c of n.childNodes) {
if (c.nodeType === 1) walk(c);
else if (c.nodeType === 3 && c.textContent.trim()) out.push(clip(c.textContent, 400));
}
return;
}
const s = clip(n.innerText, 400);
if (!s) return;
const head = /^H[1-6]$/.test(n.tagName) ? '#'.repeat(+n.tagName[1]) + ' ' : n.tagName === 'LI' ? '- ' : '';
out.push((block.test(n.tagName) ? head : '') + s);
};
walk(root(a.selector));
const url = clip(location.href, 2000);
const title = clip(document.title, 500);
let text = out.filter((s, i) => s !== out[i - 1] || /^(\| |- )/.test(s)).join('\n');
let truncated = text.length > max;
text = text.slice(0, max);
const size = () => JSON.stringify({ url, title, chars: text.length, truncated: false, text }).length;
while (size() > LIMIT) {
text = text.slice(0, Math.floor(text.length * 0.9));
truncated = true;
}
return { url, title, chars: text.length, truncated, text };
})(__ARGS__)})()
</helpers>

Finish with exactly one fenced json block and nothing after it:
```json
{"answer": {"font_count": <int>, "font_names": ["<name>", ...]},
 "ready_ms": <int, from browser.open>,
 "pages_used": ["<every URL whose content your answer depends on>"],
 "trace": [{"seq": <int>, "tool": "<browser tool>", "url": "<url after the call>", "helper": "<helper or null>"}]}
```
