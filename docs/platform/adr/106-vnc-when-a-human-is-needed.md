# ADR-106: Remote control by VNC when a process needs a human – a real RFB connection to the sandbox's screen, only for the owner and the owner's paired agent, tunnelled end to end through the hub, opened by the agent tool without a link

Status: Accepted (2026-11-26)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the login VM runs on the central executor's host instead of a runner device (one VM per login, isolated from the executor's keys, its `xvfb` and `x11vnc` as described here), and `vnc.open {kind: "login"}` is routed to the central executor;
the tunnel through the hub, the owner-only rule and the end-to-end encryption stay (§2, §4, P2).
Browser VMs of sessions keep their screen on the runner device; with the last steps of P7 the tunnel key of `vnc.open {kind: "session"}` is sealed to the browser VM guest's boot key and the runner splices ciphertext, and the screen of kind `mac` stays readable by the runner as part of the residual of the dedicated Macs (ADR-538 §4a).
Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (2026-12-27, section "Amendment of 2026-12-27: one login for both programs"): the screen of a login is the same for `program.login`.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): sections 3a and 3b are superseded where they keep the pass to a screen, joining a screen or opening one for the person against their own agent with full access, the hosted orchestrator included.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, D1 to D3).
Amended on 2027-01-02 by [ADR-538](538-a-runner-is-only-hardware.md) section 2a (owner decision, rule [E-110](../KONZEPT.md#e-110), pull request #5756): the screen of a login is that of its ordinary work VM on a runner device, served by `workvm-vnc` like the screen of a session's browser, and `vnc.open {kind: "login"}` goes to that device.
This goes before the note above on ADR-538; the sentences below on the container of a login describe parts no login reaches any more, which a following pull request removes.

- [KONZEPT](../KONZEPT.md): [E-39](../KONZEPT.md#e-39), [E-04](../KONZEPT.md#e-04), [E-25](../KONZEPT.md#e-25), [E-33](../KONZEPT.md#e-33)
- Deviates from DESIGN.md: no
- Summary: Remote control by VNC when a process needs a human: a real RFB connection to the screen of the login or browser VM (Chromium with a window on Xvfb, `x11vnc` on the VM's loopback, one-time password), only for the owner and, since 2026-12-27, the owner's own paired agent, which opens it for its user (section 3b);
  `vnc.open` and a tunnel through the hub's signed WebSockets, encrypted end to end per direction;
  `needs_human` as the event, `agent-platform vnc` and `subscriptions --vnc` open Screen Sharing without a link; closes when the process goes on or the request's time is over; audit without content

## Context
- The client (2026-11-26): "ich will keinen link, ich will dass du alles erledigst und wenn ich eingreifen muss dann
  gibst du mir kurz vnc"; earlier: "bei so einer situation bitte vnc öffnene, dann mach ich das kurz".
  Occasion: when
  new Claude accounts are registered, claude.ai shows a check for humans.
  It is never circumvented; the person solves
  it.
  The rule on remote control at such checks is E-39 of the concept (branch of the concept text, not repeated here).
- Built before: the check for humans of a login, paused and handed to the owner as a sealed picture with clicks carried
  as `{click: {x, y}}` (only the owner's own identity, `VERIFY_WAIT` 180 s; [ADR-100](100-parallel-subscription-logins.md)
  section 4, KOR-73); the platform browser in its own browser VM ([ADR-085](085-browser-as-platform-operation.md)); the
  work VM ([ADR-059](059-work-vm-on-request.md)); device requests sealed end to end between the user and one device
  (03-api.md section 4.10, 04-crypto.md section 4.5); the rights check and the audit.
- A picture with clicks is not enough for every check: some need a drag, a key, a second click while the page moves,
  or simply a person who sees the page live.
  A remote screen is what the client asked for.

## Decision

### 1. What is offered, and to whom
- Every sandbox with a screen offers a real VNC connection (RFB) **while a process in it waits for a human**, and only
  to the **owner of that process**:
  - the check for humans of a login (ADR-100 section 4) – owner: the login's user;
  - the platform browser of a session (ADR-085) – owner: the task owner (`credential_owner` of the session on the
    device); the browser is offered while it is open.
- **Changed by section 3b (2026-12-27)**: the owner's own agent gets the owner's screens too; the rest of this point is the state before.
  Only the owner's **own identity** may take a screen over (the web's passkey browser, or the agent tool signing as the
  user), **never an agent**: the device answers an agent's `vnc.open` with `failed forbidden` (log line
  `runner.vnc refused reason=agent`), and the hub closes the client end of a tunnel whose request was not signed by
  the user or whose connecting key does not act with the user's own identity (an agent with its own identity, also
  the hosted orchestrator's).
  Limit (as in ADR-100): the device cannot tell a person from a program that holds the user's own key; the
  tool says in its help and errors that a person works on the screen.

### 2. The screen
- The platform browser helper runs Chromium **with a window** on a virtual display (`Xvfb :99`, a screen of
  1360 x 1024 that holds the whole window of the 1280 x 800 viewport with its bars; amended 2026-12-23) when Xvfb is installed, headless otherwise.
  The browser of a login container on the central executor's host (ADR-538 section 2) runs the same way on the
  container's own Xvfb (amended 2026-12-24: its headless browser named itself `HeadlessChrome`, and the provider showed
  its check for humans again after every answer).
  Since 2026-12-27 the container offers that screen by VNC as well: its image installs `x11vnc` and the helper `vnc.sh` with the commands of `workvm-vnc` (below), serving the container's own loopback.
  The executor calls it with `docker exec` as the container's own user, the password on stdin only; the container still has no network.
  The image says so with the label `agent.login.vnc=x11vnc`; an image without it carries logins as before, with the picture with clicks alone (log line `container_without_vnc`).
  The browser looks to a page like a normal desktop browser
  without any disguise: nothing is changed to pass a check (ADR-100 section 4 stays: no solver, no stealth).
- The work image installs `xvfb` and `x11vnc` and the helper `workvm-vnc`: `start` reads a one-time password
  (8 letters or digits; classic VNC authentication uses at most eight characters) on stdin and serves the display on
  the VM's **loopback** only for exactly that password; `connect` joins stdin and stdout with that port; `stop` ends
  the server and removes the password file.
  The runner calls it with `sudo -n` over the slot's `limactl shell`, like
  `workvm-browser`.
  Login VMs and browser VMs use the same image.
- A login sandbox without a VM (`LOGIN_SANDBOX=process`) has no screen: `needs_human` says `vnc_available: false`
  and the picture with clicks of ADR-100 stays the way.
  Since 2027-01-02 that sandbox exists only in `TEST_MODE`, and the hub offers a login only to a device that reports work VMs (ADR-538 §2a).

### 3. The connection
- **Request** `vnc.open {kind: "login"|"session", id}` (a new device-request kind, sealed to the device, `slot` = `id`,
  so the owner holds one connection per screen; no follow-ups).
  The device checks the requester (section 1), finds
  the screen, starts its VNC server with a fresh one-time password, draws a fresh 32-byte tunnel key and answers
  `{step: "vnc", key, password, idle_seconds}` (sealed to the requester like every response; never logged).
  No screen
  of the owner under that target: `failed no_screen`.
- **Tunnel through the hub over the existing signed connection**: both ends open a WebSocket at the hub, signed like
  the device WebSocket – the client `GET /v1/vnc/{request}` (right `owner`; the request must be an active `vnc.open`
  root of the user signed by the user, and the connecting key acts with the user's own identity; since section 3b also the agent that signed the request itself), the device `GET /v1/device/vnc/{request}` (right `device_addressed`).
  The hub
  pairs them (at most 120 s), sends each `{"type":"paired"}` (changed by ADR-544: the same relay carries the terminal
  tunnels, whose ends get the pairing message named for them; an end that leaves or sends before the other one joined
  is let go, a record sent right after its pairing is handed on) and then copies binary records unchanged until one end
  leaves or the request expires.
  The pairing lives in the memory of the hub process (the hub runs as one process).
  The remote screen channels, which wait here up to 120 s for their other end, are open calls under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
- **End to end encrypted**: each direction has its own key `HKDF-SHA256(key, salt = request ID, "agent-vnc-v1\0" ‖
  c2d|d2c)`; a record is `AES-256-GCM` of a chunk of at most 16 KiB of the RFB stream with the record's number as
  nonce, so the hub can neither read nor reorder, drop or repeat records unnoticed; an empty chunk ends a direction.
  The hub sees that a tunnel exists, when, how long and how many bytes – never the screen, the keys typed or the
  password.
  The VNC password is a second lock inside the encrypted stream.
- **On the device** the tunnel's records are joined with `workvm-vnc connect` once the client joined.
  The connection
  ends – and the VNC server is stopped on every path – when:
  - the process goes on or ends (`ended`): the check passed or was given up, the login ended, the browser session
    closed or lost its VM;
  - nothing came from the viewer for `idle_seconds` (`idle`; a VNC viewer sends nothing while nobody works on a screen
    that does not change, so since section 4c this is the request's whole time instead of 120 s);
  - the viewer or the server closed it (`closed`), no client joined in time (`unpaired`), the request's 15 minutes
    ran out (`timeout`, 5 s before their end, section 4c), a record did not open (`broken`), the hub was unreachable (`unreachable`).
    The final response `{step: "done", reason}` names it.

### 3a. The button in the web (amendment of 2026-12-26)
- The owner (2026-12-26): "ich hätte es gern sauber als vnc verbindung nativ auf diesem macos und ich will einen button auf agent.dfx.swiss mit dem ich im zweifel den vnc über einen button starten kann".
- **Why the tool alone was not enough**: since [ADR-082](082-agent-own-identity.md) every new pairing gives the agent tool an identity of its own, and section 1 gives an agent no screen.
  So `agent-platform vnc` refused every tool paired since then, while its guide still named it as the way.
- **The button** "Bildschirm übernehmen" ("Take over the screen") stands in the Browser tab and on the chat card of an open platform browser; a question of a session with the reason `sign_in` links to that tab.
  It is shown only to the task owner, only while the browser is open.
  Since 2026-12-27 it also stands below the check for humans of a subscription login ("Log in", "Add several", also for an organization's subscription by its admin), only while that check waits and only when the device said `vnc_available: true`.
  The web says `vnc: true` in the root of an automatic login to a device with the feature `vnc`, and the button sends `vnc.open {kind: "login", id}` with the login's request, to the login's device.
- **Who asks**: the person's own web session, signed in as always, sends `vnc.open {kind: "session", id, browser_id}` itself, so the checks of section 1 at the device and the hub stay as they are; no new passkey is made.
  `browser_id` is the browser the person sees; when another one took its place before the device answers, the answer is `no_screen`, never the other screen.
  The page opens the device's answer and shows the one-time password beside the button, ready to copy.
- **The pass**: the page then asks the hub for a pass, `POST /v1/vnc/{request}/passes`: 32 random bytes that only the user's own identity gets, for its own active `vnc.open`, valid for 60 s and for one use.
  The hub keeps only its hash, in its memory next to the pairing; a restart of the hub voids it.
- **The helper** is the one of [ADR-544](544-window-ssh-tmux-attach.md), not a second one: the page follows `dfx-agent://screen?request=…&pass=…&key=…`, the applet of `agent-platform window install` hands it to `agent-platform window url`.
  The tool then opens the client end of section 3, `GET /v1/vnc/{request}`, at the hub it is paired with, with the pass in the header `Agent-Screen-Pass` and never in a URL of the hub.
  It signs with its own key, which the hub takes there only for the same user and only with the unused pass; the key alone gives no screen, and the pass alone opens nothing for another user.
  So the button adds no channel to the open calls of rule [E-87](../KONZEPT.md#e-87).
  The hub spends the pass and joins the helper as the client end.
  The tool then opens Screen Sharing on its loopback port as in section 4.
- **The password is never in the link** and never reaches the tool in the clear: the tool hands the device's own VNC challenge to Screen Sharing and the person's answer back to the device, whose server alone decides.
  A wrong password ends the attempt; the button starts it again.
- **An agent on the same Mac** cannot use the button's connection by itself (its own way is section 3b): the hub refuses its key a pass; a pass it saw in a link is spent by the first use and dead after 60 s; and link and key open nothing without the password, which stands only on the person's page.
  Limit, as in section 1: a program that controls the person's own account on the Mac (its screen, its signed-in browser, its clipboard with the copied password) can do what the person can do there.
- **Missing helper**: when no program takes the link, the page says so and names the one step, `agent-platform window install`.
  A tool older than this amendment refuses the link; the connection then ends `unpaired`, and the page says to update the tool.
- **The end** is shown with its reason and a button that starts again.
- **The command** `agent-platform vnc` opened this page for a tool with an identity of its own until section 3b; it opens the native viewer now.
  Since 2027-01-02 every login runs in a work VM and offers its screen; the picture with clicks stays beside it.
- **Not built**: the same take-over inside the web page, for computers without the helper.
  It needs an RFB client in the page (framebuffer decoding, pointer, keyboard layouts and clipboard) or a reviewed dependency such as noVNC, and a browser end of the hub's WebSocket, which today only a signed client or the helper with its pass opens; the encrypted tunnel would stay as it is.

### 3b. The person's agent opens the screen (amendment of 2026-12-27)
- **The owner's decision** (2026-12-27), asked whether one step stays with the owner (a passkey confirmation or typing the one-time password): "ich will es so haben wie ich definiert habe".
  What the owner defined is E-39: "ich will keinen link, ich will dass du alles erledigst und wenn ich eingreifen muss dann gibst du mir kurz vnc".
- **The owner's correction** of the same day: the decision first said that the agent opens the screen and does not operate it.
  The owner withdrew that: "du sollst ihn auch bedienen, du bist hier zum arbeiten".
  So this amendment limits no work an agent does in a sandbox with the platform's tools: the agent operates, and VNC is for the moment the person has to step in.
- **What happens**: the person's paired agent runs `agent-platform vnc (--login|--session|--task|--mac)` or `subscriptions add|login --vnc`, and the screen stands in front of the person, connected.
  Before that the person does nothing: no link, no command, no passkey, no password, no dialog of the platform.
- **What the former rule protected**: section 1 gave a screen to the user's own identity only, so that a check for humans is answered by the person and never by a model.
- **What no longer holds**: the paired agent now receives the tunnel key and the one-time password of its user's screen.
  Nothing technical proves any more that a person sits at the viewer; a program that holds the agent's key can open the screen and send input to it.
  The owner decided this; that the person answers a check for humans is a rule for the agent (E-39), not a technical barrier.
- **What stays, checked by the device and the hub**:
  - the device takes a `vnc.open` only from the owner or an active, unrevoked agent of the owner, verified against the logs (for an organization's login from an active admin or that admin's agent), and offers only the owner's own logins, sessions and Macs (`no_screen` otherwise);
  - the hub joins the client end only for a key that acts as the one who signed the request, so an agent holds the screens it asked for itself, never one the person's web session or another agent asked for;
  - the answer is sealed to the requester, the tunnel is encrypted end to end, and a request, its key and its password serve one connection;
  - a revoked agent keeps no screen: the hub closes the open tunnel of a key as soon as the key is revoked or its session ends (`vnc.close` with the reason `key_ended`), in every hub process, and refuses its next one;
  - the pass of section 3a goes to the person only, and a click sent as `{click}` (ADR-100) counts only from the person.
- **A session's agent** gets no screen: a viewer opens on the computer the tool runs on, and a session has none of the person's.
  The hub refuses its `vnc.open` (`403 forbidden`, `human_only`), which the device refused before; its own work in the platform browser is untouched.
- **How the viewer gets the password**: on macOS the tool gives `osascript` a script on standard input that opens `vnc://:<password>@127.0.0.1:<port>`; elsewhere `vncviewer -passwd` reads its password file from a pipe.
  So the password is in no program's arguments, in no file and not in the tool's result.
  Where no viewer starts, the tool prints port and password on stderr, as before.
  macOS itself receives the address with the password and may log it; the password is useless once this one connection was joined.
- **An older runner** still answers `forbidden`; the tool says that the device is outdated (`no_device`, `device_outdated`).
- **Rejected**: a step confirmation with the passkey and a password shown only on the person's page (the owner wants no step); a `.vncloc` file (the password on the disk); the password as a program argument (every process of the computer reads it); no authentication on the loopback port (any local program could join first).

### 4. The process waits, the platform says so, the owner's control session opens it
- A login whose root says `vnc: true` (a client that takes screens over; sent only to a device that announced the
  feature `vnc`) answers `{step: "needs_human", vnc_available}` when its check for humans starts – the event "a process
  waits for a human" – and offers its screen until the check is gone or given up.
- While a VNC connection to the check is open, the person works on the screen itself: the check sends no pictures and
  keeps waiting (`VERIFY_WAIT` starts again at every look), so the person is never cut off while working.
  When the
  page is no check any more, the login continues by itself (`progress verified`) and the connection ends (`ended`).
- **Agent tool** (`agent-platform`, its own small WebSocket client `agent_platform.wsclient` on the standard library,
  so the tool still reaches only `httpx` and `cryptography`): `vnc --login <request> | --session <id> | --task <id>`
  sends `vnc.open`, listens
  on `127.0.0.1` only (a free port), starts the viewer itself (since section 3b connected, with the password handed over as said there; before with the port only) – on macOS the built-in Screen
  Sharing, elsewhere `vncviewer` when installed – and prints the port and the
  one-time password on stderr only where no viewer starts (before section 3b always); the password is never an argument of another program.
  Every local
  connection first runs the RFB handshake with the tool (VNC authentication with a fresh challenge of the
  tool; the version: section 4b); a connection that does not answer the one-time password is refused and closed, and the tool waits on.
  The
  tool joins the hub's tunnel at once, so the device is paired while the viewer starts, and reads it
  meanwhile, so its socket answers the hub's pings; a device stream that ends or does not open meanwhile ends the
  command at once as `refused`.
  The first connection that answers the password is joined with the tunnel: the tool
  authenticates to the device's VNC server with the same password and only then accepts the viewer (a device server
  that refuses ends it as `refused`); no further local connection is accepted, and the command returns when the
  connection ended.
  No link to click.
  `subscriptions add|login --vnc` puts
  `vnc: true` into the login and, when `needs_human` arrives with `vnc_available`, opens the connection on its own and
  then follows the login again: the owner's control session opens VNC by itself when a human is needed.

### 4a. The browser waits for the person (amendment of 2026-12-26)
- The owner's order of 2026-12-26: while a person is in control, the browser must not close as idle, and the session must not act in it at the same time.
- From the moment the device offers the screen of a session's platform browser until the connection ended (`Browsers.person`, `Offer.hold`):
  - the idle pass leaves the browser open, and its idle time starts again at the end;
  - an action of the session that already runs ends first, then every action answers `ok: false` with a sentence that a person has the screen, and the record keeps the attempt, a typed text masked because no one looked at its field;
  - `browser.close` of the session, and its `browser.open` with a `url`, fail with the same sentence.
- The end of the session, of its task or of the organization's credit still closes the browser; the person then sees `ended`.
- The hold ends by itself with the connection: after 120 s without a viewer, when the viewer leaves, and after 15 minutes at the latest (section 3; until section 4c also after 120 s without input).

### 4b. The viewer's version and a failed handshake (amendment of 2027-01-01)
- The tool's handshake with the local viewer holds for the command (section 3b) and for the button (section 3a) alike.
- The viewer's version decides the form of the handshake:
  - 3.8, and every higher 3.x, gets the handshake of 3.8;
  - 3.7 gets its own, whose failure carries no reason;
  - 3.3, and every other 3.x below 3.7, gets its own, in which the tool names the security type and the viewer chooses none;
  - any other version, and anything that is no RFB version, is refused with an RFB failure reason.
- **Why a higher 3.x counts as 3.8**: RFC 6143 section 7.1.1 reads every unpublished version as 3.3, but the viewer of macOS is known to report 3.889 and to speak 3.8.
  LibVNCServer, the library of the sandbox's `x11vnc`, and TigerVNC decide the same.
- The protection is the same in every version: VNC authentication is the only security type, the one-time password is required, and one connection is joined.
- A connection whose handshake fails uses up neither the listener nor the tunnel, so a viewer may probe first.
- **A failed handshake is never silent**: the tool names each one on stderr at once with its step (`version`, `security_type`, `password`), its reason (`refused`, `closed`, `timeout`, `ended`) and the version or type it received, never the password or the answer to the challenge.
  `ended` is a handshake that was still open when the device's stream ended, the device did not join or the connection to the hub failed.
  When no connection was joined in time, `local` is `handshake_failed`, and the result carries the same under `handshake`; `not_opened` means that nothing connected.
  When the tunnel ended first, `local` says so beside `handshake`: `unpaired` when the device did not join within 120 s or the connection closed before it did, `refused` when the device's stream ended or the connection closed after that.
  The button waits 15 s for the device and starts its viewer only afterwards, so its `unpaired` never has a `handshake`.
  When the connection to the hub cannot be opened or the network fails later, the command ends with that error, and the handshake stands on stderr only.
  That holds for a connection the system gives up as timed out too: only the tool's own limits count as time that ran out.
  A stderr that is gone or closed loses the tool's lines about the screen; the command keeps its result or its error, writes none of them to stdout and ends the listening.
  For the button a password the device refuses stays `password`.
- After a viewer the tool started itself was refused, the tool waits 15 s more for another connection instead of the rest of its 120 s.
  A viewer that closed its connection itself shortens nothing, nor does one that said no version, and neither does a refusal where the person starts the viewer.
- A connection that does not say its version within 10 s is closed.
- A connection that was accepted but is handled only after the listening ended is closed at once, without a handshake.

### 4c. A still picture stays open (amendment of 2027-01-01)
- **What happened**: macOS Screen Sharing connected, showed the whole screen and left 15.0 s and 14.3 s later, in both attempts on a real Mac; the picture was still and nobody typed.
- **What was measured** with the sandbox's `x11vnc` 0.9.16 and its options on a still display: pictures until 0.3 s, then nothing, then one message at 15.4 s, a clipboard text (`ServerCutText`) of length 0.
  Its source says why: 15 s after a viewer came it sends the old X cut buffer once, also an empty one, unless a program owns the selection.
- **What is not proven**: that Screen Sharing leaves because of that message; only a Mac can show it.
  It is the only thing the screen sends at that moment.
- **The screen sends no clipboard**: both helpers start `x11vnc` with `-seldir recv`.
  A text the person copies on the own computer still reaches the sandbox; a text copied in the sandbox no longer reaches the person's clipboard, which a page in the sandbox could fill before.
- **Silence ends nothing**: `idle_seconds` is 900 s, the request's whole time, instead of 120 s, because a person who only looks at a still picture sends nothing.
  A connection lasts at most until 5 s before the request's end (`timeout`): in these seconds the device stops the VNC server and sends the final response.
  The price: a viewer left open holds the session's browser (section 4a) for up to 15 minutes instead of 2; closing the viewer frees it at once.
- **The diagnosis**: `agent-platform vnc --trace FILE` writes one JSON line per message of both directions with its time, type and size, as long as it can read the direction, and at the end who ended the connection.
  It never writes a content: no picture, no key, no pointer position, no clipboard text, and it begins after the handshake, so neither the password nor its answer.
  Where the length of a message is not certain, for example of a picture on its way while the viewer changes the size of a pixel, or of any picture after a viewer's message it does not know, it reads no further in that direction and notes only the size and time of each chunk, so no byte of a picture can appear as a type or a length.
  It is an option of the command only; without it nothing is recorded.
  The file is always a new one of the mode 0600, whatever the umask, and has one name only.
  An earlier file is replaced in one step and only when its user may write it, and stays as it was when that fails; a link, a folder or a device is refused.
  What another program puts in the place of an earlier file between that look and the replacement is replaced with it.
  Where nothing stood, the name is taken only while it is free, so a file, a link or a pipe that appears there meanwhile stays and the command is refused.
- **Not built: a viewer that connects again to the same port.**
  A request, its key and its password serve one connection (section 3b), and the hub and the device end the tunnel with it; a second viewer would need a new message between the tool and the device and a one-time password that is valid twice.
  The command run again gives a new screen with a new password.

### 4d. The same tunnel for the steps of an agent (amendment of 2027-01-01)
- [ADR-5285](5285-a-persons-agent-operates-a-sandbox-browser.md) uses the tunnel of section 3 for `browser.operate` as well, and opens the screen with `browser handover`.
- Both ends try a tunnel the hub did not take again, each time signed anew; `agent-platform vnc` then asks for the screen once more and names the hub's status and the device's word when it still fails.
- A server that does not start is `screen_gone`, `screen_unreachable` or `screen_not_started`.

### 5. Audit (metadata only)
- `device_request.*` as for every device request (kind `vnc.open`).
- `vnc.connect` when both ends joined and `vnc.close {reason, seconds, bytes}` when the tunnel ends, actor the user,
  target the request, the device named.
  Nothing of the screen or the input.

### 6. Feature and older parts
- Feature `vnc` (ADR-060 decision 6): a runner that answers `vnc.open`, understands the root field `vnc` and sends
  `needs_human` announces it; clients send them only to such a device.
  An older runner answers `vnc.open` like every
  unknown kind (`failed upstream_error`); an older client never sends `vnc` and never sees `needs_human`.
- Roll-out: hub first (migration `0043_vnc_open`: the request kind), then runners and the work image, then the agent
  tool.

### 7. Tests
- A VNC double (`tests/platform/runner/vnc/double.py`; the doubles package stays standard-library only): an RFB 3.8
  server with classic VNC authentication whose clicks are clicked into the real page of the login's sandbox, and a
  viewer double that authenticates and clicks.
  The helpers `workvm-vnc` and `vnc.sh` are tested against a fake server program, `vnc.sh` also with the real `x11vnc` on a real Xvfb where both are installed.
- The tunnel (directions, order, forged and repeated records, idle), the hub relay (pairing, one end per side,
  records unchanged, limits, audit without content), the routes (only the owner, the owner's agent for a request it sent itself, and the addressed
  device; a foreign user and an agent that did not send the request are refused), the handler (the owner's agent served, no screen, start failure,
  every end reason), the flow check for humans → VNC → the login continues, and the agent tool (loopback only, viewer
  started connected without the password in its arguments, only the connection that answers the one-time password joined, a device server that
  refuses the tool's handshake, `--vnc` opens by itself, a paired agent opens the viewer).

## Consequences
- The hub learns that a person took a screen over, when, for how long and how many bytes flowed; never what was on it.
- The login VM and the browser VM run a display and a VNC server only while a connection is offered; the server
  listens on the VM's loopback and is reached only through the runner's `limactl shell` (a login container's: on the container's loopback, through the executor's `docker exec`).
- Chromium with a window uses a little more memory than headless (the virtual display).
- Deviation from ADR-085 section 6 ("the live view has no input path"): the owner's own identity has an input path to
  the browser VM **while it takes it over by VNC**; the action record of ADR-085 does not record what the person does
  on the screen (it is the person's work, not the session's).

## Alternatives considered
- A link to a web VNC page (noVNC): the client said "kein link" (the state of 2026-12-26: section 3a, "Not built").
- Opening a port of the device or the VM to the internet: no new open port; the signed WebSocket at the hub is the
  existing way between client and device.
- Relaying through device-request responses: at most 100 responses per request and polling – far too slow for a
  screen.
- Plain RFB through the hub with only the VNC password: the hub would see the screen and the typed keys (ADR-003).

## Deviation from DESIGN.md
None beyond [ADR-085](085-browser-as-platform-operation.md).
