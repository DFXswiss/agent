# Threat model: platform browser and its live picture (ADR-085, 13-work-vm.md §13)

Extends the threat model of the work VM ([work-vm-threat-model.md](work-vm-threat-model.md)); everything said there
about the VM boundary holds for a browser VM, which is a work VM of scope `browser`.

## Assets
1. The content a session sees and does in its platform browser: pictures of pages, URLs, page text, typed text
   (passwords of sites the session signs in to), downloaded files.
2. The confidentiality of the workgroup towards the hub (zero knowledge, ADR-003): the hub must not learn assets 1.
3. The execution device, the site's internal network and other VMs (as for the work VM).
4. The runner and the session sandbox (answers of the helper, the record, the files brought into the workspace).

## Attackers
- **A1 – the page**: any web site the session opens (prompt injection in the page, malicious scripts, exploits of
  Chromium) and therefore anything running as root in the browser VM: the helper `workvm-browser`, the Lima guest
  agent, the kernel.
- **A2 – the hub operator** (honest but curious, or a hub that was taken over): sees every request, every stored row
  and every live frame that passes.
  For A2 this model counts what passes the hub application; an operator who controls the hub host also reaches the central executor that runs there since 2026-12-16 (D-538-2 as changed, [ADR-538](../adr/538-a-runner-is-only-hardware.md) §8 "Compromised hub host"), which this model does not cover.
- **A3 – a member without rights**: an authenticated user or agent of the organization who does not read the session's
  workgroup or task, or a user of another organization.
- **A4 – a network observer** between device, hub and browser.

## Threats and controls
- #: B1
  - Threat: A1 reaches the device, the site network or other VMs from the browser VM
  - Control: The browser VM is a work VM: slot account, host filter, egress only through the Cloudflare tunnel, fail-closed; known limit 13-work-vm.md §6.6 (accepted 2026-11-24)
  - Verified by: WVM-01…10 (ATK), E2E-66 probes from the browser (host loopback, the host's address, a private address)
- #: B2
  - Threat: A1 attacks the runner through crafted helper answers (huge answers, wrong schema, endless frames)
  - Control: Every answer bounded (header 4 KiB, call answer 4 MiB, frame 512 KiB), closed schema, answers become text and files for the session only; a frame is opaque bytes for the runner (sealed, never decoded); the byte budget bounds the frame rate
  - Verified by: runner tests `test_browser_helper.py`
- #: B3
  - Threat: A1 plants files in the workspace through downloads or screenshots
  - Control: The runner writes exactly one regular file at the session's chosen workspace path through the guest import (no links, no specials, no `..`, protected names refused, size limit)
  - Verified by: runner tests, guest import tests
- #: B4
  - Threat: A1 injects instructions into the session through page content
  - Control: Same class as any untrusted content the session reads (ATK-34/40); the sandbox stays closed; the browser holds no platform credential
  - Verified by: existing ATK cases
- #: B5
  - Threat: A1 learns platform credentials
  - Control: None placed in the browser VM (as the work VM, whose one exception - vault items the owner released for a task's job, ADR-904 decision 3 - never reaches a browser VM); the browser profile starts empty and is deleted with the VM
  - Verified by: WVM-06
- #: B6
  - Threat: A2 reads URLs, typed text or page text of the record
  - Control: `browser.action` and `browser.state` are events: AES-256-GCM under `k_event` of the workgroup key, signed by the device; the hub stores ciphertext.
    The record holds no picture since the ADR-085 amendment of 2026-12-12 (the hub stores no pictures; the entries written before keep theirs sealed).
    Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of P7): the browser VM's guest builds the `browser.action` and `browser.state` records, and the party open decision D-538-3 names for the session's events seals and signs them
  - Verified by: zero-knowledge scan of E2E-66, crypto vectors
- #: B7
  - Threat: A2 reads live frames
  - Control: A frame is sealed under `k_frame` (workgroup key, own label, random salt, AAD binding browser, session, workgroup, epoch, seq, time); the hub keeps only the latest ciphertext per session, unlogged, and drops it with the watch.
    Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of P7): the browser VM's guest hands each frame sealed to the central executor, which seals it under `k_frame`; the runner no longer reads the frames
  - Verified by: `browserframe.json` vectors, zero-knowledge scan
- #: B8
  - Threat: A2 swaps or forges frames (a picture of another session, an old picture, a made-up picture)
  - Control: Without `WK_e` no valid frame can be made; the AAD binds session and workgroup (a frame of another session or workgroup does not open); the viewer shows a frame only with a `seq` above the last one and shows its age, so a replayed old frame is not shown as new
  - Verified by: web tests `browserframe.test.ts`
- #: B9
  - Threat: A2 learns metadata
  - Control: It sees that a browser session exists (operation record, `browser.state` sizes), when actions happen (event times and sizes), frame sizes and rates while watched, and who watches.
    Accepted: the same metadata class as terminal output and events (04-crypto.md §7)
  - Verified by: —
- #: B10
  - Threat: A3 watches a session's browser or reads its record
  - Control: `browser=` needs `task:read` of the session (else `404`, like `terminal=`); `browser_action` and `browser_live` frames reach only streams watching that session; the record is read with the events route of the workgroup (`wg:read`); audit `read.stream.browser`
  - Verified by: hub tests of the stream, E2E-66 foreign task
- #: B11
  - Threat: A3 makes a device stream (bandwidth abuse)
  - Control: Watching needs `task:read`; a lease is per watched session and bounded to 3 per stream; the device caps the rate (`decisions.browser.live_max_kbps`, 5 frames per second)
  - Verified by: hub and runner tests
- #: B12
  - Threat: A device posts frames of a session it does not run, or into another workgroup
  - Control: The live route takes only sessions running on the calling device in a workgroup it is assigned to, and `frame.session`/`frame.wg` must name the path's session and its workgroup
  - Verified by: hub tests
- #: B13
  - Threat: A4 reads frames in transit
  - Control: TLS to the hub plus end-to-end encryption of every frame and event
  - Verified by: —
- #: B14
  - Threat: The record shows a password typed into a sign-in form to every reader of the browser view
  - Control: The runner replaces the typed text of a password field, and of a typing that did not succeed, by `••••` in `browser.action`; the live picture shows the field masked as the page does (the record holds no picture).
    The session's `session.tool` record of `browser_type` keeps only `target`, `clear` and `submit`, never the typed text (since 2026-12-12, ADR-025 addendum, `agent_guest.contentfree`); the session's own transcript in its VM still holds the input (its own content, ADR-016).
    Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of P7): the browser VM's guest, which builds the record then, replaces the typed text
  - Verified by: runner tests, E2E-66
- #: B15
  - Threat: Bandwidth without a viewer
  - Control: The device starts the screencast only on the hint of a lease; a process deletes its lease when its last watching stream ends; the device posts at least every 10 s and stops on `409 not_watched`, so at most 10 s after the last viewer left
  - Verified by: runner and hub tests, E2E-66 (no frame without a viewer)
- #: B16
  - Threat: A slow viewer is flooded (or makes other viewers resync)
  - Control: Frames do not queue at the hub: one slot per stream and watched session, outside the stream buffer, sent within the stream's own `browser_kbps`; `browser.action` is not replayed on reconnect
  - Verified by: hub tests

## Not covered (accepted)
- A viewer with `task:read` sees the pictures of sites the session signed in to, including what those sites show
  (account pages).
  That is the purpose of the live view (idea 28).
- The browser VM shares the known limit of the per-account host filter (13-work-vm.md §6.6).
- A holder of the workgroup key (a member or device of the workgroup) working together with the hub could make a live
  frame (frames are not signed, ADR-085 §6); the stored record is signed by the device.
- The browser VM cannot reach the session's own work VM (outside boundary); looking at an app in the work VM goes
  through the unwatched `workvm_browse` (E-09).
- Web JavaScript is delivered by the hub (06-web.md §12): a taken-over hub that ships changed JavaScript can read what
  the browser decrypts; the same limit as every web end-to-end encryption.
