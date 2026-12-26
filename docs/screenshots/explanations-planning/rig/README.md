# Pictures of the area "planning" without a hub

These files mount the client's own screens in a browser on the in-memory worlds of the UI tests (`web/tests/ui`, `web/tests/core`).
They run no test and need no hub, database or sign-in; every name and figure in a picture is test data.
The shell of the app (header, sidebar) is not mounted, and the parts of a task's page stand alone, each on the world of its own test.

1. In a work VM: `cd /workspace/repos/dfxswiss/agent/web && npm ci`.
2. Copy this directory to `/root/shots`, create `/root/shots/out` and link the packages: `ln -s /workspace/repos/dfxswiss/agent/web/node_modules /root/shots/node_modules`.
3. From `web/` (Tailwind reads its configuration there) start `npx vite --config /root/shots/vite.config.mjs`.
   It does not watch files: start it again after a change of `entry.tsx`.
4. In `/root/shots` run `node shots.mjs`, or `node shots.mjs <picture> ...` for some; the pictures land in `out/`.

`vite.config.mjs` lets this page read the fixtures inside the test files (each exports its top-level names as `fx` here) and lets their mounts take German.
`vitest-stub.js` stands in for `vitest`, so nothing of a test file runs but its fixtures.
`entry.tsx` holds one scene per page, `shots.mjs` one line per picture with the steps that open its place.

`shots.mjs` also checks each picture: Escape closes the sheet and gives the focus back to the symbol, a dialog below it stays open, and the page does not scroll sideways.
A picture is named `<picture>-<width>-<light|dark>-<closed|open>.png`; one without a symbol has no `open`.
