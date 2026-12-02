// Page helpers of the Browser Use pilot (pilots/browser_use/README.md).
//
// Each helper runs inside the page through the controlled tool browser_evaluate of the platform browser (ADR-085):
// no own CDP connection, no network of its own, no state between calls. build.py cuts this file at the markers
// below and turns one helper (plus the shared functions it names) into one expression that starts with
// /*dfx-bu:<name>@<sha8>*/, so the browser.action record (expression cut at 1024 characters) names the helper and the
// exact version that ran.
//
// page_info and the visibility test and polling of wait_for are adapted from browser-use/browser-harness
// (src/browser_harness/helpers.py: _PAGE_INFO_JS and page_info, lines 207-231; wait_for_element, lines 603-631;
// commit 83bd7548823fd9fee65463014a79c35ff338ec3d), Copyright (c) 2026 Browser Use, MIT License
// (pilots/browser_use/THIRD_PARTY.md). Everything else is new.
//
// Rules for every helper: one argument object `a` (JSON, built by build.py), a JSON-serialisable result whose JSON
// stays within LIMIT (fit), read-only (no click, no navigation, no fetch): actions stay visible browser_* tools.

// @shared clip
const clip = (s, n) => {
  s = String(s).replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
// @end

// @shared shown
// An element with display:contents has no box (checkVisibility says false) but its children are shown: it is as
// visible as its parent.
const shown = (e) => {
  if (getComputedStyle(e).display === 'contents') return shown(e.parentElement);
  if (typeof e.checkVisibility === 'function') return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  const s = getComputedStyle(e);
  return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
};
// @end

// @shared root
const root = (sel) => {
  const r = sel ? document.querySelector(sel) : document.querySelector('main,[role=main],article') || document.body;
  if (!r) throw new Error('no element matches ' + sel);
  return r;
};
// @end

// @shared limit
// browser_evaluate returns at most 24000 characters of JSON (RESULT_LIMIT of workvm-browser) and cuts the rest, which
// breaks the JSON; a helper keeps the JSON of its whole answer within LIMIT. A list helper gives fit the room of LIMIT
// less ROOM characters for the object around its list ({"links":[],"truncated":false} and the like).
const LIMIT = 20000;
const ROOM = 64;
// @end

// @shared fit
// fit(list, room) keeps the leading elements of list whose JSON fits into room characters (in place) and says whether
// it dropped any.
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
// @end

// @helper page_info uses=clip
// {url, title, ready, w, h, sx, sy, pw, ph}: viewport, scroll and page size (browser-harness page_info); url and
// title are cut at 2000 and 500 characters.
async (a) => {
  const d = document.documentElement;
  return {
    url: clip(location.href, 2000), title: clip(document.title, 500), ready: document.readyState,
    w: innerWidth, h: innerHeight, sx: scrollX, sy: scrollY, pw: d.scrollWidth, ph: d.scrollHeight,
  };
}
// @end

// @helper wait_for uses=shown
// {found, ms}: waits until the CSS `selector` matches (and is visible with visible:true), at most timeout_ms
// (default 10000, at most 15000). browser_wait waits for a text, a URL or a time; this waits for an element, e.g. the
// rows of a table that an Ajax call renders.
async (a) => {
  const t0 = Date.now();
  const limit = Math.min(Math.max(a.timeout_ms == null ? 10000 : Number(a.timeout_ms) || 0, 0), 15000);
  for (;;) {
    const e = document.querySelector(a.selector);
    if (e && (!a.visible || shown(e))) return { found: true, ms: Date.now() - t0 };
    if (Date.now() - t0 >= limit) return { found: false, ms: Date.now() - t0 };
    await new Promise((r) => setTimeout(r, 200));
  }
}
// @end

// @helper text uses=clip,root,shown,limit
// {url, title, chars, truncated, text}: the visible text of `selector` (default main/article/body) as compact markdown
// lines: headings with #, list items with -, table rows with |; at most max_chars (default 6000, at most 16000).
// script, style, noscript, template, svg and math are skipped (svg and math elements have no innerText).
async (a) => {
  const max = Math.min(Number(a.max_chars) || 6000, 16000);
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
  let text = out.filter((s, i) => s !== out[i - 1]).join('\n');
  let truncated = text.length > max;
  text = text.slice(0, max);
  const size = () => JSON.stringify({ url, title, chars: text.length, truncated: false, text }).length;
  while (size() > LIMIT) {
    text = text.slice(0, Math.floor(text.length * 0.9));
    truncated = true;
  }
  return { url, title, chars: text.length, truncated, text };
}
// @end

// @helper links uses=clip,root,shown,limit,fit
// {links: [{text, href}], truncated}: visible links under `selector`; `match` filters text or href (case-insensitive
// regular expression), same_origin:true keeps this site only; at most limit (default 100, at most 500).
async (a) => {
  const re = a.match ? new RegExp(a.match, 'i') : null;
  const limit = Math.min(Number(a.limit) || 100, 500);
  const seen = new Set();
  const out = [];
  let more = false;
  for (const e of root(a.selector).querySelectorAll('a[href]:not(svg a)')) {
    if (!shown(e)) continue;
    const href = e.href;
    const text = clip(e.innerText || e.getAttribute('aria-label') || e.title, 120);
    if (re && !re.test(text) && !re.test(href)) continue;
    if (a.same_origin && new URL(href).origin !== location.origin) continue;
    if (seen.has(href + text)) continue;
    if (out.length >= limit) {
      more = true;
      break;
    }
    seen.add(href + text);
    out.push({ text, href });
  }
  return { links: out, truncated: fit(out, LIMIT - ROOM) || more };
}
// @end

// @helper tables uses=clip,root,shown,limit,fit
// {tables: [{index, id, caption, headers, rows, total_rows}], truncated}: the visible tables under `selector` (or
// table number `index`) with their visible rows, header cells from thead or the first row of th, at most max_rows rows
// each (default 200, at most 1000); total_rows counts all visible body rows. Within LIMIT, tables are kept in page
// order while their own fields fit and rows are cut where the room ends; truncated says rows or tables were left out.
async (a) => {
  const max = Math.min(Number(a.max_rows) || 200, 1000);
  const all = [...root(a.selector).querySelectorAll('table')].filter(shown);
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
}
// @end

// @helper items uses=clip,root,shown,limit,fit
// {items: [{field: value}], truncated}: one object per visible element of `item` (CSS) under `selector`; `fields` maps a name
// to a CSS selector inside the item, "sel@attr" for an attribute (href and src as absolute URLs), "sel*" for the texts
// of all matches, "" for the item itself; at most limit (default 200, at most 1000).
async (a) => {
  const one = (el, spec) => {
    const all = spec.endsWith('*');
    if (all) spec = spec.slice(0, -1);
    const [sel, attr] = spec.split('@');
    const read = (n) => {
      if (!attr) return clip(n.innerText, 500);
      const v = n.getAttribute(attr);
      return v !== null && (attr === 'href' || attr === 'src') ? new URL(v, location.href).href : v;
    };
    if (all) return [...(sel ? el.querySelectorAll(sel) : [el])].map(read);
    const n = sel ? el.querySelector(sel) : el;
    return n ? read(n) : null;
  };
  const limit = Math.min(Number(a.limit) || 200, 1000);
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
}
// @end

// @helper pager uses=clip,shown
// {next, prev, next_control, prev_control}: the URL of the next and previous page (rel=next/prev, then a visible link
// or button whose text, aria-label or title is Next, ›, », Weiter ...), and whether a usable control exists. A usable
// button without a URL (a script pager) gives next null with next_control true: click it with browser_click. A
// disabled control or none gives null and false. A URL longer than 4000 characters is given as null with the control
// true (click the control instead), so the answer stays within LIMIT.
async (a) => {
  const cap = (u) => (u && u.length > 4000 ? null : u);
  const pick = (rel, words) => {
    const r = document.querySelector(`a[rel~=${rel}][href],link[rel~=${rel}][href]`);
    if (r) return [r.href, true];
    const re = new RegExp('^(' + words + ')$', 'i');
    for (const e of document.querySelectorAll('a[href]:not(svg a),button,[role=link],[role=button]')) {
      const s = clip(e.innerText || e.getAttribute('aria-label') || e.title, 40).replace(/[→←]/g, '').trim();
      if (!re.test(s) || !shown(e)) continue;
      if (e.disabled || e.getAttribute('aria-disabled') === 'true' || /\bdisabled\b/.test(e.className)) break;
      return [e.href || null, true];
    }
    return [null, false];
  };
  const [next, nextControl] = pick('next', 'next|next page|›|»|>|weiter|nächste|suivant');
  const [prev, prevControl] = pick('prev', 'previous|prev|‹|«|<|zurück|vorherige|précédent');
  return { next: cap(next), prev: cap(prev), next_control: nextControl, prev_control: prevControl };
}
// @end

// @helper downloads uses=clip,root,shown,limit,fit
// {downloads: [{text, href, ext}], truncated}: visible links to files (extensions in `ext`, default csv, tsv, json, xml, txt,
// pdf, zip, gz, xlsx, xls, or a download attribute) under `selector`; `match` filters text or href; at most limit
// (default 100, at most 500).
async (a) => {
  const ext = (a.ext || ['csv', 'tsv', 'json', 'xml', 'txt', 'pdf', 'zip', 'gz', 'xlsx', 'xls']).map((x) => String(x).toLowerCase());
  const re = a.match ? new RegExp(a.match, 'i') : null;
  const limit = Math.min(Number(a.limit) || 100, 500);
  const out = [];
  let more = false;
  for (const e of root(a.selector).querySelectorAll('a[href]:not(svg a)')) {
    if (!shown(e)) continue;
    const x = (new URL(e.href).pathname.split('/').pop().split('.').slice(1).pop() || '').toLowerCase();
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
}
// @end
