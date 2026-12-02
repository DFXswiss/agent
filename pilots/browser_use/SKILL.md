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
