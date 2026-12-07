# ADR-647: "Im Browser öffnen" - the web page is the SSH client of a session's terminal, end to end encrypted

Status: Proposed (2026-12-07); the choice of the SSH implementation (decision 2) waits for the owner's confirmation

- [KONZEPT](../KONZEPT.md): [E-56](../KONZEPT.md#e-56), [E-46](../KONZEPT.md#e-46), [E-49](../KONZEPT.md#e-49), [E-50](../KONZEPT.md#e-50), [E-52](../KONZEPT.md#e-52), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: next to the local window of ADR-544, a session page offers "Im Browser öffnen": a terminal in the web page (xterm.js) that is the session's Claude Code. The page takes the place of the agent tool and of the person's `ssh`: it makes the Ed25519 key of the connection as a non-extractable WebCrypto key, sends the same device request `terminal.attach`, joins the same tunnel of the hub with a WebSocket whose upgrade its session key signs, and speaks SSH to the VM's `sshd` itself, accepting only the host key of the sealed device response. The hub and the runner relay ciphertext and store nothing. Nothing changes on the device, in the guest or in the hub's rights.

Decision for the change of [E-56](../KONZEPT.md#e-56) of 2026-12-04. (Numbered after its pull request, `adr/README.md`.)

## Context
- The owner asked for the tmux sessions in the browser; of the two ways - an SSH client in the browser that keeps the
  end-to-end encryption, or the hub speaking SSH and seeing the screen - only the first is allowed: "never a variant
  where the hub terminates SSH".
- What exists (ADR-544): the device request `terminal.attach {session, window, public_key}`; the device's sealed answer
  `{step: "terminal", key, host_key}`; the hub's relay of numbered AES-GCM records between the person's end
  `GET /v1/sessions/{session}/terminal/{request}` and the device's end, with the person's right checked at the pairing
  and again every minute, failing closed; in the VM one `sshd -i` per connection whose forced command is `tmux attach`
  (read-only for a reader) to the session's pane.
- The web client's rules: crypto is WebCrypto only, no JS crypto dependency
  ([04-crypto.md](../spec/04-crypto.md) section 1, [06-web.md](../spec/06-web.md) section 2.1); the content security
  policy of ADR-019 (`script-src 'self'`, `connect-src 'self'`, no runtime `<style>`); text only, nothing of a terminal
  is recorded or stored ([E-46](../KONZEPT.md#e-46)).
- A browser cannot set headers on a WebSocket upgrade, and the hub authenticates every upgrade by the four signature
  headers of `agent-request-v1`.

## Decision
1. **Same request, same tunnel, same server.** The page sends `terminal.attach` exactly as the agent tool does (sealed
   to the device, signed by the user; slot = the view's own UUID, so a reconnect of the view replaces its former
   connection) and joins the client end of the existing tunnel. The runner (`agent_runner.terminal`), the guest
   (`agent_guest.attach`), the relay and the hub's access decision (`agent_hub.terminal.routes`: the request's own
   user, the main session, `task:read`; `write` only with `task:write`; the recheck every minute) are unchanged. The
   browser's `validRequestBody`/`checkResponseBody` now take the kind (`web/src/core/requests/bodies.ts`).
2. **The SSH client is the web client's own code on WebCrypto** (`web/src/core/ssh/`, about 500 lines): the smallest
   client that speaks to that one server, offering exactly one algorithm of each kind - `curve25519-sha256` with
   OpenSSH's strict key exchange required (`kex-strict-*-v00@openssh.com`), host key `ssh-ed25519`,
   `aes256-gcm@openssh.com` in both directions, no compression, `publickey` authentication, one `session` channel with
   a pty, `window-change` and flow control. Every primitive is the browser's (X25519, Ed25519, SHA-256, AES-GCM); the
   code only frames packets and runs the state machine. Everything unexpected ends the connection: another algorithm,
   any message but the three of the exchange before the keys are in use, an all-zero shared secret, a server request,
   a second key exchange (`rekey`: the view connects anew).
3. **The key of a connection never leaves the page.** `connectionKey` (`core/ssh/key.ts`) generates an Ed25519 key
   pair with `extractable: false`: the page can sign with the private key, nothing can export it; it is kept in no
   storage and goes with the view. Only the public line leaves the page, inside the sealed request.
4. **The host key is pinned.** The client compares the key the server presents, byte for byte, with `host_key` of the
   device's sealed, signed answer and verifies the server's Ed25519 signature over the exchange hash; any other key or
   signature is `host_key` and nothing is sent. There is no "trust on first use".
5. **A browser signs its WebSocket upgrade in the subprotocol offer** (`agent_hub.http.subprotocol`): it offers
   `agent-tunnel-v1` and `agent-auth.<b64u of the four signature values>`; the hub turns the offer into the four
   headers before its unchanged signature gate (the same text over `GET` and the target, the time window, the nonce
   taken once) and answers with `agent-tunnel-v1`. An upgrade with headers is unchanged; headers and an offer together,
   or a malformed offer, are refused. The signature is bound to the target and valid once for 120 s, as in a header.
6. **The view** (`web/src/ui/terminal/`): "Im Browser öffnen" / "Open in browser" in the header of a session page, for
   a main session with a device that has not ended. It opens the terminal over the whole page, loaded lazily:
   `@xterm/xterm` with `@xterm/addon-webgl` (fallback `@xterm/addon-canvas`) and `@xterm/addon-fit`, the packages
   [06-web.md](../spec/06-web.md) section 2.1 names. The size of the screen is the size of the pty and follows the page.
   Keys, paste and mouse reports go to the pty only for a person the hub granted `write`; a reader's screen takes no
   input (and tmux's read-only client would take none). A line says what is going on and why a connection ended;
   "Connect again" starts a new one. A person the hub refuses at the start is refused before the upgrade is accepted,
   which a browser cannot tell from a hub it does not reach: the view says both in one text (`not_joined`); `refused`
   is the hub closing an open tunnel at its recheck. A failure of the device request is said in the texts every device
   request flow uses (`useReason`). Once the tunnel is paired the page reads the device request no more. The view is
   a modal dialog with the focus handling of every other (`web/src/ui/a11y/focus.ts`): focus in on opening and back
   on closing, Tab kept inside, Escape on its controls closes it. Inside the screen every key is the program's;
   Shift+Escape is the one key the program does not get: the keyboard way from the screen to the view's controls.
   It is not the sheet of the other dialogs (`responsive/Sheet.tsx`), whose Escape would take the key from the
   terminal. Scrolling, selecting and copying are tmux's and xterm's own, as in a local
   terminal.
7. **Nothing is stored.** The stream exists in the records of the tunnel and in xterm's buffer in the page's memory;
   neither the page, the hub, the runner nor the guest writes it anywhere ([E-46](../KONZEPT.md#e-46) as clarified
   2026-12-04). The hub's audit rows stay `terminal.connect {session_id, access}` and `terminal.close`.

## Content security policy
No change. The SSH client and xterm.js are scripts of the build (`script-src 'self'`); there is no WebAssembly, so no
`wasm-unsafe-eval`; the WebSocket goes to the hub the page came from, which `connect-src 'self'` covers (`wss:` of the
same host and port); the renderer addon is loaded before `open()`, so xterm.js injects no `<style>`. The end-to-end
test loads the page from the real hub and asserts the unchanged policy header, no console message and no `<style>`.

## Security reasoning
- **Who can connect** is unchanged from ADR-544: the request must be the user's own, stored by the hub for a device
  that serves the user, and the tunnel is joined with the user's session key and a right on the task. The subprotocol
  carries the same signature a header would carry; it is not a bearer token (bound to the target, one nonce, 120 s).
  Browsers do not log subprotocol offers in URLs or history; a reverse proxy sees them as it sees headers.
- **What the hub and the runner see:** SSH's ciphertext inside the tunnel's AES-GCM records. A hub that drops, repeats,
  reorders or changes a record breaks the tunnel; a hub that swaps the VM's host key in the device's answer cannot,
  because the answer is sealed to the user and signed by the device key of the verified membership log.
- **A compromised web server** could deliver changed JavaScript - the limit of every browser client, named in the
  security page (`security.javascript.body`). The non-extractable key bounds what such code gets: it can use the
  connection while the page is open, it cannot take the key away. The local window (ADR-544) does not have this limit
  and stays.
- **An SSH implementation of our own** is the risk this ADR takes. It is kept small on purpose: no algorithm
  negotiation beyond "exactly these", no primitives of its own, no rekeying, no channels but one, fail-closed
  everywhere. The peer it must be safe against is a server that is not the VM (a hub or network in the middle):
  that peer has neither the host key nor the tunnel key, so it fails at the pinned host key before any channel
  exists. The VM's own `sshd` is already trusted with the pane. The Terrapin prefix-truncation attack does not apply
  to AES-GCM, and strict key exchange is required anyway.
- **Not audited by a third party.** No audited JS/WASM SSH library fits the WebCrypto-only rule: the candidates bring
  their own crypto (and a WASM build needs `wasm-unsafe-eval` and holds the key in readable memory) or lack Ed25519.
  The owner decides whether this client may ship as it is, after an external audit, or not at all (pull request #647).

## Acceptance
| Point | How | Test |
|---|---|---|
| browser terminal over the real path: screen, keys, size, resize, detach, reattach, reader, refusal; the key cannot be exported; the hub sees no plaintext; the policy header unchanged, no `<style>` | Chromium (Playwright), the web client's SSH client, tunnel and xterm.js, the hub on uvicorn, the runner's device end, `sshd -i`, tmux, a curses program | `tests/platform/hub/stream/test_browser_terminal_e2e.py` (root, Linux, `web/node_modules`) |
| the SSH client against OpenSSH | `sshd -i` with the guest's settings | `web/tests/core/ssh/sshd.test.ts` (root, Linux) |
| every line and branch of the SSH client, its packets, wire types and key | the double of the server, each deviation | `web/tests/core/ssh/*.test.ts` |
| one connection: request, answers, tunnel, pairing, ends | sealed requests and answers, the device's side of the records | `web/tests/core/terminal/attach.test.ts`, `tunnel.test.ts` (records byte-identical with the runner's: `tests/platform/runner/vnc/test_tunnel_vector.py`) |
| the view and the button | jsdom, xterm.js replaced by a recording double | `web/tests/ui/browser-terminal.test.tsx` |
| the signed subprotocol | the hub on uvicorn, a browser-style upgrade | `tests/platform/hub/core/test_subprotocol.py`, `tests/platform/hub/stream/test_terminal_tunnel.py` |

The two tests that need root and `sshd` are skipped in the ordinary CI run, like the end-to-end test of ADR-544.

## What this changes in earlier decisions
- **ADR-544**: the client end of a terminal tunnel may also be a browser; its request, tunnel, records, rights and
  server are unchanged. Files dragged into the window (its section "Files into the window") stay the agent tool's.
- **[03-api.md](../spec/03-api.md) section 1**: a browser's WebSocket upgrade carries its signature in the
  subprotocol offer.
- **[06-web.md](../spec/06-web.md) sections 2.1, 5.5 and 10.2**: the terminal packages are in use again; the session
  page has "Open in browser" and the browser sends `terminal.attach`; the policy needs no change.
- **ADR-019**: unchanged.
- **The E-46 guards** (for the owner to confirm): `tests/platform/test_text_only.py` and
  `web/tests/core/no-recording.test.ts` treated any xterm.js dependency as a marker of the recorded terminal. Its
  `ALLOWED` list is untouched (REVIEW.md: only paths that delete old recordings). Instead the two xterm markers moved
  into a check of their own: xterm.js may be named only in `web/package.json` and `web/src/ui/terminal/xterm.ts`, and
  the web test holds that the parts of the live terminal touch no store, no storage and no recording format. Every
  other recording marker is checked as before.

## Alternatives considered
- **The hub terminates SSH and streams the screen**: the hub would see screen and keys; excluded by the owner.
- **OpenSSH compiled to WebAssembly**: audited code, but its own crypto against the WebCrypto-only rule, the key in
  readable WASM memory, `wasm-unsafe-eval` in the policy, several MiB, and a POSIX layer to maintain.
- **A third-party JS SSH library**: none found that is audited, speaks Ed25519 and uses WebCrypto only.
- **A token in the WebSocket URL instead of the subprotocol**: URLs reach logs and history; a second kind of
  credential beside the signature gate.
- **No SSH, only the tunnel's records to a pty helper in the VM**: the runner would hold the tunnel key and see the
  stream in clear - what ADR-544 rejected.

## Deviation from DESIGN.md
None.
