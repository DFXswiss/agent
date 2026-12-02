// Page helpers of the Browser Use pilot (pilots/browser_use/README.md).
//
// Each helper runs inside the page through the controlled tool browser_evaluate of the platform browser (ADR-085):
// no own CDP connection, no network of its own, no state between calls. build.py cuts this file at the markers
// below and turns one helper (plus the shared functions it names) into one expression that starts with
// /*dfx-bu:<name>@<sha8>*/, so the browser.action record (expression cut at 1024 characters) names the helper and the
// exact version that ran.
//
// page_info and the visibility test of wait_for are adapted from browser-use/browser-harness
// (src/browser_harness/helpers.py: _PAGE_INFO_JS, wait_for_element; commit 83bd7548823fd9fee65463014a79c35ff338ec3d),
// Copyright (c) 2026 Browser Use, MIT License (pilots/browser_use/THIRD_PARTY.md). Everything else is new.
//
// Rules for every helper: one argument object `a` (JSON, built by build.py), a JSON-serialisable result, bounded
// output (limits below), read-only (no click, no navigation, no fetch): actions stay visible browser_* tools.

// @shared clip
const clip = (s, n) => {
  s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
};
// @end

// @shared shown
const shown = (e) => {
  if (!e || !e.isConnected) return false;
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

// @helper page_info
// {url, title, ready, w, h, sx, sy, pw, ph}: viewport, scroll and page size (browser-harness page_info).
async (a) => {
  const d = document.documentElement;
  return {
    url: location.href, title: document.title, ready: document.readyState,
    w: innerWidth, h: innerHeight, sx: scrollX, sy: scrollY, pw: d.scrollWidth, ph: d.scrollHeight,
  };
}
// @end

// @helper wait_for uses=shown
// {found, ms}: waits until `selector` exists (and is visible with visible:true), at most timeout_ms (<= 15000).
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

// @helper text uses=clip,root,shown
// {url, title, chars, text}: the visible text of `selector` (default main/article/body) as compact markdown lines:
// headings with #, list items with -, table rows with |; at most max_chars (<= 20000, default 6000).
async (a) => {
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
}
// @end

// @helper links uses=clip,root,shown
// [{text, href}]: visible links under `selector`; `match` filters text or href (case-insensitive regular expression),
// same_origin:true keeps this site only; at most limit (<= 500, default 100).
async (a) => {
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
}
// @end

// @helper tables uses=clip,root,shown
// [{index, id, caption, headers, rows, total_rows}]: the visible tables under `selector` (or table number `index`),
// header cells from thead or the first row of th, at most max_rows rows each (<= 1000, default 200).
async (a) => {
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
}
// @end

// @helper items uses=clip,root
// [{field: value}]: one object per element of `item` (CSS) under `selector`; `fields` maps a name to a CSS selector
// inside the item, "sel@attr" for an attribute, "sel*" for the texts of all matches, "" for the item itself;
// at most limit (<= 1000, default 200).
async (a) => {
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
}
// @end

// @helper pager uses=clip,shown
// {next, prev}: the URL of the next and previous page (rel=next/prev, then a visible link or button text such as
// Next, ›, », Weiter); a disabled control gives null.
async (a) => {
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
}
// @end

// @helper downloads uses=clip,root
// [{text, href, ext}]: links to files (extensions in `ext`, default csv, tsv, json, xml, txt, pdf, zip, gz, xlsx, xls)
// under `selector`; `match` filters text or href; at most limit (<= 500, default 100).
async (a) => {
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
}
// @end
