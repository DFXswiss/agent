// Page helpers of the Browser Use pilot (pilots/browser_use/README.md).
//
// Each helper runs inside the page through the controlled tool browser_evaluate of the platform browser (ADR-085):
// no own CDP connection, no network of its own, no state between calls. build.py cuts this file at the markers
// below and turns one helper (plus the shared functions it names) into one expression that starts with
// /*dfx-bu:<name>@<sha8>*/, so the browser.action record (expression cut at 1024 characters) names the helper and the
// exact version that ran.
//
// page_info and the visibility test of shown are adapted from browser-use/browser-harness
// (src/browser_harness/helpers.py: _PAGE_INFO_JS and page_info, lines 207-231; the visibility test of
// wait_for_element, lines 603-631; commit 83bd7548823fd9fee65463014a79c35ff338ec3d), Copyright (c) 2026 Browser Use,
// MIT License (pilots/browser_use/THIRD_PARTY.md). Everything else is new.
//
// There is no waiting helper: waiting for a page state is the job of the existing tool browser_wait (a text, a URL or
// a time), e.g. browser_wait {text: "Showing 1 to"} for the rows of an Ajax table.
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

// @shared count
// count(v, dflt, max): a whole number of at least 1 and at most max, given as a number or a numeric string; anything
// else (missing, a boolean, not a number, 0 or negative) gives the default, so a wrong limit never cuts rows from the
// end or empties a list.
const count = (v, dflt, max) => {
  const n = typeof v === 'number' || typeof v === 'string' ? Math.trunc(Number(v)) : NaN;
  return n >= 1 ? Math.min(n, max) : dflt;
};
// @end

// @shared url
// url(href): the absolute URL of href against the page, or null when it does not parse (e.g. http://[::1/a.csv), so
// one broken link never fails a whole helper.
const url = (href) => {
  try {
    return new URL(href, location.href);
  } catch {
    return null;
  }
};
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

// @helper text uses=clip,root,shown,limit,count
// {url, title, chars, truncated, text}: the visible text of `selector` (default main/article/body) as compact markdown
// lines: headings with #, list items with -, table rows with |; at most max_chars (default 6000, at most 16000).
// script, style, noscript, template, svg and math are skipped (svg and math elements have no innerText). A prose line
// that repeats the line before it is given once; table rows and list items are always kept, also when they repeat.
async (a) => {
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
}
// @end

// @helper links uses=clip,root,shown,limit,count,url,fit
// {links: [{text, href}], truncated}: visible links under `selector`; `match` filters text or href (case-insensitive
// regular expression), same_origin:true keeps this site only (a link whose URL does not parse is not of this site);
// at most limit (default 100, at most 500).
async (a) => {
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
}
// @end

// @helper tables uses=clip,root,shown,limit,count,fit
// {tables: [{index, id, caption, headers, rows, total_rows}], truncated}: the visible tables at or under `selector`
// (a selector that names a table, e.g. #example, reads that table; or table number `index`) with their visible rows,
// header cells from thead or the first row of th, at most max_rows rows each (default 200, at most 1000); total_rows
// counts the visible body rows that have text (rows whose cells are all empty are left out). Within LIMIT, tables are
// kept in page order while their own fields fit and rows are cut where the room ends; truncated says rows or tables
// were left out.
async (a) => {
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
}
// @end

// @helper items uses=clip,root,shown,limit,count,url,fit
// {items: [{field: value}], truncated}: one object per visible element of `item` (CSS) under `selector`; `fields` maps a name
// to a CSS selector inside the item, "sel@attr" for an attribute (href and src as absolute URLs, null when they do
// not parse), "sel*" for the texts of all matches, "" for the item itself; at most limit (default 200, at most 1000).
async (a) => {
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
}
// @end

// @helper pager uses=clip,shown
// {next, prev, next_control, prev_control}: the URL of the next and previous page (rel=next/prev, then a visible link
// or button whose text, aria-label or title is Next, ›, », Weiter ...), and whether a usable control exists. A usable
// button without a URL (a script pager) gives next null with next_control true: click it with browser_click. A
// disabled control or none gives null and false. A control counts as disabled when it or a parent element is
// disabled, aria-disabled="true" or of class disabled (the Bootstrap pattern <li class="disabled"><a href="#">Next</a>).
// A link that only points back to this page (href "#" or the same URL with another #fragment) or that is not an http
// or https URL (javascript:, mailto:, which browser_navigate cannot open) gives next null with next_control true. A
// URL longer than 4000 characters is given as null with the control true (click the control instead), so the answer
// stays within LIMIT.
async (a) => {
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
}
// @end

// @helper downloads uses=clip,root,shown,limit,count,url,fit
// {downloads: [{text, href, ext}], truncated}: visible links to files (extensions in `ext`, default csv, tsv, json, xml, txt,
// pdf, zip, gz, xlsx, xls, or a download attribute) under `selector`; `match` filters text or href; at most limit
// (default 100, at most 500). A link whose URL does not parse cannot be downloaded and is left out.
async (a) => {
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
}
// @end
