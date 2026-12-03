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
