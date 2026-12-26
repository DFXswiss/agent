# Pictures of the web client without a hub

These files mount the client's own screens in a browser on the in-memory world of the UI tests (`web/tests/core/tasks/world.ts`, `web/tests/ui/chat-world.tsx`).
They run no test and need no hub, database or sign-in.

1. In a work VM: `cd /workspace/repos/dfxswiss/agent/web && npm ci`.
2. Copy this directory to `/root/shots` and link the packages: `ln -s /workspace/repos/dfxswiss/agent/web/node_modules /root/shots/node_modules`.
3. In `entry.tsx` import the routes of your screens, answer their reads with `on('GET /v1/...', ...)` and name the path of each scene.
4. From `web/` (Tailwind reads its configuration there) start `npx vite --config /root/shots/vite.config.mjs`.
5. In `shots.mjs` name each scene with the test ID of its symbol, then run `node shots.mjs` in `/root/shots`; the pictures land in `out/`.
6. A read without an answer is a `404`; `window.calls` in the page lists every read.
