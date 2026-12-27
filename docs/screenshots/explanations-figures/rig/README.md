# Pictures of the web client without a hub

These files mount the client's own screens in a browser on the in-memory data of the UI tests.
A scene names a UI test: its steps are replayed up to the symbol, and there the page stays.
Nothing is asserted, so this is no test run; it needs no hub, database or sign-in.

1. In a work VM: `cd /workspace/repos/dfxswiss/agent/web && npm ci`.
2. Copy this directory to `/root/shots`, make `/root/shots/out` and link the packages: `ln -s /workspace/repos/dfxswiss/agent/web/node_modules /root/shots/node_modules`.
   For another tree, link its packages instead and name its `web/` in the variable `WEB` of step 3.
3. From `web/` (Tailwind reads its configuration there) start `npx vite --config /root/shots/vite.config.mjs`.
4. In `/root/shots` run `node shots.mjs [scene ...]`; the pictures land in `out/` as `<scene>-<width>-<theme>-<closed|open>.png`.
5. `node heights.mjs` prints the height of the pages with a new visible line, with and without it (criterion C2).
6. `scenes.mjs` lists the scenes: the test file, the start of the test's name, the symbol and, where needed, another address.

The pictures `usage*` show commit c64454fc of `web/explanations-behind-info-figures`, all others 064e4d60.
`usage-empty`, `usage-failed` and `usage-people-unread` are opened by `?explain=1`: nobody used a subscription, the
read of the use failed, and the subscriptions could not be read.

The run also prints whether Escape closed the sheet and whether the page scrolls sideways.
