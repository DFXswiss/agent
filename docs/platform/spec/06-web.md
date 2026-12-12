# 06 Web client

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#06-web) (DOC-01).

Status: binding. Implements the user-facing parts of KONZEPT §1–§13 in `web/` (former repository agent-core, ADR-061). Uses the contracts of
`03-api.md`, the formats and flows of `04-crypto.md` and the data model of `02-data-model.md`. Stack decision:
ADR-019. Everything confidential (`00-overview.md` §3) is decrypted **only** in the browser; the UI never sends
plaintext of confidential content to the hub.

## 1. Principles

1. **Thin hub, smart client.** The client verifies the membership log, platform log, wraps and every event
   (`04-crypto.md` §6) before rendering. Unverifiable items are shown as a neutral "unverifiable item" row with the
   error code, never as content and never silently dropped.
2. **Rights in the UI mirror the hub.** Controls that the user's verified rights do not allow are not rendered
   (not just disabled); the hub enforces again (`03-api.md` §3).
3. **Push is a hint, pull is the truth.** Every live frame can be lost; the client repairs gaps by pulling with its
   cursors (`03-api.md` §5).
4. **Mobile first.** Every screen works on a 360 × 640 CSS-pixel viewport (§12).
5. **No spinner for VM/session start.** A countdown with real status is shown instead (§4).

## 2. Stack and structure

### 2.1 Dependencies

| Purpose     | Package                                                                                                                                                                                                                                                     | Notes                                                                                                                                                                     |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Language    | TypeScript (strict, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes`)                                                                                                                                                                               |                                                                                                                                                                           |
| Build/dev   | Vite                                                                                                                                                                                                                                                        | output §10                                                                                                                                                                |
| UI          | React 18, React Router 6 (data router)                                                                                                                                                                                                                      |                                                                                                                                                                           |
| Styling     | Tailwind 3 (compiled, no runtime CSS-in-JS)                                                                                                                                                                                                                 | DFX Work theme in `tailwind.config.ts` (DFX colour scales under the Tailwind names `gray`/`blue`, Inter and Source Code Pro self-hosted under OFL in `src/assets/fonts/`) |
| Terminal    | `@xterm/xterm` + `@xterm/addon-fit` + `@xterm/addon-webgl` (fallback `@xterm/addon-canvas`)                                                                                                                                                                 | §5.5 (no read-only rule since KONZEPT E-52)                                                                                                                               |
| Markdown    | `react-markdown` + `remark-gfm` (ADR-104: bare URLs and tables; no `rehype-raw`, `skipHtml: true`, links `rel="noopener noreferrer nofollow"` in a new tab, only `http(s):`/`mailto:` URLs; tables scroll in a focusable box of their own like code blocks) | chat outputs and whiteboards; plain texts (prompts, fallbacks, operation cards) link their bare URLs under the same rules                                                 |
| Charts      | `uplot`                                                                                                                                                                                                                                                     | monitoring, §9                                                                                                                                                            |
| OPAQUE      | `@serenity-kit/opaque` (a WASM build of `opaque-ke`, pinned by version and hash)                                                                                                                                                                            | the one crypto library besides WebCrypto (ADR-563 §11.1, `04-crypto.md` §1 and §4.17); only `src/core/crypto/opaque.ts` imports it                                        |
| Tests       | Vitest, `@vitest/coverage-v8`, Playwright, `monocart-coverage-reports`, Testing Library                                                                                                                                                                     | dev only                                                                                                                                                                  |
| Lint/format | ESLint (`--max-warnings 0`), Prettier (`singleQuote`, `printWidth 120`) as in the DFX `app` repo                                                                                                                                                            | dev only                                                                                                                                                                  |

No further **runtime** dependency without an ADR. Crypto is WebCrypto only, except OPAQUE through
`@serenity-kit/opaque` (`04-crypto.md` §1). Node 24 LTS for build and test; npm with committed `package-lock.json`.

### 2.2 Directory layout (`web/`)

```
src/core/                 framework-free, runs unchanged in Node (Vitest) and the browser
  encoding/               b64u, canonical JSON (+ non_ascii check), UUIDv7, time formats
  crypto/                 HKDF, AES-GCM, HPKE, Ed25519/X25519, bundle, wraps, events, credentials,
                          device requests, invitation codes, dedupe tag (verification of vectors)
  passkey/                WebAuthn option/response (de)serialisation, PRF extraction, session statement
  log/                    membership-log + platform-log verification (L1–L10, P1–P4), rights projection,
                          wrap rules (W1–W3), rotation-batch builder, catch-up planner
  net/                    signed fetch (agent-request-v1 with the session key), response-signature check,
                          SSE-over-fetch client (frames, heartbeat, reconnect, cursors, gap repair)
  store/                  single application store (event store per scope, entities, decrypted cache),
                          selectors, subscription API (`subscribe(selector, listener)`)
  persist/                IndexedDB: session key (non-extractable CryptoKey), session certificate meta,
                          verified log heads per org, verified platform-log head, optional device key,
                          last cursors; nothing else
  jobs/                   background jobs (§11)
  i18n/                   message catalogs `de.json`, `en.json`, error-code catalog
src/ui/                   React components, routes, hooks (`useStore(selector)` via useSyncExternalStore)
src/main.tsx              bootstrap: config check (§10.4), restore session, router
tests/                    Vitest unit tests (core and ui 100 % on their own, ui via Testing Library)
e2e/                      Playwright specs for web-only flows against a hub test server (full E2E in e2e/platform)
```

`src/core` MUST NOT import React, the DOM outside `persist/` and `passkey/`, or anything from `src/ui`.

### 2.3 State management

One store in `core/store` holds: config, me, orgs (verified log state, rights, keys in memory as non-extractable
`CryptoKey` or raw bytes in closures), workgroups, tasks, sessions, operations, notifications, devices,
decrypted event bodies, metrics, connection state, job state. Scope keys and the identity private keys live only in
memory. A browser that **stays signed in** (rule E-40, [ADR-102](../adr/102-stay-signed-in.md); the default, §3.4)
keeps the identity at rest under its non-extractable device key (`persist/device-key`, §3.3): at start-up `restore()`
opens it and unlocks (`GET /v1/me`, logs and wraps verified) without a gesture, in every new tab, after closing and
reopening the tab and after a browser restart. Without that entry ("Stay signed in" off, "Forget on this browser") a
page reload is `locked` and requires the passkey (or recovery code) again. The store is updated only by core modules;
React reads via selectors.

Volume bounds (ADR-086 §1, `decisions/KOR-35.md` §4):

- **Event store.** A bounded store per scope in two classes with a bound each: the bulk kinds of sessions (`session.output`,
  `session.tool`, `session.file`, `session.hook`, `session.terminal`, `usage`) and every other kind (titles,
  whiteboards, profiles, prompts, statuses, operations); each class holds at most 5 000 events and 64 MiB
  (ciphertext plus decrypted body), so chat traffic never evicts titles or whiteboards. A class over its bound drops
  its oldest events (lowest `scope_seq`) first. Eviction never leaves a silent gap: every list's page state (`pages`
  slice: scope, query, boundary = its `before` cursor) whose boundary lies at or below an evicted event is raised
  just above it, so "Earlier" reads the evicted rows again; every mounted list (the newest page a view just opened
  as much as pages read back with "Earlier") keeps its rows at or above its boundary up to twice the bound before
  the oldest go, so bulk inflow of other tasks never empties a chat that was just opened. Task titles keep their read position in the same
  slice, so an evicted title is read again. Terminal chunks of watched sessions are kept in the `terminal` slice
  (§5.5).
- **Shown tasks.** Mounted views register the tasks and sessions they show (`core/store/focus.ts`,
  reference-counted). A live event of a bulk kind whose header names neither is not decrypted and not stored (only
  the channel's cursor moves); the view that opens such a task later reads its newest page.
- **Loading.** Chat, session chat and operations read the **newest** page of their query
  (`GET /v1/scopes/{scope}/events?before=…`, `core/net/pages.ts`) and older pages only on "Earlier"
  (`core/tasks/pages.ts`, state in the `pages` slice); stored bulk events below a newest page read again after a
  skip lie before a gap and are dropped (except what another mounted list shows at or above its boundary); a view
  renders only events at or above its list's boundary, and a re-read of
  the newest page raises the boundaries of overlapping lists of the same scope (e.g. the session chat). A forced
  refresh (after `resync`) while a read runs queues one fresh read after it instead of joining the running one. Single pulls (profiles, one task's title or prompts, an operation's events)
  read one newest page; a board at most 10; task titles of a list are read per workgroup, newest pages first, at
  most 10 pages per call. Nothing loops over all pages. An old hub that refuses `before` (`400 request_invalid`) is
  asked once more without it and served by bounded ascending windows from then on: the scope head is cached per
  client and scope (only the first page reads it); when the windows below the head find nothing, a search by halves
  finds the newest older match, so a chat whose content lies far below the head never opens empty (the view shows
  its loading state meanwhile; an emulated page is empty only when nothing older exists).
- **After `resync`** the channel pulls only the non-bulk kinds up to the head; every mounted view reads its newest
  page again. A `resync` that arrives while an earlier one still waits in the channel's queue is dropped (the waiting
  one covers both): a burst of oversized frames brings hundreds of them.
- **Timeline.** A change of the events alone is merged into the sorted timeline (new and replaced items only); a
  change of the task or its sessions rebuilds it.

### 2.4 Routing

| Route                                               | Screen                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | Right                                         |
| --------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------- |
| `/`                                                 | public landing page (§2.4a): presents the platform, "Sign in" top right → `/login`; on an unlocked browser "Open app" → where `/app` leads                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | anon                                          |
| `/app`                                              | the way into the app: unauthenticated → `/login`; else the landing org (last used, else first not private) → `/o/:org`, without org `/settings`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | –                                             |
| `/invite` (code in fragment `#…`)                   | invitation (§3.1), with the inviter's personal message of the package; with agent pairing parameters after the code: new account through the user's agent (`11-agent-access.md` §5.2), with the agent's request message (`t`) in the agent block                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | anon                                          |
| `/connect` (pairing in fragment `#…`)               | confirm the pairing of the user's AI agent with one passkey gesture (`11-agent-access.md` §5.1); shows the agent's request message (`t`) as a quote                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | anon → user                                   |
| `/login`                                            | login and unlock (§3.4)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | anon                                          |
| `/recover`                                          | recovery (§3.5)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | anon                                          |
| `/o/:org`                                           | home: first-task composer (§4) and recent tasks of the default workgroup                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | org:member                                    |
| `/o/:org/tasks`                                     | task overview: all tasks of the readable workgroups (§5.1a, KOR-32)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | org:member                                    |
| `/o/:org/w/:wg`                                     | task list + composer of a workgroup (§5.1)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | wg:read                                       |
| `/o/:org/t/:task`                                   | the task (§5.2b Details, default since 2026-12-02), tabs: Details, Claude Code (§5.2a, `?tab=terminal`), Chat (§5.2), Sessions, Pull requests (§5.6), CI (§5.6a, `?tab=ci`), Operations, Costs, Whiteboard, Audit                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | task:read                                     |
| `/o/:org/s/:session`                                | session detail: terminal (§5.5), chat of that session, children; below its facts the Claude subscriptions that served it, each named as in §5.2c with its tokens, requests, share and first and last use, the one in use now, or "now on no subscription (<access>)" (`session.subscriptions`, ADR-103 §5); below that one line why it runs on its model access (`session.access`, `SessionAccess.tsx`, ADR-818 §8, from `subscriptions.decision` of the detail answer): "Runs on <name> – 72.5% free, the most of the subscriptions it may use." - the figure "net free" the hub decided with, written as "My subscriptions" writes it; "the most" only when the hub says so (`most_free`) and the starts in flight did not decide; when they did (`in_flight`: another subscription had the higher figure and the sessions started on it since its reading put it behind) "Another subscription it may use had more free quota; the sessions started on that one since its reading were counted against it"; else "It keeps the subscription it runs on while that stays usable"; a session that waits on a subscription says why instead of "Runs on" ("The subscription it waits on, <name>, is used up" / "does not cover its model right now" / "cannot be used right now"); the owner's own subscription or API key, DFX platform access and "Waits for model quota until <time>" with their own sentences - a session that waits on its owner's own subscription or on DFX access says why it waits on that access, never that it runs on it: DFX access is used up, and the own subscription "is used up or does not cover its model right now" ("The owner's own subscription, which it waits on, is used up or does not cover its model right now" - the hub orders that wait for both, and its decision names no cause for an own access, so the sentence never says "used up" alone); a session without an access says the text of the error catalog for the hub's reason (the `body` of `model_access_unavailable` or `model_quota_exhausted`, §2.5 - no second wording), for a reason the catalog does not know "No model access: no subscription was eligible"; then how many other subscriptions it may use are usable and not usable, a note when the session's device does not carry out the hub's choice yet, when it was chosen, and the link "Go to your AI subscriptions" (`shell.link.subscriptions`, the link the home screen and the settings section of the model quotas have - no second wording). The other subscriptions are counted, never listed: their list is `/subscriptions` (E-61; `one-place.test.tsx` holds the link). The chosen one is named as the reader may read it - a token file by its label, a record as "My subscriptions" names it, one the hub sent without a name as "a subscription of the organization". The client computes and compares no figure (E-58). Nothing is shown for a session the hub never decided for | task:read                                     |
| `/o/:org/whiteboard` and `/o/:org/w/:wg/whiteboard` | whiteboards (§6.1)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | org:member / wg:read                          |
| `/o/:org/members`                                   | members and rights (§7.1)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | org:member (edit: admin)                      |
| `/o/:org/workgroups`                                | workgroups (§7.2)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | org:member (edit: admin)                      |
| `/o/:org/pulls` and `/o/:org/w/:wg/pulls`           | pull requests of the default / a workgroup, "Fix conflicts" (§5.6, KOR-48)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | wg:read (link, fix: wg:write)                 |
| `/o/:org/starts`                                    | who started whom: the start tree of the sessions of the organization, pins (§5.3a, ADR-715)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | org:member (only readable workgroups)         |
| `/o/:org/w/:wg/settings`                            | workgroup settings: repositories, protected branches, PR draft default (§8.1)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | wg:read (edit: wg:write)                      |
| `/o/:org/devices`                                   | devices (§7.3)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | org:member (edit: admin / private-org writer) |
| `/o/:org/monitoring`                                | monitoring (§9.1)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | org:member                                    |
| `/o/:org/monitoring/unassigned`                     | monitoring entries not assigned to a listed device or VM (§9.1)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | org:member                                    |
| `/o/:org/audit`                                     | audit (§9.2)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | org:member (scope per `03-api.md` §4.11)      |
| `/o/:org/github`                                    | company GitHub accounts of the organization (§8.1, KOR-47)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | org:admin                                     |
| `/notifications`                                    | notification center (§6.2)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | user                                          |
| `/orchestrator`                                     | the user's one hosted orchestrator (ADR-320, ADR-763, 11-agent-access.md §11a): opening the page finds it, or creates it on first use (the hub refuses a second one), continues it and opens its task; no list, no "New orchestrator"; the hub's status while it starts, "Try again" after a refusal. It shows the state as the hub computes it (`status`: starting with its step, paused with the reason, since when and when it continues, "Jetzt fortsetzen" where possible) while the orchestrator is created or started, continued and approved in the background (ADR-320 §1a)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | user                                          |
| `/settings`                                         | account and security: the account ID, passkeys and recovery code, connected agents, sign out (§3.6, §8.3; ADR-642: a former anchor `/settings#<section>` leads to the page of that section)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | user                                          |
| `/settings/preferences`                             | personal rules, push notifications, language (§2.5, §8.2a, §10.6)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | user                                          |
| `/settings/connections`                             | GitHub, mailboxes (§8.1), Telegram (§8.4), agent vault (§8.5)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | user                                          |
| `/settings/connections/vault`                       | the full list of one collection of the agent vault (`?collection=`, §8.5, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | user                                          |
| `/subscriptions`                                    | the overview of the category "AI subscriptions", "My subscriptions": the hub's figures, the two charts open at the top, the subscriptions that need an action, and the ten with the least left behind one closed line (`?list=1`; owner decision 2026-12-11) (§4.0 "My subscriptions", ADR-091, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | user                                          |
| `/subscriptions/all`                                | its full list: every subscription of the user with its readings in its category on three levels and, apart, every subscription of another owner the user's sessions may use, grouped by organization, one shared with an organization named by its owner's member name, one of the operator's pool by nobody (§4.0 "My subscriptions", ADR-091, ADR-703, ADR-754)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | user                                          |
| `/subscriptions/usage`                              | who used how much of the user's subscriptions: the figures and the ten fullest subscriptions in use (§4.0 "Who used how much", ADR-103)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | user                                          |
| `/subscriptions/usage/all`                          | its full list: every subscription of the period with search, order and filters (§4.0, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | user                                          |
| `/subscriptions/usage/:subscription`                | one subscription: its people, their tokens and their sessions (§4.0, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | user                                          |
| `/subscriptions/manage`                             | manage the Claude subscriptions: add, and the ones that need attention first with their actions – log in, name, use, log out, remove (§8.2)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | user                                          |
| `/subscriptions/manage/all`                         | its full list: every subscription with search, order and filters (§8.2, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | user                                          |
| `/subscriptions/access`                             | model access, credentials, model access of the organization (§8.2)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | user                                          |
| `/o/:org/billing`                                   | credit and usage of the organization (12-billing.md §9)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | org:member                                    |
| `/o/:org/skills`                                    | the organization's skill source and the source of each workgroup (§8.2b, ADR-433)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | org:member                                    |
| `/platform/invites`                                 | platform invitations (§7.4)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | platform:inviter                              |
| `/platform/fleet`                                   | the platform's devices and VMs: the figures and one row per device (§7.6)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | platform:admin                                |
| `/platform/fleet/all`                               | its full list: every platform and org device with search, order and filters (§7.6, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | platform:admin                                |
| `/platform/fleet/:device`                           | one device with its values, its VMs in groups and the memory inside them (§7.6, ADR-796)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | platform:admin                                |
| `/security`                                         | security page (§10.5)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | anon                                          |
| `*`                                                 | not found                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | –                                             |

The fragment of `/invite#<code>` is read once, then removed with `history.replaceState` so it does not remain in
history; it is never sent to the hub, logged or stored.

Every way into the app that used to name `/` names `/app`: the sign-in without `next`, "to my account" of an
invitation, the end of a recovery, leaving an organization, "Home" of the not-found and "not available" pages, the brand
of the app's header while unlocked (anonymous: `/`) and the start URL of the installed app (§10.6).

### 2.4a Landing page

The public page at `/` ([E-42](../KONZEPT.md#e-42), interpretation [A23](../KONZEPT.md#a-23)).

- **Look.** In the look of dfx.swiss: navy page (`dfx-navy #0a3055`), a deeper navy footer and bands (`dfx-deep
#072440`), panels `dfx-panel #0f3a63`, Inter; the DFX accent red `#f5516c` only for large text (4.0:1 on navy) and
  marks, a darker red `#d42f4c` under white button text (4.8:1). The page has no app shell: its own sticky header with
  the DFX logo in white letters and the word "Agent" on the left, anchors to the sections from `md`, and the button top
  right; its own footer.
- **Button.** "Sign in" → `/login` (after the sign-in `/app`); on an unlocked browser "Open app" → the landing org, else
  `/settings` – the target of `/app`. The page never redirects: an unlocked browser stays on it until the button is used.
  The same button stands in the hero and in the closing band.
- **Sections, in this order.** Hero (title, lead, the button and "How it works") · how it works (passkey sign-in, a
  task per request, decide where it matters) · features (agents in roles, every action a checked operation, GitHub, work VM / test runs /
  browser, live on the phone, resume) · security (what the server cannot read, where content is processed – the
  execution devices –, link to the security page §10.5) · teams and own resources (rights, shared sessions, whiteboards,
  devices, subscriptions, support release; pricing: no DFX fee with own hardware and own AI access, otherwise tokens and
  VM seconds from prepaid credit in USD; agents as users) · closing band (access by invitation, button, DFX support).
  Every statement names a built requirement of `01-requirements.md`; what is a concept only is not shown; each piece
  of information is shown once (§12.3b): the hero names no single feature, the execution devices are named once in
  security (who holds the keys) and once in teams (where the capacity comes from), the access by invitation only in
  the closing band.
- **Footer.** As on dfx.swiss: Resources (Brand Kit, GitHub of this repository, Support, Status, and the security page),
  Company (Imprint, Privacy Policy, Disclaimer, Terms and Conditions, DFX Services AG) and the address of DFX AG. The
  legal entries link the existing DFX pages in the page's language (`docs.dfx.swiss/<de|en>/…`); no legal text is
  written here.
- **Drawings.** Own SVG drawings inline (hero: a main agent, its subagents and the checked line of the platform; line
  icons of the features), decorative (`aria-hidden`); no mark other than DFX's.
- **Weight.** The page and its texts (area `landing`, `core/i18n/lazy/landing.ts`) are a chunk of their own
  (`build/chunks.ts`), loaded after the first load, without the screens chunk; nothing of a user is read before sign-in.

### 2.5 Internationalisation and messages

- Locales `de` and `en`. Initial locale = `user_settings.locale` if signed in, else the first supported
  `navigator.languages` entry, else `en`. Switch in `/settings/preferences` (`PUT /v1/me/settings`).
- All UI strings come from `core/i18n/<locale>.json`; a unit test asserts both catalogs have the same keys.
  An area whose texts only lazily loaded screens use may live in `core/i18n/lazy/<area>.<locale>.json` and is added
  to the catalogs by `core/i18n/lazy/<area>.ts` when the first of those screens loads (the area `model`, KOR-50), so
  it stays out of the first load (§12.2); the same parity test covers it.
- **Error catalog:** every error code of `03-api.md` §11 and `04-crypto.md` §8 has an entry
  `{title, body, action}` in both languages; unknown codes render a generic message showing the code. A unit
  test enumerates the codes from `contracts/` and fails on a missing entry.
- Numbers, money (USD, 4 decimals below 1 USD) and dates via `Intl` with the active locale.

### 2.6 Signed requests and the session

`core/net` signs every non-anonymous request with the session key (`03-api.md` §1). A browser that stays signed in
renews its session by itself (rule E-40, [ADR-102](../adr/102-stay-signed-in.md)): every minute it looks at the stored
session and takes over an end (or a new key of the same user) another tab wrote; when this browser's last renewal is an
hour old, or less than 5 minutes are left, one tab – under the Web Lock `agent-platform.session-renew` – sends `POST
/v1/session/renew`, signed by the still valid key, and stores the new end (30 days) with the time of the renewal; a
sign-in renews at once. Otherwise (and if a renewal fails), on `401 session_expired` or less than 5 minutes before
`expires_at` the UI shows a non-blocking "Sign in again" prompt; the re-login (§3.4) replaces the session key without
losing the screen. `POST /v1/session/end` on explicit sign-out, then IndexedDB session entries and this browser's
device-key entry of the user are deleted and memory is cleared.

## 3. Invitation, registration, login, recovery, passkeys

### 3.1 Invitation screen (`/invite#<code>`)

States and steps (`04-crypto.md` §5.1–§5.3):

| State                            | UI                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | Calls                                                                                                                                                                                       |
| -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `parsing`                        | –                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | parse code (`invite_code_length`/`invite_code_invalid` → error state with "Check the code")                                                                                                 |
| `lookup`                         | "Checking invitation…" (short, no countdown)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | `POST /v1/invites/lookup`                                                                                                                                                                   |
| `invalid`                        | one message for unknown/used/revoked/expired (`invite_unknown`), `invite_expired` separately                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | –                                                                                                                                                                                           |
| `org_verify` (org invites)       | –                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | open package, verify the log **returned by the lookup** (the invitee is not a member yet and cannot call `GET /v1/orgs/{org}/log`); failure → blocking error (`invite_not_in_log`, `log_*`) |
| `intro`                          | what the invitation grants: org name and workgroup names (from the package fields `org_name`/`wg_names`), the inviter's personal message when the package has one (`message`, rule E-28: a quote marked as the inviter's words, plain text; also on `existing_account`), role, expiry, "You have not joined <org> yet"; org invitations: "I already have an account – sign in and join" first (the login ceremony, unlock and `accept` in one action), then "New here – create an account with a passkey" with the display name, and a sentence against a second account by mistake; platform invitations in a browser with a stored session: "This invitation would create a second, separate account" with "Go to my account" and "Create a second account anyway"; the step waits until the stored session was restored (a session still starting never lands in the new-account path); with a valid session the client goes to `existing_account` directly (KOR-36) | –                                                                                                                                                                                           |
| `existing_account` (org invites) | "Join <org> with your existing account", "You have not joined <org> yet"; one main button: "Join <org> as <name>" when unlocked (the name of the account's own `member.profile` in its orgs), else "Join <org> with my account" (one passkey gesture signs in, unlocks and joins); the name is the account's, "Use another name in this organization" opens the field (asked for only when no org of the account has a name); side paths "Use another account", "Create a new account instead" (KOR-36)                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | login ceremony §3.4 if locked, in the same action; then `accept` with the registered identity (`04-crypto.md` §5.2a); `invite_registered` → error state                                     |
| `create_passkey`                 | gesture 1 explained ("Your device will ask you to create a passkey")                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | `POST /v1/passkeys/register/begin` (ES256 only), `navigator.credentials.create()`, `POST /v1/passkeys/register/finish` (incl. the self-wrap of the user's new `CK_1`)                       |
| `unlock_passkey`                 | gesture 2 explained ("Confirm once more to sign in")                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | login ceremony §3.4; `PUT /v1/me/bundles/{slot}` with the PRF output                                                                                                                        |
| `prf_required`                   | §3.3 – the new passkey gave no PRF output: the registration is withdrawn, "Try again with another passkey" returns to `intro` (KOR-22); with PRF the flow goes from `unlock_passkey` straight to `accept`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | `DELETE /v1/me/registration`                                                                                                                                                                |
| `accept`                         | progress "Joining …"; a failure (hub unavailable, new release) says "You have not joined yet – try again" with "Try again" in the same tab (the code stays in the screen's memory); a retry after an accept whose answer was lost finds the membership (`GET /v1/me`) and continues with `done`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | `POST /v1/orgs/{org}/log` (`accept`) or `POST /v1/orgs` (genesis for platform invites, §3.1.1)                                                                                              |
| `done`                           | navigate to `/o/:org` with the first-task composer (§4); after an org invitation the header shows "You are now a member of <org>" until closed (KOR-36)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | –                                                                                                                                                                                           |
| `missing`                        | no code in this tab (reloaded after the code left the address): "The invitation link is no longer in this tab … Nothing was joined. Open the invitation link once more." (KOR-36)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | –                                                                                                                                                                                           |

Cancel handling (`AbortError`, `NotAllowedError`): return to the previous step with "Passkey creation was
cancelled – try again"; never create partial users twice (register/begin is repeated with a new ceremony; the hub
ignores the abandoned one).

#### 3.1.1 Platform invitation

No package. After gesture 2 (with PRF) the client creates the private organization: name "Privat <display name>" (every locale),
default workgroup named like the org, `OK_1`, `WK_1`, self-wraps (the user's `CK_1` exists since registration), `genesis{private:true}`, profile
events, `member.profile` with the display name entered on the intro screen (required, 1–80 chars), all in
`POST /v1/orgs` with `platform_invite_id` (`04-crypto.md` §5.3). Org invites also ask for the display name and send
`member.profile` right after `accept`.

### 3.2 Recovery code (KOR-22, ADR-055)

No step of the registration asks for the recovery code, and nothing re-types it.

- **Passkey with PRF (normal case):** after gesture 2 the platform opens. No code exists (the unset recovery slot of
  `04-crypto.md` §4.1) and none is shown; no reminder, no banner, no dialog.
- **Code display** (wherever a code is shown): one screen with the code in groups `XXXXX-XXXXX-XXXXX-XXXXX-XXXXXX` in a
  monospace block, "Copy", "Download as text file" (file generated client-side via `Blob`, name
  `agent-recovery-code.txt`), one line saying what it is for here, and **one** button. No re-typing, no "Skip".
- **Passkey without PRF:** not accepted for a new account (§3.3 "PRF required"); with ADR-563 (AUTH-06) accepted
  with a passphrase (§3.7).
- **No mandatory code for any account (ADR-563 §9):** where a password or a passphrase is set, one plain sentence
  says that the account cannot be recovered if it is lost (§3.7); nothing else, no code step.
- **Settings** ("Passkeys and recovery", §3.6): "Recovery code" with one line of purpose and, while no code exists (the
  slot is the unset one), one quiet line "You have no recovery code yet." The button reads "Create recovery code", or
  "Create a new recovery code" once one exists. The browser draws the code, seals the identity in memory with it and
  shows it with "Done"; "Done" runs `POST /v1/me/recovery/begin`, the passkey gesture and `PUT
/v1/me/bundles/recovery` with `assertion` (KOR-01); an old code stays valid until the hub accepted the new one. A
  cancelled gesture keeps the shown code for another try; "Cancel" leaves without sending anything.
- **After a recovery** (§3.5) the new code replaces the used one and is shown with "Continue".

### 3.3 PRF required; `prf_missing` guidance

> **Superseded by ADR-563 §6 (rule E-55; built by AUTH-06).** A passkey without PRF output is no longer refused: at
> registration, when added and in a recovery it is kept, the non-blocking notice of §3.7 appears and the user sets a
> passphrase for it; at a later sign-in without PRF the device key unlocks, else the passphrase, else the recovery
> code. The "PRF required" message and its clean-up below are the built state until AUTH-06; the `prf_missing`
> guidance keeps the device key ("Remember this browser") and the recovery code and gains the passphrase.

**PRF required (KOR-22, ADR-055).** A passkey whose sign-in gives no PRF output is not accepted – at registration
(gesture 2 of §3.1), when adding a passkey (§3.6) and for the new passkey of a recovery (§3.5). One message for all
three: "This passkey cannot open your data. You need a passkey that can open your data.", one line about what happened
(registration: no account was created, the invitation is still valid; adding: the passkey was not added; recovery:
the passkey was not added, the recovery code still works), what works (the passkeys built into the device: iCloud
Keychain on Apple devices from iOS 18 / macOS 15, Google Password Manager on Android and in Chrome), what does not
(Bitwarden currently does not support PRF for the passkeys it stores), the hint to delete the unusable passkey in the
password manager, and "Try again with another passkey". The provider list lives in one place, the `passkeys`
catalog (`passkeys.prf-required.*`). Clean-up before the message: registration – `DELETE /v1/me/registration`
(`03-api.md` §4.1) deletes the unfinished account and frees the invitation at once, then the browser signs out; if the
hub cannot (older hub), the message adds that the invitation is usable again after 24 h at the latest (orphan job);
adding – the previous session removes the new passkey (`DELETE /v1/passkeys/{id}`, which also ends its new session);
recovery – the new passkey removes itself (its session ends), the browser signs out, and "Try again" begins the
recovery again with the same code (nothing was replaced).

**`prf_missing` guidance** – for accounts that exist already (made before KOR-22, or a PRF passkey that signs in from a
browser or password manager that gives no PRF output, e.g. a synced passkey in a browser without PRF support). Shown
when the login ceremony returns no PRF result (detected **per login**, `04-crypto.md` §5.4):

1. Explain: "This passkey cannot open your data on this device."
2. Options: (a) enter the recovery code (unlock only: bundle from the signed `GET /v1/me/bundles/recovery`, no rotation and
   no new passkey; the §3.5 recovery flow is only for users without any working passkey); (b) "Remember this browser":
   after unlocking, create a non-extractable AES-GCM key in IndexedDB that encrypts the identity bundle locally
   (`persist/device-key`); the browser then stays signed in (rule E-40) and the next login on this browser unlocks
   with it; (c) add a PRF-capable passkey from another signed-in device (§3.6).
   The device key is per browser profile and is also the key of "Stay signed in" (§3.4, rule E-40,
   [ADR-102](../adr/102-stay-signed-in.md)): written after every unlock while that choice is on, deleted when it is off
   and at sign-out. `/settings` lists it under "Stay signed in" ("This browser stays signed in and opens your data without
   a passkey (since …)") with "Forget on this browser" (deletes the IndexedDB entry and stops the renewal of §2.6; a reload
   then asks for the passkey), or, without an entry, "Stay signed in on this browser".

### 3.4 Login and unlock (`/login`)

One button "Sign in with passkey" → `POST /v1/passkeys/login/begin` → new session key (P-256, non-extractable) →
statement → `get()` with PRF → `POST /v1/passkeys/login/finish` → decrypt bundle with `KEK_i` (or device key / recovery
code per §3.3) → load `GET /v1/me`, verify logs of all orgs (§11.3), fetch wraps (`GET /v1/wraps`) and open scope keys
→ route. Unlock failure after a valid login (`decrypt_failed`) shows §3.3 options.

Below the button the checkbox **"Stay signed in"** (rule E-40, [ADR-102](../adr/102-stay-signed-in.md); `login.stay`),
on by default, with one line on what it does and "not on shared devices". The choice is kept for this browser
(`localStorage`, `Prefs.staySignedIn`) and applies to every unlock, also the sign-ins of invitations and recovery: on,
the device key of §3.3 keeps the identity and the session renews itself (§2.6), so a reload, a new tab, a closed and
reopened tab and a browser restart open unlocked without the passkey until the user signs out; off, this browser's
entry is deleted and a reload is `locked` as before.

### 3.5 Recovery (`/recover`)

Enter code → `POST /v1/recovery/begin` → decrypt recovery bundle → sign proof → `POST /v1/recovery/finish` → create a
new passkey (gesture 1) → login (gesture 2) → upload passkey slot (a new passkey without PRF is refused, §3.3) → **new
recovery code** (§3.2: stored at once, shown with one "Continue", no re-typing) → home. Rate-limit responses (`429`) show the retry time.
With ADR-563 (AUTH-04 … AUTH-06) the new method after the code is the user's choice among all three (§3.7), and a new
passkey without PRF is kept with a passphrase instead of refused.

### 3.6 Passkeys in `/settings`

List (`GET /v1/me`: created, last used, `prf_seen`), "Add passkey" (`04-crypto.md` §5.6: first a confirmation with an
existing passkey, `get()` over the challenge of `POST /v1/me/recovery/begin`, then `create()`; option "on another
device" uses the platform's hybrid/QR UI of `create()`; a passkey without PRF output is removed again, §3.3), "Remove" (`DELETE /v1/passkeys/{id}`; disabled for the last one,
`last_passkey`). With ADR-563 this section becomes "Sign-in methods" (§3.7).

### 3.7 Sign-in methods **(new, ADR-563, rule E-55; built by AUTH-04 … AUTH-06)**

One screen model for the invitation (§3.1 `intro`/`create_passkey`), `/login` (§3.4), the recovery (§3.5) and the
settings (§3.6). Steps and endpoints: `04-crypto.md` §5.14, `03-api.md` §4.1a.

- **Choice.** Registration and sign-in always show all three methods, in this order: **Passkey** first, visually
  preferred, with the mark "Recommended – the most secure way" (`methods.passkey`); **Email and password**
  (`methods.password`); **Key file** (`methods.key`). The mark is information only: nothing else differs. "Stay signed
  in" (§3.4) applies to every method.
- **Passkey.** As §3.1 and §3.4. Without PRF output (gesture 2, a sign-in, an added passkey, a recovery) the flow
  goes on: one non-blocking text block – "This passkey cannot open your data by itself, so it needs a passphrase. A
  passkey that can do this (for example the one built into your device) is more secure." – next to the passphrase
  field (`passkey.no-prf`), the strength check of ADR-563 §8 and, as plain text, "If you lose this passphrase, your
  account cannot be recovered." (`passphrase.notice`); no confirmation, no extra screen, no "try again". At a later
  sign-in without PRF: the
  device key opens without a question, otherwise "Enter the passphrase of this passkey" (`passphrase.unlock`), with
  the recovery code as a side path.
- **Email and password.** Fields email and password; at registration the password field has the strength check of
  ADR-563 §8 (a meter, the reason in words, "Generate a passphrase" filling in five words) and below it, as plain text,
  "If you lose this password, your account cannot be recovered." (`password.notice`). After "Create account" the
  page asks for the code of the verification mail (also reached through the mail's link
  `/verify-email#<method_id>.<code>`, which carries both values); then it signs in. Sign-in is email and password only – never a link or a code. A wrong password and an unknown email
  give the same message.
- **Key file.** Registration generates the key in the browser and downloads the key file (`agent-access-key-<first
8 characters of the fingerprint>.json`) with the plain sentence "If you lose this file, your account cannot be
  recovered." and the fingerprint. Sign-in: "Choose key file" (a file
  input; the file never leaves the browser), then the account opens.
- **Settings "Sign-in methods"** (replaces "Passkeys and recovery"; `settings/sections/methods`): every method with
  kind, created, last used and its detail (passkey: PRF or passphrase; password: email and whether it is verified; key:
  fingerprint); "Add passkey", "Add password", "Add key file", "Change passphrase", "Change email", "Remove" (disabled
  for the last sign-in method, `last_method`); each change asks for the fresh proof of `04-crypto.md` §5.14.5 when the
  sign-in is older than 300 s. The recovery code stays below as an optional item (§3.2).
- **Recovery** (§3.5): after the code, the user chooses the new method among all three.
- Texts live in the catalogues `methods`, `passkeys`, `password`, `passphrase` (`de`, `en`); the provider statements
  of §3.3 become information on the notice, not a refusal.

## 4. First task and countdown

### 4.0 Situation view (home of an organization, `/o/:org`, KOR-39, ADR-076)

The home of an organization shows ONE overview of all tasks, across every organization of the user and every
workgroup they read (2026-12-01: "ich brauche eine grosse übersicht aller tasks, nicht zwei"). In this order: the
overview with the list of its chosen tile, the composer, the subscriptions.

- **One overview of all tasks** first, at the very top (`core/attention/tiles.ts`; the counting of
  contracts/changes/HOME-COUNTS.md): one set of tiles with one way of counting, over every organization of the user
  as the hub sums them (`GET /v1/me/attention/summary`, HOME-TOTALS, rule E-58: the page shows the hub's `total`,
  `open_total` and each org's counters and adds nothing up but the subscriptions of "Needs a decision") – one tile per
  situation instead of the collective tile "No agent"
  (HOT-53, [ADR-387](../adr/387-tasks-the-system-books-as-completed.md) §3; the owner on 2026-12-01: „dann muss es
  auch im system so gebucht und angezeigt werden“):

  | Tile       | English               | Deutsch                   | Counter: records                                                                                                                                 |
  | ---------- | --------------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
  | `answer`   | Waiting for an answer | Wartet auf Antwort        | `open_answer`: `needs_decision/question`, `approval`                                                                                             |
  | `person`   | With a person         | Bei einer Person          | `open_person`: `needs_decision/assigned` (the entry names the person: "Waiting for Ada" / "Wartet auf Ada")                                      |
  | `merge`    | Waiting for the merge | Wartet auf Merge          | `open_merge`: `needs_decision/merge` (the entry names its pull requests, `PullLine`)                                                             |
  | `decision` | Needs a decision      | Braucht eine Entscheidung | `open_decision`: every other `needs_decision` (a connection, credit, a computer, model quota) and the user's subscriptions that need their owner |
  | `stuck`    | Stuck                 | Steckt fest               | `open_stuck`: `blocked` except `quota_wait` (what somebody must push; its restart is HOT-51's); cards "Failed"                                   |
  | `paused`   | Paused                | Pausiert                  | `open_paused`: `blocked/quota_wait` – waits for model quota and continues by itself; cards "Paused"                                              |
  | `result`   | Result ready          | Ergebnis liegt vor        | `open_result`: `done` without `done/closed` and `done/unstarted` – the agent ended its turn and nobody booked the task done                      |
  | `todo`     | No agent started      | Kein Agent gestartet      | `open_todo`: `done/unstarted` – nobody started an agent on the task (a captured task); cards "No agent started"                                  |
  | `working`  | Running               | Läuft                     | `open_working`: `working`                                                                                                                        |

  Every task that is not closed counts in exactly one of them; their sum, the hub's `open_total`, is shown as "n
  open" (the same numbers as
  the task dashboard, §5.1a, and `task overview`). Beside them, apart and not part of the sum, "Finished today"
  (`closed_since`, `since` = local midnight: the tasks closed today, by a person, by the system after their pull
  requests ended, or by their agent). There is no second set of counters on the page. The head links the task
  dashboard (§5.1a).

- **A tile is a switch**: right below the tiles the list of exactly its tasks of the shown organization
  (`?show=answer|person|merge|decision|stuck|result|todo|working|done`; "Waiting for an answer" while the address names
  none, the former `no_agent` opens "Stuck" and `waiting` "Waiting for an answer", so what needs a person comes first): the lists `…/attention?situation=<tile>` and, for "Finished today",
  `…/attention?situation=closed` with `since` = local midnight (with the link to the default workgroup's task list). Every other organization with tasks in
  the chosen tile is named with its number (the hub's count of that organization) as a link to the same tile there.
  The numbers are loaded again after every batch of the shown organization's live frames (at most once a second),
  after a reconnect and every 30 s for the other organizations. The navigation entry Home (sidebar,
  navigation row, phone bottom bar) carries the count of decisions on the user's own tasks
  (`needs_decision_mine`) as a badge.
- **My subscriptions** (KOR-68, [ADR-091](../adr/091-subscriptions-at-a-glance.md), rule E-30): below the composer the
  link "Go to your AI subscriptions" to the page `/subscriptions`, the one place of the subscriptions in the app
  ([E-61](../KONZEPT.md#e-61), [ADR-642](../adr/642-every-view-in-one-place.md); until then a card here repeated its
  first two levels).
  **A calm page with its full list** ([ADR-796](../adr/796-calm-pages.md), §12.3c). The navigation entry and the
  heading have one name, "My subscriptions" ("Meine Abos"; the entry said "Overview" before). The landing page
  `/subscriptions` opens with six figures, each the hub's except the fourth: subscriptions, usable now ("12 of 40",
  the total of "DFX Workspace"), its "net free", action needed (the subscriptions that ask their owner for a login or
  a check, as the line of a category counts them), the next release, and how many are only to look at. Directly
  below the figures, open without a click or a parameter, the two charts described below with their range switch
  (the visible label "Time range") and the switch "Preview" in one row above both, one below the other in the full
  width and on one time axis (owner, 2026-12-11, ADR-796 §8 point 6), on a phone with a sparkline per line, as before. The owner,
  2026-12-11, on the page as it was (charts closed below the list): „Die Diagramme sind ja das Spannende. Die müssen nach oben. Die will ich
  sehen. Und irgendwelche Listen, die kannst du verstecken." Below the charts, only when there are some, the
  subscriptions that ask their owner for a login or a check – the ones the figure "Action needed" counts
  (`asksOwner`), a record with its button "Log in now" or "Check now", an unreadable token file of the operator
  without one, as the operator replaces it on the device – the first three in the hub's order, under "Waiting
  for your login or check", so the action is not hunted for; further ones are in the closed list, and so is a further
  subscription that holds no token yet, with its "Log in now". The page may exceed C2 (ADR-796 §8 point 6); to keep it
  short (ADR-796 §8 point 5) the table "When free again – without further use" below the course is
  folded behind its line, and the switch "Fable" stands in the head of the page, on the row of "Who used how much".
  Then the list itself, closed behind one line "Show subscriptions (n)" ("Show the other
  subscriptions (n)" below the ones that need an action; each row is shown once), the way to the full list and
  "Add subscription" beside it on the same row, its open state in the address (`?list=1`); opened, at
  most ten subscriptions, the least free first (the hub's order `least_free`), one line each: the name (another owner's
  subscription by its owner or "Shared subscription", its ID behind the copy control), one word about its use
  ("usable", "not usable", "view only", "not verifiable", what it needs, "no data", "not measured yet"), the share
  left as a bar with "net 23.5% free" and the time to its reset or until it is usable again; a subscription that asks
  for a login or a check, or holds no token, has that one action as a button, and the login opens on the page.
  "Show all {n}" – or, for ten subscriptions and fewer, the link "Show the categories, their totals and the details
  of every subscription" –, in sight whether the list is closed or open, leads to the full list `/subscriptions/all`
  (unchanged), which keeps everything described below: the
  two categories, the three levels, every (i), the order ("Sort by", in the address, `?sort=`; until ADR-796 "Sorted
  by") and the facts of the third level. It stands in the shell of every full list (`FullListPage` with a body of
  its own, §12.3c: way back, heading, the marker of a full list) and has a search over the names of the subscriptions
  (`#q=`): the search narrows the lines of the subscriptions on the second level and holds the levels open, so what
  it finds is seen without a click on each; the totals of the first level and every (i) stay the hub's figures of all
  their subscriptions. "Fable" is on both pages and in the address (`?fable=1`); the links between them keep it. The
  parameter `?charts=1` that opened the charts from 2026-12-08 to 2026-12-11 is no longer read: the charts are always
  open, so an older link with it shows the page as it is, and nothing replaces it; what can be closed now is the list,
  with `?list=1`. `?login=<id>` opens a login on either page. Every percentage follows the locale
  ("23,5 %" in German).
  The pages show every subscription of the user, measured centrally, showing everywhere what is
  LEFT ("82% free": 100 % less the used share, at least 0 %, a window whose reset has passed free again – the hub's
  figures of `GET /v1/me/subscriptions/summary`, ADR-091 §3e; "Model access and quotas" shows the hub's
  `free_percent` of each token file the same way – nothing is computed in the browser, owner rule 2026-12-10) – in
  three levels
  (ADR-091 §3, 2026-11-30: "ganz oben total nutzbar, zum beispiel 10 Abos, netto 30% noch frei / dann klick ich drauf
  und ich sehe die info pro abo / dann klick ich drauf und ich sehe die details mit 5h und 7d aufschlüsselung"):
  1. per category (below) ONE line, and per provider inside a category with several: how many subscriptions ("10 subscriptions", "1 subscription"), "net 30% free" with a bar –
     the mean of the one figure of each usable or not usable subscription (a subscription only to look at – use
     "measure only" – is not counted; never the product of window totals: 5 h 100 % × week 0 % and 5 h 0 % × week 100 %
     total 0 %); unreadable subscriptions are left out, and those that need their owner are named with their number
     ("action needed: 1") –, "usable now: X
     of N" and, when one waits for a known one, the next release ("next release 14:05 (in 1 hr 30 min)"; the time to it in
     the wording of every calm page, `untilLabel` of `core/calm/time.ts`, the one the landing page's time label uses:
     the two largest units by locale, "in 3 days", "in 1 Std. 30 Min.", "now" once it is reached). A
     subscription only to look at (the hub's category `view`: no own sessions, no pool, no organization) counts in
     none of these: not in the net free, not in X or N, not among the unreadable ones, not in the next release; they
     stand in the category "View only", which shows no "usable now". A subscription whose record
     does not verify (`unverifiable`, ADR-082 §9.14) counts in none of these either – it has no hub state and no need
     in the browser – and the line names them apart ("1 not verifiable"); one the browser only cannot load now (the hub
     or the own keys do not answer, or a log is missing) keeps its reading and the hub's need but counts as usable nowhere (ADR-091 §1). This line is the ONE count of
     the subscriptions on the platform (ADR-091 §3b): the counter "Subscriptions: n available · m used up" that stood
     right above it counted only the own subscription and the token files (`summary` of `GET /v1/orgs/{org}/quotas`)
     and is gone, with that `summary`;
  2. a click opens the list of its subscriptions, per subscription ONE line: its name (and address), "usable" or "not
     usable", when it is usable again (not usable: the hub's release) or its tightest counted window resets (usable),
     as time of day and the time to it ("in 1 hr 30 min"), a bar and "net x% free" – the product of the shares left of the counted windows
     (5 hours × week; a week per model does not count, ADR-081 §2; 50 % × 50 % = 25 %), 0 % while it is not usable. A
     subscription only to look at shows, in place of "usable" or "not usable", what is left and when it resets ("resets 14:05 (in 1 hr 30 min)"), and is never marked red. One that does not verify is named
     "Subscription (not verifiable)" (never its sealed name), with "not verifiable (code)", that it is never usable and
     offered to no session, and the error catalog's text of the code (§2.5);
  3. a click on a subscription opens its details: the counted windows one by one (5 hours and week; a token file its
     binding one), each with share left, a thinner bar and its reset as time of day and the time to it, and the source
     and age of its reading.
     The clicks replace the former switch "detailed"; there are no totals per window. Whether an account is usable and
     the release of an exhausted one ("usable again 14:05 (in 1 hr 30 min)") are the hub's, by
     the rule of ADR-081 §6 (`state` of `GET /v1/me/subscriptions`, the state and `until` of a token file); "usable
     now" and the next release count them as that summary does (ADR-091 §3), without the subscriptions only to look at.
     Amber at 30 % left or less, red at 10 % or
     less, a reading older than 60 minutes marked old. Data: `GET /v1/me/subscriptions` and every record opened in the
     browser (name, note, address, logged in or not, use; ADR-090), and every figure from the hub's `GET
/v1/me/subscriptions/summary` (ADR-091 §3e, 2026-12-04: the page computes none; the query names the records that do
     not verify or could not be loaded and the keys of the sealed names): for the platform role `operator` also the
     token-file subscriptions of the granted organizations (a token file named like an own record, ignoring case, is not
     listed again – the record's row stays, with the file's reading when it has none), and the subscriptions of other owners the user's sessions may use
     (`shared`, ADR-703: the operator's pool, an organization's share), one shared with an organization named
     "Subscription of <owner>" with the owner's member name of that organization (ADR-754, `owner_id`), one of the pool
     by a sentence ("Shared subscription"), each with its ID behind the copy control beside the name (`NameWithId`,
     ADR-796 C9: until then a small second line, ADR-073 `NoName`; the (i) texts name it by the sentence as well, the
     (i) of a total with a copy control per shared subscription; the accessible name of its bars keeps the ID, so a
     screen reader tells several apart), counted once in
     the totals of "DFX Workspace" and listed apart below the own ones under "Used by your tasks, owned by others",
     grouped by the organization they are usable through ("Shared with the organization <name>", the first organization
     their use names, by organization ID) and the operator's pool last, without any action that changes them, their
     third level with a link to "Who used how much",
     the one place of the user's own use of them and the user's sessions with their tasks (rule E-61) (every one, never
     cut, ADR-788 §2 l: each group a windowed list, `subscriptions.shared`, §12.4); refreshed every minute. Every account names the source of its
     reading (device or token file); a closed provider line one of whose counted headline readings is older than 60
     minutes is marked old. "Add subscription" leads to the page "Manage subscriptions" (`/subscriptions/manage`), the one
     place of its forms (ADR-642). The page has the switch "Fable only (5h, week and week of Fable)" at the top (off by
     default; ADR-091 §3a: off, no Fable information anywhere – the week of Fable is left out – and everything counted on
     5 hours × week; on, every figure on all three levels computed only on what is left for Fable: per subscription
     5 hours × the fuller of the week and the week of Fable (Fable use counts in all three, the week of Fable is a cap
     inside the week; corrected 2026-12-02, so the Fable figure is never freer than the general one), usable or not and
     when by the hub's `fable_state` – a used-up 5 hours, week or week of Fable blocks Fable –, the third level showing the
     5 hours, the week and the week of Fable, the (i) naming which of the two weeks is multiplied) and the control "Sort by" ("Sortieren nach"; 2026-12-04 as "Sorted by", the shared control of a full list since ADR-796; sorting only: "alphabetical" – the default,
     the own subscription first, then by name –, "least free" – by the net free figure, none last – and "usable again" –
     usable now first, then the soonest usable again; the two orders by a figure are the hub's `orders`).
     The page shows every subscription once (§12.3b, 2026-12-02), in two categories by its use alone – "DFX Workspace"
     (own sessions, the pool or organizations) and "View only" (the hub's category `view`, "Nur Ansicht") –, each with
     its own first level: its count, its "net x% free" (a subscription only to look at never counts in that of DFX Workspace nor in
     "usable now"; that of "View only" is the mean of its own figures, without "usable now"), "action needed", the next
     release and the old mark; a category with one provider names it in its line and lists its subscriptions directly,
     one with several lists a provider line each. The third level of the page adds what the former table showed and the
     levels did not: status (where the line does not say it), note, use, listed (record or token file), plan and changed
     (time of the record), and the way to the page "Manage subscriptions" where a subscription is renamed, noted, its use
     set, logged out and removed; "Log in now" for a further subscription that is not logged in stands in its line. The table
     is gone. Every "net x% free" and every "x% free" of a window has an (i) (a button named "How … is computed", a
     sheet of §12.1/§12.3): a subscription's figure as the product of its counted windows with the numbers
     (`factors`), the windows that do not count, or the hub's used-up state with its release; a window's share as 100 %
     less the used share (free again after its reset); a total as the mean of the figures it counts, with each figure,
     the sum, the count and the subscriptions left out and why (the hub's `factors` and the `subscriptions` of each
     total, with their parts and why one is left out). The lines open and close with a button
     (`aria-expanded`). A subscription whose record does not verify (`unverifiable`, ADR-082 §9.14) has no use, so
     it is listed in "DFX Workspace" as "Subscription (not verifiable)" with its code, why and the error catalog's text
     (§2.5), and counts in none of its figures (named apart, "1 not verifiable"; its (i) names it among the ones left
     out). The page and its texts load lazily.
     **"Net free" over time** (SUB-HISTORY, SUB-SUMMARY, ADR-091 §3c, 2026-12-02; open at the top of the landing page,
     directly below its figures, since the owner's decision of 2026-12-11 – from ADR-796 until then below the list and
     closed until asked for, at the very top of the page before), a line chart of the course of "net x% free" (`FreeChart`): one line per category and provider – the
     total its line in the category shows ("DFX Workspace · Claude", "View only · Claude") –, y the share left (0–100 %),
     x the time, the range switch (1 h, 5 h, 24 h, 7, 30, 90 days), legend and tooltip (uPlot), a
     sparkline per line on a phone and the accessible data table (§9.1); it follows "Fable". Every point is the hub's
     (`history` of `GET /v1/me/subscriptions/summary` with the range's span, ADR-091 §3e), at the step's end – now for
     the step that holds now, so its point is the total the categories show; a record used up until a release that has
     passed by then is usable again –; a step in which no subscription of a line was measured in the step or at most 30
     minutes before its end (now for the current step) is a gap, and so is a step that starts after the hub's now. Read
     when shown, when
     the range changes and every minute; only the user reads it.
     **Token use per hour** (SUB-HOURS, 2026-12-07: "ein Diagramm mit dem Tokenverbrauch pro Stunde als Balken"): directly
     below the course of "net free", on its time axis and with its line "now", a bar chart (`HoursChart`): one bar per hour of the range of that chart's switch –
     from the start of the hour that holds now minus the range up to now, so 24 h has 25 bars –, its height the tokens of
     that hour as the hub sums them (`GET /v1/me/subscriptions/usage/hours`; the browser sums nothing), an hour without
     use an empty slot. Since 2026-12-10 ([ADR-896](../adr/896-workspace-members-see-the-use-of-the-workspace.md), the
     owner: "alle workspace mitglieder müssen alles aus diesem workspace sehen") the bar counts the total use of the
     subscriptions the page lists – every use of the user's own ones and every use of the workspace's (another owner's
     the user's sessions may use through the user's organizations) by the sessions of those organizations – and is split
     into one stacked part per line of the course: "DFX Workspace · Claude", "View only · Claude", in the course's
     colours and order, named so in the legend, the tooltip and the data table (one column per line); the user's own use
     of subscriptions the page does not list is a last part of its own, "Other subscriptions (your use)". The note behind
     the (i) beside the title (`subscriptions.hours.note`) says so; a token file of a platform device adds nothing (no rows of use). The
     hours are those of the viewer's clock (they begin at the minute of
     the zone's offset, read at now); a day on which the clock is set back has 25 bars, one on which it is set forward 23,
     and the hour of the change and the one after it name the zone's offset in their label. The chart of §9.1 in its bar
     form: short numbers on the value axis ("2B"), the tooltip with the hour (its start with the date, and its
     end) and the exact value of each line under the mouse, and on the keyboard – the chart takes the focus, the arrow
     keys, Page Up and Page Down (a day), Home and End choose a bar, its tooltip shows and is read out (a live region) –, a
     sparkline of stacked bars on a phone and the data table with the hours and the exact value of each line, newest
     first (at most 360 rows, §9.1: for 30 and
     90 days it shows the newest 360 hours and says so; the older ones are on the chart under the mouse and the
     keyboard). Loading, failure with reload and the empty state ("No data", for a range without any use) as the course
     shows them. Read when shown, when the range changes and every minute; only the user
     reads it. A person whose page lists no subscription (none of their own, none of another owner their sessions may
     use, no token file) has no course: the chart is shown alone, with the range switch of its own, and counts that
     person's use of other people's subscriptions (`subscriptions.hours.note.own`).
     **Never "not readable"** (SUB-NEED, 2026-12-01: ""nicht lesbar" darf es nicht geben"): a subscription that cannot
     be measured, or soon will not be, shows on the page what is to be done, with its button
     and since when (`NeedLine`) – "Login needed – log in now · for 13 h", "Check needed – pass the check now", or "Login
     being renewed" while the platform logs it in by itself (no button) – and below why (the cause and what stops the
     platform; the hub's `need` of `GET /v1/me/subscriptions`; an unreadable reading without one, from an older hub, asks
     for a login); the provider line counts them ("action needed: 2") instead of "n not readable", and such a line is
     never marked old. The button opens the login on the page: automatic for a subscription with its own mailbox, so the
     provider's check for humans is shown right there (`HumanCheck`), else link and code; the own subscription's login is
     in its credentials on the page "Model access" (§8.2, `/subscriptions/access#settings-credentials`). `?login=<id>` opens a login at once (one click from "Needs a decision" or from the
     notification `subscription.attention`, §6.2); every login starts a new check when the provider's one ran out. The
     subscriptions that ask for a login or a check stand at the top of the list of the tile "Needs a decision" on the
     home page (§4.0; the longest waiting first, counted in the number of that tile but not in the sum of the open tasks,
     they are no task) as long as the hub names the need; a `subscription.attention`
     notification arriving live (the stream is opened with `account=1`) loads them again at once. The page is the
     overview of the category "AI subscriptions" ("KI-Abos", ADR-642) with its pages "Who used how much", "Manage
     subscriptions" and "Model access" (`screens/subscriptions/nav.ts`): for every signed-in user one item of the main
     navigation right below Orchestrator, on phones under "More", current on each of its pages, which are its
     sub-navigation (§12.1).
     **Preview** (ADR-091 §3d, 2026-12-02, "now" in the middle since 2026-12-04): the chart "Net free over time" at the
     top of the page (ADR-091 §3c) has beside the range switch, in the one row above both charts, the switch "Preview" ("Vorschau", until 2026-12-07
     "Preview as long as the range"), on by default. On, the time axis is exactly `[now − R, now + R]` for the chosen range
     R – the course of the last R left of a line "now" in the middle, reaching the left end (the page reads one step
     more, the one that holds `now − R`), the preview over the next R right of it (also beyond 7 days for 30 and 90
     days), "now" the hub's time of each read and ticks that never overlap –, on a light background with the caption
     "Preview · without further use": each line dashed and as steps (one step at each reset of a counted window and each
     release of an exhausted subscription), a dot where it reaches 100 % – the page's own total at each later
     time if nothing more is used, following "Fable" and the categories as the list does; its value at "now" is the
     figure the list shows. One sentence behind the (i) beside its title explains it; below the chart, per line, when it reaches 50 %,
     75 % and 100 % free within the next 7 days, whatever the range ("from 14:05 (in 1 hr 30 min)" as a release is
     written, "already now", "not within 7 days"). The legend names every line once, without values; the tooltip and the data table mark the foreseen values
     ("· preview", now "· now"); a phone's sparkline draws the preview the same way, labelled with each line's value at
     "now" (the figure the list shows) and the caption. Off, the chart is the course alone, "now" at its right end.
     Computed by the hub (`ahead` – the chart's preview, asked for with `ahead=R` – and `preview` – the milestones' 7 days
     – of `GET /v1/me/subscriptions/summary`, ADR-091 §3e); the agent tool's `subscriptions history --preview` and
     `subscriptions summary` give the same rule over the 7 days of the milestones.
- **Who used how much** (KOR-75, [ADR-103](../adr/103-subscription-usage-per-person.md); a calm page since
  [ADR-796](../adr/796-calm-pages.md), §12.3c): the page `/subscriptions/usage` of the category "AI subscriptions"
  (2026-12-02: the section below the categories made the page `/subscriptions` too long), one name everywhere – the
  navigation entry, the heading and the links say "Who used how much" ("Wer hat wie viel genutzt") –, linked below
  the heading of "My subscriptions" and from level 3 of each subscription of another owner (ADR-703, rule E-61); a
  link "Back to My subscriptions" leads back. The same rule as the page: the unlocked user, the overview once the
  user's subscriptions are read. Only these pages read the overview (`GET /v1/me/subscriptions/usage`, refreshed every
  minute), and only while one is open; "My subscriptions" itself reads only the hourly sums of its bar chart
  (SUB-HOURS, `GET /v1/me/subscriptions/usage/hours`). They load lazily. The period is the running 5-hour window, the
  running week or a span of days the user chooses (at most 92; an invalid span is refused before any request); it
  stands in the address (`?period=week`, a chosen span as `&from=&to=`, nothing for the 5-hour window) and the links
  between the pages keep it.
  - **The landing page: one row per person** (the owner's decision of 2026-12-11, verbatim: "diese darstellung macht
    überhaupt keinen sinn, ich will wissen welcher mitarbeiter wieviel kontigent verbraucht hat, von welchem abo er es
    verbraucht hat ist absolutes detail"; before, it listed one row per subscription). It opens with the period switch
    and three figures of the hub's `people_total` and `people` (rule E-58): people with use, consumed in total (in
    percent of one subscription's quota; for a chosen span the tokens in total) and who consumed most (the first
    person of the hub's order). One sentence below explains the unit: the consumption in **percent of one
    subscription's quota** – 100 % is one subscription's full window –, estimated by the hub as the sum over the
    subscriptions of the person's share of the tokens times the measured use of that subscription's window
    (`quota_percent`, ADR-103 §7); the bar is the person's share of everything consumed (`quota_share`). For a chosen
    span the provider measures no quota: the sentence says the people are ordered by tokens and the bar is the share of
    all tokens. Then the ten people who consumed most, in the hub's order, one row each (`subusage.people.person`): the
    name (oneself "you", a colleague by the member names of the user's organizations, an agent as its own row "Agent
    of …"), the bar with its value as text (`role="meter"`, its percentage beside it), "≈ 60 % of one subscription"
    (a dash without a measured window), and quieter the tokens and sessions. Which subscriptions the person used is
    the detail: closed until asked for (an inline disclosure "Subscriptions n"), then each subscription by its name as
    the pages name it (an own one as in the list; a further one of another owner "Shared subscription", never its
    owner – ADR-703 §6, ADR-754 §9 –; another person's own one "Subscription of <name>") with the person's estimated
    share of its quota and of its tokens, leading to its page. "Show all {n}" leads to the full list of the people; the
    view per subscription is one secondary link ("Show by subscription", `/subscriptions/usage/all`), and so are the
    unused subscriptions (that list filtered by them). Every figure is the hub's; the page computes none (owner rule of
    2026-12-10).
  - **The full list of the people** `/subscriptions/usage/people` (`FullListPage`, list `subscriptions.usage.persons`):
    every person as the same row, the hub's order (most consumed) first, with a search by name and the orders most
    consumed, most tokens and name.
  - **The view per subscription** `/subscriptions/usage/all` (`FullListPage`, list `subscriptions.usage`), reached only
    through the secondary link: every subscription of the answer, one row each – the name (one of another owner
    outside the user's workspace marked "your use only"; one of the workspace, `workspace` of the hub, shows everybody
    of its organizations, ADR-896), the used share of the measured window as a bar ("no measurement of this window"
    without a reading; coloured as the share left is on "My subscriptions", no level of its own, rule E-58), the time
    to its reset and the three people who used most of it with their share of the tokens, the others as "+n" –, the
    fullest first, with a search (names of subscriptions and people), the orders fullest, most tokens and name, and
    the filters use (in use, unused) and owner (my subscriptions, other people's: the hub's `own`); a row leads to the
    page of its subscription.
  - **One subscription** `/subscriptions/usage/:subscription` (list `subscriptions.usage.people`): the span, the
    measured use as a bar with the time of the reading and of the reset, that another person's subscription outside
    the workspace shows the user's own use only and that one of the workspace shows the use of every member of the
    user's organizations (`subusage.workspace`, ADR-896), the total of an own or a workspace subscription used by
    several people (tokens, the measured use as its
    share of the quota), and the people who used it, the largest share of the tokens first (search by name, order by
    share or name): person, tokens in total, the share of the tokens as a bar and "share of the quota (estimated)"
    (`≈ 30 %`, a dash without a measurement). Only on request, each behind its disclosure: the tokens by kind (input,
    output, cache read, cache write, total) with the number of sessions, of a person and of the total; and the
    person's sessions on the subscription (`subusage.session`, ADR-103 §5; list `subscriptions.usage.sessions`, ten at
    first, the rest by the list's own control, a line says when the hub listed only the latest 500): the task's title
    where the user reads its workgroup (the titles selected and loaded once for the opened list; "a task you do not
    read", "task no longer known" otherwise) with the session's ID behind the copy control, the last use (relative,
    the exact time on demand) and the first, the four token counts, the total and the requests.
  - On all four, closed until asked for (`?explain=1`): that the share is an estimate (the provider measures per
    subscription only) or, for a chosen span, that the provider measures no quota for it; that "tokens in total" is
    the sum of the four kinds and mostly "cache read"; why a subscription has no measurement; and the command of the
    agent tool that lists the same figures. No ID is visible anywhere, nothing scrolls sideways, percentages follow
    the locale.
  - Below the landing page's list, what the usage through DFX access is, with the link to the page "Credit and usage"
    of the active organization (`/o/:org/billing`), its one place, where it is shown per person (ADR-083 §2, ADR-642).
- **The list of a tile**: "Needs a decision" longest waiting first, the others newest first. It is a windowed list
  paged by the hub (50 per page; at most 50 entries in the DOM, moved by 25, the window of the chat bundling, §5.2);
  an empty list shows one short line. It carries no number of its own: the tile does. The tile counts every
  organization, the list only the shown one; where the two differ, the line right below the list's heading names the
  split (`tileSplit`, the shown organization's count and the hub's `total` of `GET /v1/me/attention/summary`: "55
  here, 2 in other organizations – 57 together, as in the tile" / "55 hier, 2 in anderen
  Organizations – zusammen 57 wie in der Kachel"); where they are equal there is no such line (2026-12-01: tile 57,
  list 55, two tasks in the private organization).
- **Entry** (the row building block `TaskItem` of the task lists, §5.1/§5.1a, extended by an attention line):
  title (opened in the browser), workgroup, responsible person (the signed owner), the card's one state (below), last
  activity and running time; "Running" also shows the number of active subagents. Expanding an entry loads its session
  tree (`GET /v1/tasks/{task}`): main agent, subagents indented below the agent they report to, each with its state (at
  most 100 shown, the rest counted).
- **One state per card** (2026-12-01: „es steht "niemand arbeitet daran" und gleichzeitig "in Arbeit" ???“): an
  entry, and a main agent of "By person" (§4.0a), shows exactly one state of its agent, in one vocabulary. The hub
  derives the word from the task's attention record (`agent_state` of the `attention_row`,
  `agent_hub.attention.derive.AGENT_STATES`; 03-api.md §4.6.0, contracts/changes/ATTENTION-STATE.md) – never from the
  ticket status of ADR-107 – and the client shows it in its words (`core/attention/agent-state.ts`) and derives none.
  The entry shows neither the ticket status, nor the task's state badge, nor "Main agent: …".

  | State      | English                         | Deutsch                              | When (the hub's record)                                                                                                         |
  | ---------- | ------------------------------- | ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------- |
  | `working`  | Agent is working                | Agent arbeitet                       | `working/working`, `working/operation`, `working/subagents`, `working/github_wait`, `working/model_retry`                       |
  | `result`   | Result ready – waiting for you  | Ergebnis liegt vor – wartet auf dich | `done/idle`                                                                                                                     |
  | `question` | Question for you                | Frage an dich                        | every `needs_decision` record except `assigned` and `merge`                                                                     |
  | `merge`    | Waiting for the merge           | Wartet auf Merge                     | `needs_decision/merge`: the task's own pull request waits for its merge (HOT-53)                                                |
  | `assigned` | Waiting for the assigned person | Wartet auf die zugewiesene Person    | `needs_decision/assigned`; with the person's name where the directory knows it: "Waiting for Ada" / "Wartet auf Ada" (HOT-53)   |
  | `starting` | Starting                        | Startet                              | `working/queued`, `working/starting`                                                                                            |
  | `failed`   | Failed                          | Fehlgeschlagen                       | every `blocked` record except `quota_wait`                                                                                      |
  | `paused`   | Paused                          | Pausiert                             | `blocked/quota_wait` (waiting for model quota, continues by itself; a stored `working/quota_wait` of before 2026-12-01 as well) |
  | `closed`   | Closed                          | Abgeschlossen                        | `done/closed`                                                                                                                   |
  | `none`     | No agent started                | Kein Agent gestartet                 | `done/unstarted`: a task without a main session (E-41, HOT-53)                                                                  |

  Without a record (the hub derives one for every task; until its backfill reached a task) no state word is shown.
  Beside the word, after " · ", the reason in plain words (ADR-076 §1 table, `quota_wait` / `quota_choice` with
  their time; the words of the states themselves are this table's) only where it says more than the word ("Failed ·
  The computer is not reachable", "Question for you · The agent asks for your approval"); `question`, `assigned`,
  `idle`, `closed`, `working`, `starting` and an unknown reason add nothing. The line after it follows the state word
  (the hub's `since_kind`), never the tile the card stands in: "Running for 5 min" (`working`), "Starting for …", "Waiting for …" (`question`,
  `assigned`), "Failed for …" (`failed`), "Paused for …", "Finished 14:05" (`result`, `closed`), "Captured 14:05"
  (`none`); the subagents only while the agent works. Each tile of the start page holds the tasks of one situation
  (HOT-53, the table above), and its words are those of its cards: "Stuck" holds the cards "Failed", "Paused" the cards
  "Paused", "No agent started" the cards "No agent started", "Waiting for the merge" the cards "Waiting for the merge",
  "Result ready" the cards "Result ready – waiting for you"; "Running" holds "Agent is working" and "Starting",
  "Waiting for an answer" and "Needs a decision" the cards "Question for you" (with the reason beside it), "With a
  person" the cards "Waiting for …". A card belongs to a tile's list by the `situation` the hub names on its record, to
  "No agent" by its `overview`, and to "Waiting for me" by the person it `waits_for`; the client derives none of them.

- **The same word everywhere**: the head of a task and its tab "Details" (§5.2b) show the same line as the card
  ("Result ready – waiting for you", never "Ready"). The rows of the task lists (§5.1, §5.1a) show the hub's situation
  word with its status mark instead (§5.1a "Status mark"): every row of `GET /v1/workgroups/{wg}/tasks` carries its
  record (`attention`), which live `attention` frames keep current. The ticket status of ADR-107 is a
  person's bookkeeping and always carries its name: "Ticket: Begun" in a row, "Ticket status" in the fields of a task.
- **Act without opening the task** (the next step, never only an explanation, E-05; which step a record offers is the
  hub's `next_action`, and a waiting task's step in the countdown panel §4.4 the row's `waiting_action`): `question` shows the agent's
  question (the sealed `operation.params` opened in the browser) with an answer field (sends a follow-up prompt);
  `approval` shows the question with "Approve" / "Decline" and an optional comment (a prompt starting with
  `Approved.` / `Declined.`, ADR-076 §8); `connection_missing` starts the GitHub connection (§8.1);
  `device_missing` leads admins to assigning a computer (§7.3), others see who can do it; `model_access_missing`
  opens the model settings (§8.2); `credit_empty` says that DFX sets the balance and offers "Continue";
  `session_failed`, `guest_error`, `device_unreachable`, `no_capacity` offer "Try again" (a follow-up prompt starts a
  new main session); `device_failed` ("Interrupted – the computer failed" / "Unterbrochen – der Rechner ist
  ausgefallen", `blocked`, ADR-087) offers "Choose a computer automatically" (`PUT /v1/tasks/{task}/placement` with
  nulls) only for a task pinned to the failed computer, otherwise nothing (the task moves by itself); `quota_choice` ("Your subscription is used up until 14:05 – continue with DFX access?") offers
  "Continue with DFX access" (`POST /v1/tasks/{task}/model-consent`) and, to the task's owner only, "Always" (the
  setting `fallback.own_to_dfx` of §8.2), with the note that DFX access is charged and that the task otherwise
  continues by itself; `quota_wait` (category `blocked`: counted under "No agent", never "Running") names the time ("Waiting for model
  quota – continues at 14:05") and needs nobody (ADR-081 §5); `github_wait` (category `working`, HOT-52: an operation
  waits for the GitHub account's quota) names its time the same way ("Waiting for GitHub quota – continues at 00:34")
  and needs nobody; `model_retry` (category `working`, FIX-02 amendment 2026-12-11: the platform continues by itself
  a turn a model rate limit, an overload or a server error ended) names its time the same way ("Model provider busy –
  continues by itself at 00:34") and needs nobody; every entry offers "Open task". Users without write access see the entry without controls.
- **New task**: the composer of §4.1 follows the overview in a compact form (context line with the workgroup selector
  and the prompt field), so a new task is always one step away; its suggestion chips are shown while the
  organization's counters count no open task and none finished today, otherwise behind "Suggestions". Users without
  write access see a short note instead.
- Live: stream frames `attention` update the entry and the tiles (batched, counters refetched at most once per
  second); works fully on a phone (single column, controls
  ≥ 44 px).

### 4.0a Main agents, their people and their names (KOR-52, [ADR-095](../adr/095-main-agents-with-names.md))

- **Name and handle.** A main agent is shown as `<name> #<number>` (`task_row.number`); the name is the newest
  verified `task.agent_name` of the task, else the automatic name derived from the title
  (`contracts/tasks/agent-name.json`, `web/src/core/agents/name.ts`); an unverifiable newest name is shown as such.
  A subagent is `Subagent #<number>.<agent_path>` "of `<name> #<number>`" with its purpose where the browser can
  open the sealed `operation.params` of its `subagent.request`.
- **Where.** Every situation-view entry and task-list row shows the name and handle next to the title; the task page
  header shows them with "Rename" for writers of the workgroup (a field with the current name, "Save", "Automatic
  name"; sends a sealed `task.agent_name`, `{name: null}` for the automatic name); the agent tree (§4.0, task tab
  "Sessions" §5.3) shows handles, purposes, states, the GitHub identity of a child that acts with another one and
  "triggered by".
- **By person.** The one overview of §4.0 has the switch "By situation | By person" (`?by=person`; one control, no
  new navigation entry; a tile returns to "By situation"). By person: the tiles stay; below them, instead of the list
  of a tile, one row per person (`GET /v1/orgs/{org}/people/agents`,
  paged by 50, windowed): the person's name (the signed directory; unknown → "Unknown person"), main agents, waiting
  for a decision, stuck, running, active subagents – the user's own row first ("You"), the others of the loaded pages
  sorted by name. Opening a row lists the person's open main agents (`GET /v1/orgs/{org}/main-agents?owner=`, paged by
  50, at most 50 in the DOM): name and handle, title, workgroup, the card's one state (§4.0), the GitHub identity
  (`IdentityName`: the account, a company account, "another person's account" or "Automatic"), the role (the task's
  rights profile, KOR-51), active/total subagents, "Rename" for writers, "Open task" and the agent tree on demand. Works on a phone (single column,
  controls ≥ 44 px).
- **Audit** (§9.2): an actor `main_agent` / `subagent` reads "Main agent `<name> #42` on behalf of `<person>`" /
  "Subagent `#42.1` of `<name> #42` on behalf of `<person>`" (`actors` of the response with the handles the hub
  computed, `handle` and `main_handle`, rule E-58; the name when the task's name is in the store, else the handle);
  the filter "On behalf of" (`on_behalf_of`).

### 4.0b "Prozesse optimieren" (KOR-53, [ADR-097](../adr/097-process-analysis.md))

The situation view and the workgroup view (§5.1) show the button "Prozesse optimieren" to a person who may write a
workgroup (there: this workgroup). It opens a dialog with the workgroup (default: the default workgroup in the
situation view – scope `org` –, the current one in the workgroup view – scope `wg`), the period (1, 7, 30 or 90 days,
preset 7) and, for scope `org`, the sentence "Der Bericht ist für alle Mitglieder der Workgroup <name> sichtbar." (the
analysis reads only that workgroup and the organization level, ADR-636) "Starten" sends the task through the ordinary send
sequence (§4.3) with the fixed title and prompt of `contracts/tasks/analysis.json` in the UI language and
`analysis {scope, since, until}`, then opens it. `peer_outdated` names the devices to update. A task whose row names
`no_pr_at` (ten minutes after its first change of a repository without a pull request, while it has none linked that
is open or merged; contracts/changes/DRAFT-PR.md) carries the red badge "kein PR" / "No PR" in the task lists and the
situation view once the list's clock reaches that time, with the time as tooltip. Analysis tasks carry the
badge "Analyse" in lists and on the task page; the task's profile (`analysis`) is shown without the change button
(with the sentence that an analysis only reads and a way to start an ordinary task). On every output of an analysis
task the chat offers "Übernehmen": the person chooses the workgroup's or the organization's whiteboard (only where
the person may write; the organization choice repeats the visibility sentence) and the text becomes a whiteboard
entry signed by the person (§6.1). The agent tool offers the same (`agent-platform optimize`, `optimize adopt`).

### 4.1 Entry

Right after the first login (and on `/o/:org` whenever the user has no task yet) the home screen shows the composer
with its suggestions open (at the top of the situation view, §4.0; with tasks the suggestions are behind
"Suggestions") with:

- **Context line:** organization (the invitation's org, else the private org) and workgroup selector preselected to
  the default workgroup; changing the workgroup lists only workgroups with `wg:write`.
- **Suggestions** (static, localized, clickable chips that fill the composer, never auto-send): "Research: …"
  (e.g. "Summarize the current state of …"), "GitHub pull request: …" (if GitHub is not connected the chip first
  offers "Connect GitHub", §8.1), "Explain this repository: …", "Write a short plan for …".
- Free-text prompt field (multi-line; send with button; `Ctrl/⌘+Enter` on desktop).
- **Device choice** (ADR-075 §6): a compact selector "Device: Automatic" listing the devices assigned to the chosen
  workgroup and, per device, "Any VM" and its live VMs with their sessions ("vm-1a2b3c4d · 3 of 16 sessions");
  preselected with the workgroup's default as the hub applies it (`effective_placement` of `GET /v1/workgroups/{wg}`;
  the client never checks a stored default itself, KONZEPT E-58). A device the person chose goes into
  `POST /v1/tasks` as `placement`; "Automatic" as `placement: "automatic"`, so a workgroup default does not apply (one
  request). A preselected default device the person left untouched sends no `placement`: the hub applies its default
  itself, also one on a device closed for new sessions since, which waits as offline (ADR-075 addendum 11) instead of
  the `409 placement_invalid` of a new choice. The stored default device picked explicitly goes into `placement` and
  is kept as well: on a closed device the task waits as offline instead of the `409`.
- **Model** ([ADR-641](../adr/641-choose-the-model-of-every-task.md) §7, `ui/composer/ModelChoice.tsx`): a select from
  the one list of the hub, `GET /v1/orgs/{org}/models` (`core/tasks/models.ts`; the client holds no list of models of
  its own). The first entry is "Default (settings)" / "Standard (Einstellungen)": no `model_id`, the person's default of
  §8.2. Then every model in the hub's order with its label, its retirement day ("retires 2027-02-15") and, when no
  access offers it now, its reason as the hub names it (`state`, `until` and `selectable` of the model; KONZEPT E-58): "quota used up until 14:05" (every access that serves it has used up a window that
  counts for it) stays selectable and a line below the select says that the task waits until then; "not with your setting
  “Model access”" (only an access the person's access preference does not use would offer it), "not with
  your settings for DFX access" (only a DFX access the person's fallback settings bar would offer it), "no access" (an
  access would offer it, the person has none) and "not offered" (no access offers it) are listed but cannot be chosen,
  because no access of the person could run it (the start would fail `model_access_unavailable`). Below them, as a
  group "Not offered by the provider" that cannot be chosen, the models the provider withholds with their reason ("only
  for organizations the provider verified", "retired"). A chosen model goes into `POST /v1/tasks` as `model_id`; a
  failed send repeats the same request only while the model is unchanged. While the list is not read (or a hub of an
  older release has none) the field is not shown and the task takes the default.

Every send creates a task (KONZEPT §2), even for a short knowledge question.

### 4.2 Title derivation (deterministic)

`title = first non-empty line of the prompt`, with all runs of Unicode whitespace collapsed to one space and trimmed;
if longer than 80 characters (counted in Unicode code points) it is cut to 79 code points + `…`. Implemented in
`core/tasks/title.ts`, vector-tested. The title is the body of the `task.meta` event; a session may later refine it
with `task.set_title` (shown as "renamed by session").

### 4.3 Send sequence

1. Ensure device (`03-api.md` §4.6.1 step 1): if the workgroup has no assigned device, the user is admin (in a private
   org the single member always is) and the org has platform access (ADR-026), assign the first platform candidate automatically (verify platform log, build
   `device_assign` + wraps of `WK`, `OK`, own `CK` batch). Shown as the first countdown step "Assigning execution
   device". If not allowed or no candidate the task is still created and waits (step 2; §4.4 shows the follow-up).
2. Encrypt `task.meta` and `prompt` (scope wg, `lh` = verified head), `POST /v1/tasks`.
3. Navigate to `/o/:org/t/:task?tab=terminal` immediately: the person started an agent, so the tab "Claude Code"
   (§5.2a) shows the prompt and the start (ADR-105 addendum "The plain link opens the task"; the plain link of the task
   opens "Details").

Files and images (ATT-01, ADR-109): the composer of the home screen, of the task list and of the chat takes files
by the button "Attach file" (several at once), by dropping them onto the composer and by pasting an image into the
prompt field. They are listed with name and size, can be removed and are checked at once (at most 10 per prompt,
1 byte to 32 MB each; a file that cannot be read says so). Sending first seals and uploads each file
(`04-crypto.md` §4.14: `PUT …/attachments/{object}/chunks/{index}`, then `POST …/commit`) and then seals the
prompt with their references in `attachments`; a failed send keeps the uploaded references, so a retry to the same
workgroup uploads nothing again and re-sends the identical prompt.

### 4.4 Countdown panel

- Starts at `min(estimate_ms, 10000)` from the `POST /v1/tasks` response, counting down in whole seconds (tenths
  below 3 s), rendered as large digits with a progress ring. **No spinner** anywhere in this panel.
- Below: **status step list** built from `session_transition` rows (SSE `session` frames, `GET /v1/sessions/{id}`):
  `requested`, `vm_assigning`, `vm_ready`, `sandbox_ready`, `agent_starting`, `prompt_delivering`, `working`, each
  with a check mark, the device-reported time and the elapsed time since task creation (hub clock offset from
  `hello.hub_time` is applied). The current step is highlighted.
- Countdown reaches 0 before `working`: the digits are replaced by **"Delayed"**, the current step and a live elapsed
  counter ("Starting the agent – 12.4 s"). The panel stays until `working` or `failed`.
- `estimate_ms` is null (`scheduling`): instead of digits the panel shows the real reason, with elapsed time, in
  two kinds (ADR-075 §7): **waiting for room** – `capacity_exhausted` ("All execution devices are full – the task
  starts by itself as soon as there is room"), `wg_vm_limit` ("The workgroup uses as many VMs as allowed – the task
  starts when one of them has room"); **waiting for a device** – `device_offline` ("The execution device is offline
  – the task starts as soon as it is back"), `no_device` ("No execution device is assigned to this workgroup" with
  the button "Assign a device" for admins, which assigns the first candidate as in §4.3 step 1, else "An admin of the
  organization can assign one"), `platform_access_required` ("This organization has no execution device yet – DFX
  has been notified"). A chosen device that is busy or offline says so with its name. **Interrupted**
  (category `interrupted`, ADR-087) – `device_failed` ("Interrupted: the device failed – the task continues once the
  device is back or another suitable device can take it over"); "Choose automatically" only while the task is
  pinned to the failed device.
- The task header and the sessions tab name device and VM of the running session ("on <device> · vm-…").
- `working` reached: panel collapses into a one-line summary "Ready in 4.2 s" (kept in the chat timeline).
- `failed`: error from the catalog (`state_reason`) and "Retry" (sends the same prompt as a follow-up, §5.2).

## 5. Tasks, chat, sessions, terminal

### 5.1 Task list (`/o/:org/w/:wg`)

Newest activity first (`GET /v1/workgroups/{wg}/tasks?order=activity`, KOR-32), with decrypted title, status mark
(the hub situation and mark of §5.1a; the ticket status beside it reads "Ticket: …"), owner display name, last activity; filter by
state. Composer at the top (same as §4.1) for users with `wg:write`. Task creation is possible in any workgroup with
write access.

**Volume (ADR-086 §1).** The rows are a windowed list (`tasks.list`; the home screen's recent tasks use the same list
with 5 rows and no paging): newest first, 100 rows at first, 50 more per "older" move, at most 200 rows rendered;
"Load more" (`next_before`, 50 per page) appears only when the window reaches the loaded end and loads on request only
– no automatic infinite scroll. Titles and owners of the rows and the attention map each come from one store selector
per list; every row receives its own attention record and is memoized on that content; time formats are created once
per locale.

**Being unlocked (ADR-058 §2).** When the user may read a workgroup but holds no key of its current epoch (typically an
admin reading it by inheritance before a key holder has delivered the key by catch-up), the task list keeps its
metadata and shows one calm line above it, and the task page and the workgroup whiteboard show that line instead of
their content: "Being unlocked – the content appears as soon as a member or device of this workgroup has been online."
No error, no code, nothing to do; it disappears with the key. If the verified log shows that no active principal other
than admins reading by inheritance can hold the key (no explicit member, no assigned device, the author of the current
epoch gone), the line says instead: "Older content of this workgroup can no longer be opened: nobody who could still share it is
left. New content becomes readable for you shortly." – the rotation job (§11, job 4) of an admin then rotates the
workgroup silently, so new content is readable for every reader again (`core/jobs/rotation.ts`, ADR-058 §2). The
line appears only once the org's job queue has run and is idle (`core/org/unlock.ts`).

### 5.1a Task overview (`/o/:org/tasks`, KOR-32)

Navigation entry "Tasks" directly below Home (sidebar, navigation row, phone bottom bar). All tasks of the workgroups
the user can read (from the verified log; others are never requested), newest activity first: the lists of §5.1 per
workgroup merged with per-workgroup cursors (a row is shown only when no unloaded row can precede it). The page head
has "Tasks", its introduction and "Capture task" (the form is collapsed initially). The one view switch of ADR-455
offers List, Table and Board; `?view=<id>` names an applied saved view, never a presentation mode. The first white card
has title search, organization where applicable, workgroup, "Only my tasks" and reset. The closed
"More filters and figures" card contains the counters, situation, task state and order plus status, urgency, person,
topic, GitHub organization and repository.

**List.** From `md` it is one table-like white card with a gray 1 px border, shared header and row separators: Title,
Workgroup, Status, Owner and Last activity. The title cell keeps every secondary fact of §5.1; Status is the mark
below. Below `md`, the shared table frame, header and separators are absent; each row is its own white card link with
a gray 1 px border, 12 px corners, a gap to the next card and those four facts as label/value lines. It is the same
windowed `tasks.overview` list and has the same "Load more" as §5.1.

**Board.** Except that Board suspends a chosen situation and reloads the hub list without it, the same loaded rows,
through a bounded window with the same controls as the List (a switch between List and Board starts it at the newest
rows) and without a second request or list state, appear in four columns: "Needs a decision"
(`attention.overview = waiting`), "Running" (`working`), "No agent" (`no_agent`) and "Completed" (`overview =
null`). A row without an attention record appears in no column until its record arrives. The client never derives a
column from task or session state. Each card is one link with title, workgroup, owner, the status mark and activity;
there is no preview. From `md` all columns are side by side; below `md`, a four-part chooser initially shows the first
non-empty column in the order Needs a decision, Running, No agent, Completed (Needs a decision when all are empty),
then keeps the column the person chooses. An empty column says "No tasks in this column"; with no tasks at all only
the page's empty state appears. "Show older/newer",
"Jump to the newest" and "Load more" move or extend the one bounded board window just as they do for the List.

**Status mark.** The word is the existing hub situation text (closed uses "Closed"); its decorative 16 px SVG is
amber half-ring and dot for answer/person/merge/decision, blue quarter-ring for working, dashed gray for paused/todo,
green outlined check for result, red filled cross for stuck, and dark filled check for closed. A missing attention
record says "Loading…" without a mark. Empty state explains how to create a task. Details: `decisions/KOR-32.md`.

**Situation filter.** In the "More filters and figures" card, "Situation" offers four lists of the attention records
("Waiting for me", "Stuck", "Running", "Finished today"); it is kept in the address
(`?situation=mine|blocked|working|done`; an unknown value is ignored). The start page has no counters for them: its
one overview (§4.0) lists a tile's tasks itself
("Finished today" there is the same list as here). Chosen, the list shows exactly the tasks of that situation: the
hub's attention list of its category (`GET /v1/orgs/{org}/attention`, "Waiting for me" with `mine=1`, "Finished
today" with `since` = local midnight) with the entries, actions and paging of §4.0, and the other filters give way to
it. "All tasks" returns to the full list. This situation view keeps its row entries and has no view switch.

**Bounded search.** Titles are encrypted, so "only mine" and the title search filter the loaded rows. One search request
(a new search text or filter) loads at most 10 further pages, one page of the binding list at a time, and stops earlier
once 50 rows match or no list has a further page; a load already running is awaited, a replaced request stops. Then the
list says "Searched the N most recent tasks." ("Searched X of N tasks." once the hub reports a total) with a "Search
further" button that starts the next request of at most 10 pages. While a search is active, "Search further" replaces
"Load more".

**Captured tasks (KOR-77, [ADR-107](../adr/107-captured-tasks.md), E-41).** Beside the composer of §5.1 and in §5.1a,
"Capture task" opens a form: title (required), description, person (members of the organization, agent accounts
included), topic (choose, or create a sealed `topic.profile`), GitHub organisation and repository (suggestions, free
input allowed), urgency (preset normal); it sends `POST /v1/tasks` with the sealed `task.meta` alone, so no agent
starts. Rows show status, urgency, person and topic. The status is the person's bookkeeping, not the agent's state,
and never reads like a working agent in English: `todo` "To do", `inProgress` "Begun" (not "In progress": a begun task
may have no agent working on it), `completed` "Completed"; in German the words of the owner's lists (ADR-455 §5):
"Offen", "In Arbeit", "Erledigt". The cards of the start page do not show it (§4.0). Both lists filter by person, topic, urgency and status at the hub
(`assignee`, `topic`, `urgency`, `status`) and by GitHub organisation and repository in the browser with the bounded
search above. The task page shows the fields with "Edit" (`PUT /v1/tasks/{task}/fields`; title, description,
organisation and repository as a new sealed `task.meta` over the task's own newest one, read first; a field left as
the form showed it keeps its current value), the status as a choice (completed closes the task), and for a
task without a main session "Start agent" (its first prompt: title, blank line, description; editable).

**Task dashboard (KOR-77, [ADR-108](../adr/108-task-dashboard.md)).** §5.1a is the dashboard of every task the
user reads: every organization of `GET /v1/me` with a verified log and every readable workgroup there, captured tasks
and agent tasks in one loaded set; with several organizations each row names "organization · workgroup", and the filters
offer the organization and the workgroups of all of them. The closed "More filters and figures" card contains the
counters of the hub's situations (HOT-53: `by_situation` and filter `situation`; a captured task that was never
started has no agent and counts as "No agent started"), then per status and per urgency
(`GET /v1/orgs/{org}/tasks/counts` of one organization shown, `GET /v1/me/tasks/counts` of several – counted by the
hub over every organization of the user but the ones a saved view did not choose (`exclude_org`, at most 100; whether
this browser has verified an organization's log yet never changes a counter, owner rule 2026-12-10; the counters
also follow a change of a task's attention record); while more are not listed, the listed workgroups by `wg` when at
most 100, else the
counters stay pending - dashes, no request, no error; of the workgroups a saved view
chose one by its organization's route with `wg`, several by `GET /v1/me/tasks/counts` with `wg` repeated, at most
100, more stay pending alike; HOME-TOTALS, rule E-58; under the hub filters of the list);
a click on a
counter sets that filter, a second click clears it (the tiles are also a filter of both task lists). They load
again when a filter changes, when a row of the shown workgroups appears or changes its state, status or urgency, and
after a reconnect; a list filtered by group loads again then too (a row frame does not carry the group); a failed request keeps
the last numbers and says so. The closed "More filters and figures" card contains those counters and the remaining
filters. Sort: latest activity (default), newest, most urgent (`order=urgency`), and by consumption
(ADR-477 §4, §7): most tokens, highest comparison value, most CPU core time, highest memory peak, longest runtime,
highest USD equivalent (`order=tokens|value|core_time|memory_peak|runtime|equivalent`, the hub orders and the merge
keeps it); in those orders every row shows the six figures (`tasks.row.consumption`; "not measured" for a CPU or
memory never measured, never 0, which comes last). Home links the
dashboard ("Dashboard of all tasks"), so it is one click from Home and from the menu. "Capture task" captures in the
route's organization; once a topic is chosen it shows the topic's custom fields and the organization's labels, which
follow the capture as the task's first `task.fields` (a unique text another task of the topic holds is refused first).
The form keeps every value until that `task.fields` is written: when it fails the form stays open with the reason, the
submit button reads "Save fields and labels" and writes the values again without capturing the task a second time;
"Cancel" then leaves the task captured and empties the form. A unique text is never captured unchecked: while the
workgroups to check are unknown (no usable log of the organization) the capture is refused ("could not be checked for
uniqueness").

**Labels, table view and saved views ([ADR-455](../adr/455-jira-like-tickets.md) §3, §5, §6).** A filter "Label" (the
organization's labels, sealed `label.profile`; `LabelFilter`, the label picker of the task page – `LabelPicker`, the
shared searchable picker – in a popup: every label not archived and every chosen one – an archived one as "…
(archived)", so it can be cleared –, "Every label of the organization is archived" when none is left to offer, the
button reads "All" or "N chosen", and a task matches when it carries every chosen label) filters the opened
`task.fields` of the loaded rows with the bounded search above; "Manage labels" creates, renames, colors and archives
them. A view switch "List | Table | Board" (`tasks.mode`; the list is the default, and its rows show each task's hub
status mark (ADR-108); the same segmented control, `ToggleGroup`, as Home's "By situation | By person") shows the
table (`TableView`) or the board as further modes of the same view:

- Rows are the dashboard's rows with its hub filters and paging – every loaded row, never cut, counted once ("Tasks
  loaded: N", `table.count`; while a browser filter searches, the search status names it): a sliding window of 200 of
  them is rendered at a time (`RowWindow.tsx`: "Rows 1–200 of 650", "Previous 200" and "Next N" move it by a whole
  window; never more than 200 rows; a window moved back because the rows became fewer stays there when they become
  more again, it never jumps forward); columns are chosen and ordered by the user
  ("Columns": show or hide, move left or right, narrower or wider, a display name of its own – `table.columns.title`,
  empty gives the column its own name back; a column's edge can be dragged): number, title, status, urgency, person,
  topic, GitHub organisation, repository, labels, workgroup, created, last activity, and the custom fields of the topic
  filter once one is set. A row whose `task.fields` are not read yet shows its labels and custom values as "Loading …";
  a row whose newest `task.fields` is locked (no key, or not readable completely; `selectFieldsLocked`) shows them as
  "locked" (the panel's sentence `ticketing.custom.locked` as its title) – never "Loading …" for good; either offers no
  edit of them and matches no filter of them (an unknown value is no empty one); a task without any `task.fields`
  counts as empty once its workgroup's `task.fields` or its own (`task=`) were read to the start (`knownTaskFields`:
  the one rule of the table, the grouping and the bounded pull). A row still unknown after the bounded pages (10 per
  workgroup) is read on its own (`task=`, newest first until its newest set or the start; 8 at a time), so it never
  stays "Loading …".
- In the table the filters of status, urgency, person, topic and labels sit in the header of their column; while that
  column is shown, the same control above the table (the ticket filters, "Label") is left out – a filter is never
  offered twice. The list shows them all.
- Sort by every column (a click on the header: ascending, descending, none). Activity, creation and urgency descending
  are hub orders; every other order sorts the loaded rows, with "Load all to sort" (the bounded search of ADR-086);
  while grouped the same button reads "Load all to count the groups", also in a hub order. Texts sort as the agent tool
  sorts them: numbers before texts, texts in the one rule of case by code point (`compareKeys`).
- Filter per column in the header: status, urgency, person and topic are the hub filters; organisation and repository
  the dashboard's GitHub filters; the title column the dashboard's search (a view's `search`; the search field above is
  hidden while the column is shown, one control per job); text fields a text, labels, choice fields and the
  workgroup one or more options (the shared searchable picker: at most 20 at a time, a search narrows them, ADR-086),
  the number and integer fields a numeric range, creation, last activity and date fields a range of days, yes/no
  fields yes, no or empty – in the browser over the opened values with the bounded search. A range compares only a
  value of its bounds' type (a number with integer bounds, a day with day bounds); a text filter compares in the one
  rule of the agent tool (NFKC, lower case, stripped: `searchText`).
- Inline edit where the user may write the task: status, urgency, person, topic (`PUT /v1/tasks/{task}/fields`), title
  and repository (a new `task.meta` with the full set, over the task's own newest sealed fields), labels and custom
  fields (a new `task.fields` written over the task's own newest one); both are read first with `task=` (newest first,
  until every field is named or the start is reached), and nothing is written while the read fails or the newest event
  is locked (`meta_locked`, `fields_locked`); a unique text is checked first. A task moved to another topic (here and
  in the task page's form) keeps its values, so each unique text field of the target topic it holds a text of is
  checked against that topic's tasks before anything is written (`checkMove`: "already taken", or "could not be
  checked" while its own values are locked and the target topic has a unique field), as by the agent tool. The edits of one task run one at a time,
  each on a fresh read after the one before was written; a label edit applies only the labels the user added and
  removed, so a label set meanwhile stays. The person editor offers only the people of the row's organization.
- "Not unique" (two writers at the same moment): a unique text column marks the loaded rows whose value another loaded
  row holds too. Only while "Only not unique" (`table.filter.duplicates`, in the header of the column) is on or a
  unique field is being edited, every task of the topic in the readable workgroups is scanned (hub filter `topic`,
  every page, and their `task.fields`) and the marks and "Only not unique" follow the agent tool's count over all of
  them; otherwise nothing is scanned. A load of the same list that runs already (the table's, another scan's next
  page) is waited for, never counted as a list that could not be read.
- The list of the owner – ID, Repo, Name, Dringlichkeit, Zuständig, Status, Aktiv – is this table with a topic whose
  fields are "ID" (unique text), "Dringlichkeit" (integer 1–10) and "Aktiv" (yes/no), and the display names "Repo",
  "Name" and "Zuständig" given to repository, title and person – in every language; German column words of the
  built-ins are "Name" (title), "Repo", "Zuständig" (person), "Status", "Prio" (urgency).
- Phone: the table scrolls sideways inside its frame (`table.frame`); the page never does.

**Grouping ([ADR-455](../adr/455-jira-like-tickets.md) §5a).** Beside the view switch, "Group by" (`tasks.group.by`)
groups the list and the table by topic, label, status, urgency, person or a single-choice custom field of the topic
filter, and the one-click "Group by topic" (`tasks.group.topic`, a second click ends the grouping) puts the tasks of
each topic – for example the security holes of the organization – into a group of their own. Each group has a header
with its name and count (`tasks.group.header`, `aria-expanded`); a click collapses or expands it. Tasks without a value
form "No topic", "No label", "No person" or "No value", shown last, followed only by "Locked" (key `locked`) for tasks
whose labels or custom values are locked and then "Loading …" (key `unknown`) for those not read yet – neither key is
ever stored in a view's `collapsed`; status and urgency groups follow their code order (to do, begun, completed; urgent,
high, normal, low), every other grouping is sorted by name; a task with several labels stands in the group of each of
them. The groups are formed in the browser over every loaded row and count all of them (the names are sealed; "Load
more" and the table's "Load all" complete them); a sliding window of 200 rows is rendered at a time ("Rows 201–400 of
650" with "Previous 200" and "Next N", `tasks.groups.*` and `table.*`; a task in two groups is two rows of the window,
a collapsed group renders none, the window moves back when the rows become fewer); inside a group the rows keep the list's order or the table's sort; the list renders one section per
group (`core/tasks/grouping.ts`, `Grouping.tsx`), the table one `<tbody>` per group. A field grouping applies only by a
single-choice field of the topic filter that is not archived; a view's grouping by another field groups nothing.

"Views" beside the switch: the saved views the user sees (own ones and those shared in the organization; sealed
`view.profile` on the hub, so the same in every browser, E-50) – choosing one applies its filters (every organization
and workgroup it names; with several the choices read "N chosen"), mode, columns, column names, order and widths; for
the user's own view "Save view" (the dashboard as it is now), "Rename", "Share" / "Make private"
and "Delete" (confirmed); "Save as …" saves the dashboard as a new view, private or shared (also a copy of a view of
someone else). A view of another member is never changed: an event of another author on its `ref` is ignored (an
agent of the owner writes for the owner). The views are the shared searchable picker (`views.option`, "No saved view" first; at
most 20 at a time, a search narrows them, ADR-086). Whenever a view is applied, one line above the picker names it
("Applied view:" and its name with its shared mark, `views.applied`, `aria-current`) and the picker leaves it out, so
its name is shown once and it is always clear which view "Save view", "Rename", "Share" and "Delete" act on; a form
opened for one view ("Rename", "Save as …") closes when another view or none is applied. The
applied view stands in the address (`?view=<id>`): going back, forward or reloading applies it again once the views
are read – the view the address names is read by its ref to the start (`&ref=<id>`), also beyond the bounded pull of
the views; an address that names no view read applies nothing ("No saved view" is pressed). "No saved view" and "Save
as …" change the address in the router's transition: until the address shows the new choice the old one applies
nothing again, so the dashboard stays as it is (the view just saved is the applied one at once). While an own view is
applied, its newest `view.profile` is read from the hub
(`GET /v1/scopes/{org}/events?kinds=view.profile`, newest first until its `ref` is met or the start is reached; "Reading
the newest version …", `views.loading`), and every change reads it again and is built on that newest version – never
on the bounded pull; nothing is written while it is unknown (a failed read says "The newest version could not be
read: …", `views.load-error`). Its owner is the author of the first event of its `ref`, so a change first reads every
event of that `ref` to the start (`&ref=<id>`); "Rename" and "Share" change only the name or the flag of the stored
body and a new version starts from the stored body as well, so keys a newer client wrote stay. Before a name is
checked against the user's other own views (`view_name_taken`), saving, renaming and changing a view read the views of
the organization to the start; when that read stops early a new name is refused unchecked (`names_unchecked`) – a
change that keeps the name, or changes only its case, checks none. An order by consumption
(tokens, value, core time, memory, runtime, equivalent) is no column of the hub: a view keeps no such order – it is
saved with the latest activity first, and a line under "Save view" says so (`views.order-not-kept`). The body is `body_view_profile` of
`contracts/events/objects.json`: only the set filters (organization and workgroup – the table's filter of the
workgroup column is kept as `workgroups` –, state, open-task group, status, urgency, person, topic, GitHub organisation
and repository, labels – every one of them –, the filters of custom fields, "only mine", the search `search` (the field
above the list, or the table's title column; no client writes `title` any more, and the web reads a view's `title` – of
an earlier version – as the search when the view has no `search` and ignores it beside one), the table's ranges `number` (`min`/`max`), `created` and `activity` (`from`/`to`, days) and "Only not
unique" `not_unique: true`), the column keys of `view_column`, their display names
(`titles`, 1–60 characters each), an order always (the list's order, or the table's sort; the latest activity first
when none is chosen), and the grouping with its collapsed groups when one is chosen (`group_by` of `view_group_by`;
`collapsed`: at most 200 keys of `view_group_key` – a status or urgency code, a UUID or `none` –, each once, others
left out). The list applies every
browser filter of a view as the table does (custom fields, number, created and activity) and names each active one
above the rows with a button to clear it (`tasks.active-filters`); the table names there the browser filters of the
columns it does not show (hidden, or a field of another topic), which apply all the same – a filter in the header of a
shown column is named only there. In the table the GitHub organisation and repository filters stand in their column
headers and are the view's `github_org` and `github_repo` (the inputs above the table are hidden while those columns
are shown, so each filter has one control); the title column's header is the search, the view's `search`, and the search
field above is hidden meanwhile. A view's grouping is saved again as it is stored, also while it does not
apply (a field grouping before the topic's field definitions are read).

The board uses the same loaded, filtered rows as the list except for the situation filter: its four columns are the
hub's `attention.overview` values waiting, working and no agent, plus closed for null; a missing attention record is
not classified by the browser. The stored situation choice and grouping remain unchanged while board mode suppresses
them, and apply again after another mode is chosen. The board and list cards share the bounded `WindowedList`.

### 5.1b Resume notice (task page, KOR-33, ADR-072 §7)

Below the task header, `ContextNotice` reads `context_restore`/`context_reason` of the task's current main session
(`core/sessions/context.ts`; an older hub sends neither field and nothing is shown):

| `context_restore` / `context_reason` | Shown (en / de)                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `restored` / null                    | muted line "Continued with the full context of the original session" / "Fortgesetzt mit vollem Kontext der ursprünglichen Sitzung"                                                                                                                                                                                                                                                                                                      |
| `restored` / `workspace_partial`     | amber line "Continued with the full conversation; the workspace was only partly restored." / "Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Arbeitsstand wurde nur teilweise wiederhergestellt."                                                                                                                                                                                                                              |
| `restored` / `workspace_omitted`     | amber line "Continued with the full conversation; the workspace was too large and was not restored." / "Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Arbeitsstand war zu groß und wurde nicht wiederhergestellt."                                                                                                                                                                                                            |
| `fallback` / reason                  | warning box (`role="status"`) "This task was continued by a new AI because {reason}." / "Diese Aufgabe wurde mit einer neuen KI fortgesetzt, weil {reason}." with the reason texts of `catalog/resume.*.json` (`context_missing`, `context_invalid`, `context_unavailable`, `version_incompatible`, `restore_failed`, `model_family_changed` (ADR-791), `context_overflow` (ADR-064 section 1a); an unknown code gets the generic text) |

A restored row with a reason the client does not know counts as a full restore (the conversation is complete). The
error catalog has texts for `quota_exceeded` (a checkpoint over its quota; shown only where a device error reaches a
user).

**Device failure** (KOR-58, ADR-087 §6). `DeviceFailureNotice` reads `interrupted_at` and `failover_of` of the current
main session (`core/sessions/failover.ts`; missing or malformed: nothing is shown):

| Field                                                           | Shown (en / de)                                                                                                                                                                                                                                                                                                                             |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `interrupted_at` (the hub sends it null once the session ended) | warning box (`role="status"`) "Interrupted – the device has been unreachable since {time}. The task continues once the device is back or another suitable device can take it over." / "Unterbrochen – das Gerät ist seit {time} nicht erreichbar. …", with "Choose automatically" for writers while the task is pinned to the failed device |
| `failover_of` without `cut: true`                               | muted line "Continued on another device after a device failure (from the last saved checkpoint)" / "Nach einem Geräteausfall auf einem anderen Gerät fortgesetzt (Stand des letzten gesicherten Checkpoints)"                                                                                                                               |
| `failover_of` with `cut: true` (ADR-631 §6 step 4)              | no device failure line: the session repeats a turn cut on a device short of room, and the move note below shows it                                                                                                                                                                                                                          |

The Sessions tab marks a session `stopped` with `device_failed` "Cancelled because the device failed" / "Wegen
Geräteausfall abgebrochen"; the error catalog has `device_failed` (session end reason, scheduling reason, operation
error code).

**A move off a device short of room** (ADR-631 §9; the hub asks for a move only with `AGENT_HUB_CAPACITY_MOVE=1`
and writes the row at its end, also for a session released before the gate went off).
No step before a move: the person is not asked. Afterwards `TaskMoveNote`, below the device failure notice, shows the
newest audit row `task.moved {from_device, to_device, reason, cut}` of the task (`core/sessions/moves.ts`, read from
`GET /v1/orgs/{org}/audit?action=task.moved&task=`: when the page opens, when the
task or its main session changes state and after a reconnect; a row outside the contract is left out). The row names
the released session; the note is shown while that session is the task's current main session (right after its end,
also when the end created no next session), or the session the current one continues after a cut (`failover_of`), or
the main session right before the current one - then only while the current one runs on the row's `to_device`
(`movedHere`) -, as a muted line (`role="status"`, `data-reason`, `data-cut`) with
both devices named as the page names devices (`useDeviceNames`, the header's placement):

| Row                                                                                                                            | Shown (en / de)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cut: false`                                                                                                                   | "Moved to {to} because {from} had no room" / "Auf {to} verschoben, weil {from} keinen Platz hatte"                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `cut: true`                                                                                                                    | the same, followed by " – the turn that waited for a work VM is repeated there" / " – der Arbeitsschritt, der auf eine Arbeits-VM wartete, wird dort wiederholt"                                                                                                                                                                                                                                                                                                                                                                                                  |
| none readable, current main session with `failover_of` and `cut: true`                                                         | "Moved to a device with room because the previous device had no room – the turn that waited for a work VM is repeated there" / "Auf ein Gerät mit Platz verschoben, weil das vorige Gerät keinen Platz hatte – …"                                                                                                                                                                                                                                                                                                                                                 |
| none readable, current main session with `failover_of` and `cut: true` on the device the session named by `failover_of` ran on | no move (`data-testid="task.cut-here"`): a cut turn may be repeated on the short device again (ADR-631 §6 step 4) and the hub writes no `task.moved` for the source device - "The turn that waited for a work VM was ended to move the task to a device with room – it is repeated on this device, the task did not move" / "Der Arbeitsschritt, der auf eine Arbeits-VM wartete, wurde für einen Umzug auf ein Gerät mit Platz beendet – er wird auf diesem Gerät wiederholt, die Aufgabe ist nicht umgezogen" (as the runner's restore note, 05-runner.md §6.6) |

Nothing is shown without a move or a cut. The hub writes `task.moved` at the end of every released session (03-api.md §4.6.3):
when the end creates the next session, with the device it was placed on; when no prompt waited and the end creates
none, with the stored target (none without one) - so the note shows right after that end, while the ended session is
still the task's main session. A follow-up within `MOVE_COOLDOWN` (30 min) of that end (`ended_at > now -
MOVE_COOLDOWN`) still belongs to the move: it is placed on the stored target first, else on the next device with room,
else by the scheduler, and writes `task.moved` with the device it chose unless that is the source or the end already
wrote that row (without a stored target its row is the first) - the newest row then names the follow-up's device and
the note shows with it. A follow-up 30 minutes or more after the end is placed by the scheduler as before and writes
no `task.moved`; the end's row to the stored target stays. The note therefore stays with the new main session only
while it runs on the newest row's `to_device`; on another device, also back on the source, it is not shown, since the
task did not move there. The error catalog has `device_short` ("Ended for a move to a device with room"; session end reason, operation
error code); it does not claim that a move happened, since a release may end without one.

### 5.1c Model switch line (task page, KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §5)

Below the resume notice the task page shows the newest switch of the model access of one of its sessions (audit row
`session.model_switched`, served by the hub as `model_switch` of `GET /v1/tasks/{task}`): "Model switched:
own subscription → DFX access over OpenRouter (model) · used up until 14:05" (cause `exhausted` with or without
the time, `unusable`, `released`; the owner's own subscription is named "own subscription" / "eigenes Abo", the operator's pool "organization's subscription" / "Abo der Organisation"; no customer text says "operator" / "Betreiber"). A session the platform continued after its access was renewed (cause `renewed`, HOT-26, ADR-092 §5) shows the quiet line "Access renewed – continuing (own subscription)" / "Zugang erneuert – weiter (eigenes Abo)" instead; a session that waits because no subscription covers its model (cause `model_unavailable`, ADR-081 §4 point 8) shows "Waiting: no subscription with access to <model> free" / "Wartet: kein Abo mit Zugang zu <Modell> frei". It is read when the page opens, when the task or its main session changes state and
after a reconnect; without a switch, or when the task cannot be read, nothing is shown.

### 5.2a Claude Code (`/o/:org/t/:task?tab=terminal`, [E-43](../KONZEPT.md#e-43), [ADR-105](../adr/105-claude-code-view-as-task-default.md))

The second tab of the task page since the owner's decision of 2026-12-02 ("wenn ich sage gib mir den link zum task dann
will ich den task, nicht claude code"; ADR-105 addendum): a person chooses it, and the client opens it after the home
composer (WEB-04), an analysis or the hosted orchestrator started an agent. The plain link of a task opens Details
(§5.2b).

The full Claude Code session as text ([E-46](../KONZEPT.md#e-46); ADR-105 addendum of 2026-12-01, the owner's words
"ich will das volle claude code, aber in text"). There is no terminal, no recorded screen and no terminal emulator: the
tab renders the task's text log, the same timeline as the chat (§5.2, `core/chat/timeline.ts` `selectTimeline`), in
the look of Claude Code started locally.

- **Whole window:** the page is fixed over the window (`data-layout="terminal"`): one slim dark bar ("← Tasks", the
  title, the tabs), below it the text protocol (`task.terminal.protocol`, class `claude-protocol`), real selectable and
  searchable text, newest at the bottom, earlier pages on demand. It follows a new main session after a resume or
  failover and grows live with the events of the stream.
- **Drawn as Claude Code draws a conversation** (ADR-105 addendum of 2026-12-02; reference: Claude Code 2.1.330, the
  version of `images/versions.json`): the colours of its dark theme, its symbols and a terminal font
  (`ui/task-tabs/terminal/theme.ts`), columns in `ch`, one blank line between items; no bubbles, boxes, badges or panels.
  The timeline's items have renderers of their own (`ui/claude-items/<kind>.tsx`, registry `claudeItems`,
  `Timeline look="claude"`):
  - each main session's start: Claude Code's header – its logo, "Claude Code v<agent_version>", the model and its access,
    the working directory (`countdown`);
  - a prompt: `❯ text` on the prompt bar (`prompt`, `session.input`); a waiting prompt is drawn below the conversation
    as Claude Code's queued message (`❯ text` dimmed, `⎿ Queued · <sender> · <state>` with "Withdraw", and the hub's
    `undelivered` mark of section 5.2 as a line below in the warning colour), and in the conversation once it was
    delivered;
  - an answer: `●` and its Markdown in Claude Code's manner;
  - a run of reading, searching, shell and MCP calls and hook decisions of one session: one dim line "Read 1 file,
    searched for 2 patterns, called platform 2 times · 1 failed" (`tool-group`, `core/chat/claude.ts` `groupTools`), the
    denials below it (`⎿ 1 action not run · permission denied`, `│ Reason: PreToolUse:Grep hook error: …`) and
    "Interrupted · What should Claude do instead?" for a call without result; a click opens the calls, each
    `● Name(args)` (green, red when it failed) with `⎿` and its result ("Read 2 lines", "Found 1 file", the output
    folded after three lines into "… +N lines (ctrl+o to expand)", "Error: …" in red); every other tool call
    (`Agent`/`Task`, `TodoWrite`, `WebFetch`, …) is such a `● Name(args)` of its own;
  - a file change: `● Update(path)`, `⎿ Added 1 line, removed 1 line` and the numbered diff on Claude Code's red and
    green; a new file `● Write(path)` with `⎿ Wrote 3 lines to path`; runs of file changes `● Update(N files)`. The
    successful edit tool call of a file change is not drawn as well (`withoutFileCalls`; the guest journals it as
    `session.tool` and as `session.file`); one without a file item of the same session (a path outside the workspace)
    stays a `● Update(path)` without result lines;
  - the end of a turn: `✻ Worked for 12s · done 21:22` (`turn`, `core/chat/claude.ts` `turns`), after the session's last
    own work in the turn (answers, tool calls, hook decisions, file changes) and measured from the prompt to its end;
    platform events that come later and a platform subagent's work, which runs on as a session of its own, do not count. A prompt that stands between two answers of the same turn of
    Claude Code (`session.output` `turn`) was written during that turn and is drawn, once delivered, right after the
    turn's last answer (`deliveredOrder`); its turn counts from the end of the one it waited for. Every other prompt
    stays where it was written (one written before a turn's first answer splits that turn's line); a withdrawn prompt
    starts no turn; a tool call after a turn's last answer counts to the next turn;
  - a subagent's items indented by two columns per level of the session tree;
  - the platform's own items in the forms Claude Code gives its own: an operation, a work VM job, a test run, a browser
    session, a dedicated Mac as a tool call (`● Type(subject)` and `⎿` lines, the bullet coloured by the outcome), the
    end of an operation as `● … finished: Done`, a session failure and a guest error as `●` and the text in Claude Code's
    red or warning colour (the cause of a failed start, as the chat's status row gives it, a red `⎿` line below), work VM states and session transitions as dim `✻` lines, the waiting card and the model access
    card as a `●` notice in the warning colour with their controls. Controls and boxes reused from the chat (the
    connect controls, the log of a job or test run) are drawn as lines inside the tab (`CLAUDE_LINES`): no frame, no
    fill, no rounding, a control in Claude Code's permission blue.
- **Detailed transcript:** Ctrl+O switches it on and off, as in Claude Code, and so does a click on "ctrl+o to
  expand" in the status line (`claude.status.expand`; a touch screen has no Ctrl+O): every tool call and hook
  decision expanded (`chat.hook` with `data-decision`; the chat shows only `deny`), and above each prompt, answer and platform item a
  right-aligned dim line with its time (with milliseconds) and who wrote it – the author of a prompt, the model of an
  answer, the subagent. The status line says so ("Showing detailed transcript · ctrl+o to toggle") and switches back on
  a click. The tab Chat keeps the times and authors on every item.
- **One input:** `ClaudeInput` docked at the bottom (`terminal.input`). Enter sends the same signed `prompt` as the
  chat; Shift+Enter and Alt+Enter start a line; Enter while an IME composes is the IME's; Esc anywhere interrupts the
  turn (`interrupt`). A refused send or control and "offline" are lines above the input (`⎿ …`, failures as alert).
  Below it the status line (`claude.status`): the permission mode the platform runs Claude Code in ("⏵⏵ don't ask on")
  and "esc to interrupt" while the session works, for writers; "ctrl+o to expand" for
  everyone. The spinner's time counts from the start of the running turn (`turnSince`: a waiting or withdrawn prompt
  does not restart it). The lines between the conversation and the input (start, spinner, model access, queued
  messages) take at most 40 % of the height and scroll on their own (`claude.above-input`), a labelled region a
  keyboard reaches, so it scrolls also without a control in it; as a focusable element it is at least 44 pixels high
  (section 12), so while it holds only the spinner line the input stands 4 pixels lower than on Claude Code's line
  grid (ADR-105 addendum, "Still different").
- **Start and work:** above the input, where Claude Code has its spinner: until the main session works, and after its
  start failed, the start as lines (`terminal.start`: ✻ countdown or current step with elapsed time, the waiting reason
  with its action, the steps; the catalog error and "Retry" for writers); while it works `✻ Working… (12s)`
  (`claude.spinner`).
- Readers see the protocol, no input, a quiet "You have read access" and the status line with "ctrl+o to expand".

**Local sessions ([E-47](../KONZEPT.md#e-47), removed by [ADR-484](../adr/484-cloud-task-window.md)).** The web has no
input of its own for a local session any more: an ended local session shows its text protocol like every other
session (a stored `session.input` reads as a prompt, a stored `session.status` that was not taken over reads as its
failure reason), and writers have the prompt input, whose prompt starts the task on the platform. The reasons
`local_session_removed`, `local_unreachable` and `access_order_missing` (ADR-818 §7: the device got no access order for
the session) are said in words from the error catalog.

### 5.2b Details (`/o/:org/t/:task`, default and first tab, also `?tab=details`)

The task itself as a ticket: everything the platform knows about the task as an object, not its terminal, chat or
sessions (`ui/task-tabs/details/`). Since the owner's decision of 2026-12-02 ("nein, ich will dass es der default der
plattform so macht"; ADR-105 addendum, KONZEPT E-43) it is the first tab and opens for the plain link of a task – a
link without `tab` or with an unknown one, wherever it comes from: the app's own links and the push notification give
the plain link, a link pasted from outside resolves the same, and a commit status that is not one of a check - the
error of a CI definition that does not fit, or every status while the runner takes no CI reports - gives the link its
CI configuration names (its documented example is now the plain task link `/o/<org id>/t/{task_id}`, which opens
"Details"; the old example `/tasks/{task_id}` was no route of the client, ADR-105 addendum); the statuses of a head's
checks link to its CI page instead (§5.6a "One head");
the UI health report names it `task.details`. "Claude Code" (§5.2a) and Chat follow it. The task list links here
(a row of §5.1 and §5.1a opens `?tab=details`); every link with a `tab` keeps opening that tab.

- **About this task** (`task.details.summary`): number (`#<number>`, "–" from a hub before KOR-52), title, workgroup
  ("Workgroup without a name" until its name is known), the one state of the task's agent – the line of the start
  page's card (§4.0 "One state per card": "Result ready – waiting for you", "Agent is working", "Failed · …", "No agent
  started", …, the hub's `agent_state` of the task's attention record: `attention` of `GET /v1/tasks/{task}`, then the
  `attention` frames; no state is shown until the hub's record arrives), the same line as in the head of the task –, created by (the
  signed author, KOR-04) and when, the last change (the hub's `last_change_at`: the later of the last activity and the
  last state change; "–" from an older hub), and the
  total of the task's charges as a link
  to the tab Costs (`GET /v1/tasks/{task}/charges`, read again when the task changes its state and after a reconnect;
  left out when the hub refuses it with `forbidden` or `not_found`; any other failure is the Costs tab's alert with
  "Reload").
- **Consumption** (`task.details.consumption`, [ADR-477](../adr/477-what-every-task-has-consumed.md)): what the task
  has consumed at one glance - the USD equivalent at market prices, tokens, the comparison value (never money
  charged), the CPU core time, the memory peak and the runtime of its sessions, "not measured" for what was never
  measured - as a link to the tab Consumption
  (§5.2c; `GET /v1/tasks/{task}/consumption`, read as the tab reads it; left out when the hub refuses it with
  `forbidden` or `not_found`, any other failure an alert with "Reload").
- **Fields**: the ticket fields panel of E-41 (status, urgency, person, topic, GitHub organisation, repository,
  description) with "Edit" and the status choice for writers – the same form and requests (`TaskFields`); readers see
  it read-only. On this tab the panel is not repeated below the page header.
- **Model** (`task.model`, [ADR-641](../adr/641-choose-the-model-of-every-task.md) §§1, 3, 7): the model chosen for the
  task (`task_row.model_id`; "Default (settings)" when none is chosen), for the task's owner with its reason when no
  access offers it now (the words of §4.1); the model the task's main session runs on has its one place in the head
  of the conversation (rule E-61, ADR-642), not here - for a bound session (`session_row.binding`, ADR-791) the model
  it is bound to with its provider family ("Opus 5.5 (Claude subscriptions and API keys)", "… (DFX access over OpenRouter)", the
  words `session show` uses; "default model" for a
  binding without a model), else the model it runs on (`core/sessions/binding.ts`). Labels come from `GET /v1/orgs/{org}/models`; a
  model the list does not name shows Claude Code's name of its ID ("Opus 4.8"). Only the task's owner
  (`task_row.owner_id`) "Changes" it, as a writer of the workgroup on an open task, with the select of §4.1, saved with
  `PUT /v1/tasks/{task}/model` ("Default (settings)" sends `null`): the list describes the caller's own accesses and
  default, and the task runs on its owner's accesses (the hub answers anyone else `403 forbidden`). The form says that
  a change applies to the task's next session and that a session keeps the model it was started on until it ends
  (ADR-791). A list that cannot be read is
  an alert with "Reload"; a refused change is an alert in the words of the error catalog. Everyone but the owner sees
  the value read-only, without a picker. Nowhere else on the page shows the task's model.
- **Custom fields and labels** ([ADR-455](../adr/455-jira-like-tickets.md) §2, §3; `TaskCustomFields`, inside the
  fields panel): the fields of the task's topic (sealed `topic.fields`), each with its value and "Edit" for writers – a
  new sealed `task.fields` with the full set of values and labels (`POST /v1/events`); integer (range), single and
  multiple choice, text, date, yes/no. An archived field shows only where the task holds a value; a value whose field
  or option is archived or that no longer fits the definition shows with a hint ("archived field", "archived option",
  "does not match the field's definition") and is kept; an option the definition does not name is shown as "Unknown
  option" in the editor, where it can be removed and is never chosen anew. The panel, its editors and dialogs belong
  to one task and topic: another task (a link followed) or a new topic starts them afresh. An archived field takes no new value; "Clear"
  (`task.custom.clear`) removes the one it holds. Every edit reads the task's own newest `task.fields` first
  (`GET /v1/scopes/{wg}/events?kinds=task.fields&task=`, newest first until one is found) and writes the full set over
  it, never over values it does not know. The panel itself shows that same read, never the bounded pull of the
  workgroup: "Loading …" (`task.custom.loading`) until it is done, the reason when it fails (`task.custom.failed`), and
  no edit of values or labels until the set is known ("Edit labels" starts from the labels read); when the newest one
  is locked (no key) the panel says "locked", shows no values, offers no edit and refuses a write. A unique text is
  checked before it is written: every task of
  the topic in the readable workgroups is listed (hub filter `topic`, every page to the end) and their `task.fields`
  opened; a value another task holds (trimmed, any case) is refused, and when the scan cannot read every task of the
  topic – a list or a `task.fields` page fails, or another task's newest set is locked – nothing is written ("could not
  be checked for uniqueness", also in "Capture task" and the table; a task "Capture task" captured already, whose values
  are saved again, is no holder of its own value). Opening the page scans nothing: a value two tasks
  hold already shows "not unique" from the tasks of the topic the browser holds (`selectNotUnique`); "Check
  uniqueness" (`task.custom.check`) scans the whole topic on request and says "not unique", "No other task of the topic
  holds this value." or that not every task could be read (`task.custom.checked`). Values of
  fields the current topic does not define stay under "Fields of another topic". "Fields of this topic" opens the
  definitions (any member): add a field (name, type), rename, set the range, mark a text unique, add, rename and
  archive options (two options of a field never share a label, in any case), archive or restore a field; the type of a
  stored field is fixed (only a new, unsaved field offers the
  choice), no stored field and no stored option is left out (an option is archived, never removed); "Save fields"
  writes the full set: the dialog's change from the definitions it started from, applied by field and option ID to the
  newest ones read on save (`mergeDefs`) – a field, option or property someone else saved meanwhile stays. Labels of
  the organization (sealed `label.profile`) as chips, "Edit labels" for writers (at most 20; only the labels added and
  removed are applied to the task's fresh set; a refusal names its cause: more than 20 labels, a stored text value of
  several lines or over 500 characters, or a set the hub refused), "Manage labels" (create, rename, color, archive;
  a change takes only the name, color or archive mark the user changed over the label's newest version; a name another
  label has already, in any case, is refused, and a new name is refused unchecked, never checked on part of the labels,
  when the read of every label of the organization stopped before the start: `names_unchecked`);
  the labels of both are a searchable list of at most 20 at a time. "Fields of this topic" and "Manage labels" are the
  modal dialog of the screens (the responsive sheet with its focus trap; Escape closes it, not while the fields are
  being saved). Newest definitions or a newest set of a task this client cannot read completely (a field of a type it
  does not know, a malformed option, value or label) are treated as locked and never written over. They first
  read the newest `topic.fields` / `label.profile` of what they change from the hub (newest first until each `ref` is
  met or the start is reached; "Reading the newest version …" and no change meanwhile; a failed read is "The newest version could not be
  read: …", never a failed save), and
  every write reads it again and builds on it. A change of a topic's fields, a label or a view whose newest event this
  browser cannot open is refused, as by the agent tool (`definitions_locked`, `label_locked`, `view_locked`: "Its
  newest version is sealed with a key this browser does not hold …"). A hub that refuses one of the kinds
  `topic.fields`, `task.fields`, `label.profile`, `view.profile` with `kind_not_allowed` does not support it yet: the
  screens say "The hub does not support this yet." (`ticketing_unsupported`).
- **Links** (ADR-455 §4, `TaskLinks`): `GET /v1/tasks/{task}/links`, both directions ("blocks", "is blocked by",
  "relates to", "duplicates", "is duplicated by"), newest first (at most 1000, the hub's bound per task) in the windowed
  list `task.links` (100 rows at first, 50 per move, at most 200 rendered), with the other task's number and title (a
  linked task not loaded is read with `GET /v1/tasks/{task}` when its link is shown, at most 8 at a time); "Remove"
  for writers (`DELETE /v1/tasks/{task}/links/{link}`; "Removing …" while it runs, every "Remove" waits meanwhile; the
  links are read again after it, also after a refusal – the link may be gone already);
  "Add link": the kind and a
  task picked by number or by title among the task lists of the readable workgroups – also one not loaded yet: the
  bounded search of §5.1a reads further pages until the number's task or a page of title matches is found (at most
  `SCAN_PAGES` pages per request, with "Searched the N most recent tasks." and "Search further") –,
  `POST /v1/tasks/{task}/links` on this task (the inverse kinds "is blocked by" and "is duplicated by" with
  `direction: in`). A hub without the routes (404) shows "The hub does not support links between tasks yet." The hub's
  `409 conflict` (the pair is linked so already; a "relates to" link counts in both directions, so its reverse pair is
  the same link) is not retried: the links are read again so the existing one shows (the link's own text); `409
id_conflict` (the link ID is another link's) makes the next attempt a new link with a new ID; `413 quota_exceeded`
  with `detail.quota.scope` `task` (at most 1000 links per task) reads as such.
- **Pull requests**: the link to the tab "Pull requests" (§5.6), the one place of the task's linked pull requests on
  its page ([ADR-642](../adr/642-every-view-in-one-place.md); until then this tab listed them a second time).
- While the workgroup's key is missing (ADR-058 §2) the "being unlocked" line stands above the tab instead of replacing
  it: the metadata stays visible; the title shows as loading and the panel's sealed fields (description, GitHub
  organisation, repository) as "–", as the panel shows them on the other tabs (one status line, not two).
- Phone: one column, long values wrap; the tab never scrolls sideways at 375 px.

### 5.2c Consumption (`/o/:org/t/:task?tab=consumption`, tab Consumption, [ADR-477](../adr/477-what-every-task-has-consumed.md))

What the task has consumed, one presentation in three levels (§12.3b), read from `GET /v1/tasks/{task}/consumption`
when the tab opens, when the task changes its state, every minute while it works (the figures grow), after a reconnect
and with "Reload" (a failed read is an alert, also a re-read: the figures of an earlier read are not shown as current,
owner rule 2026-12-10):

- **Summary** (`consumption.summary`): first the USD equivalent at market prices (`consumption.equivalent`, ADR-477
  section 7) - the total named "a comparison value at market prices, not money spent", the part of the AI tokens, per
  resource the reserved quantity (vCPU-hours, GiB-hours, GiB-months, Mac hours) and the network egress in GiB, each
  with its amount, a quantity without a price named "without a price – not in the total", the VM time held, and what
  the egress counts (the sessions' model requests and what their work VMs sent; other traffic of the workgroup VMs,
  dedicated Macs and work VMs without a counter are not measured); then AI
  tokens (input, output, cache read, cache write; thinking) and requests; the comparison value with its bases
  ("provider price", "list price", "subscription equivalent") named as a comparison value, not charged (the real
  charges are on the tab "Costs" only, ADR-642); the runtime of the sessions, of the work VMs and of the dedicated
  Macs (the last two from their sealed
  `workvm.state` and `mac.state` events, which the tab pulls for the task - "loading" until they are read, never 0 -,
  `core/consumption/runtime.ts`, ticking while one runs); CPU (core time, mean and peak in cores) and memory (mean,
  peak, GiB-hours), each "not measured" when it never was; the time of the last measurement. The measured CPU and
  memory are never shown in money (the equivalent prices the reservation). Test runs and work VM jobs (ADR-477
  section 6, `core/consumption/machines.ts`, from the sealed `test.run`, `workvm.run` and `workvm.state` events the
  tab pulls with the others): their number by result (lost named "lost"), the summed waiting time for a VM apart from
  the summed run time (a running test run or job grows), and "Reserved capacity" (`consumption.reserved`): a note
  without numbers that the reserved vCPUs and memory of the USD equivalent - the one place their vCPU-hours and
  GiB-hours stand, the hub's `vcpu` and `memory` quantities, never computed by the web - are a reservation, not use,
  with "not measured" for the use inside test VMs and unmeasured work VMs; "loading" or "could not be read" until the
  events are known, never 0. A test run's size shows the cores and memory of the hub's `sizes` (the size's name alone when they do not
  name it; "dedicated Mac" only for a job of a Mac). The tab
  reads at most ten pages of these events (`consumption.machines-cut`): when older ones remain, a line says that
  the figures of the test runs, the jobs and the work VM and Mac runtime miss them. While it is open the tab shows its task and these events as a paged list (section 2.3), so
  live test runs and jobs reach it and the event store keeps them before everything else; when the store drops some
  all the same, a line says so (`consumption.machines-evicted`, "Reload" reads them again). Each opening, "Reload"
  and a resync read anew. A count whose noun changes with the number names it first ("requests: 4", "test VMs: 1",
  "error: 2"), so any number reads right.
- **Per model** (`consumption.models`): tokens, requests and comparison value of each model; "Model not reported" for
  what no model was reported for.
- **Per session, work VM, test run and job** (`consumption.breakdown`, windowed list `task.consumption`, one order
  newest first: a session by its creation, a work VM by its newest measurement, a test run and a job by its request,
  the key breaking a tie): role (main session or subagent and its level), model, state, runtime, USD equivalent,
  tokens, comparison value, CPU and memory per session, and the Claude subscriptions that served it
  (`consumption.session.subscriptions`, ADR-103 §5): each named - an own record as "My subscriptions" names it (the
  records are opened once, only when an own record served a session), a further one of another owner
  "Shared subscription (ID: …)" (ADR-703 §6, ADR-754 §9, by its `primary` flag, no list read), another person's own one "Subscription of <person>", never by its ID - with its tokens and the four counts, requests, its share of the session's tokens, its first and
  last use and "(in use now)" for the current one;
  "now on no subscription (<access>)" for a session on an API key, the platform or not started; the tokens no
  subscription holds; "not reported by the hub" from an older hub; measured runtime, CPU and memory per work VM; per
  test run and per job requested at, waiting, run time, result and reserved size (cores, memory; "dedicated Mac" for a
  job of a Mac). When the hub cut the list (1000 rows) a line says so; the summary covers all.

The tab "Costs" is the one place of the charges (their total, per session the token and runtime charges, per
person; [ADR-642](../adr/642-every-view-in-one-place.md)).

### 5.2d History (`/o/:org/t/:task?tab=history`, tab History, ADR-455 §1)

Who changed which field of the task when, old → new, oldest first (`ui/task-tabs/history/`, `core/tasks/history.ts`).
Not a store of its own: the join of the task's audit rows (`GET /v1/orgs/{org}/audit?task=`, paged back to the start, at
most 20 pages of 200 rows) and its verified `task.meta` and `task.fields` events
(`GET /v1/scopes/{wg}/events?kinds=task.meta,task.fields&task=`, at most 20 pages). When a source has more pages than
are read, the tab names it and how far it read: "Only the newest N audit rows of this task were read …" and/or "Only
the newest N sealed field events of this task were read …". The entries are a windowed list (list `task.history`,
ADR-086). A refused audit read (for example `403`) is the reason with "Try again". Entries: created, captured or imported
(`task.create`, with the initial status – to do when captured, else in progress – and the initial urgency, person and
topic of a newer hub; an older task shows them as "not recorded"),
status, urgency, person and topic (`task.fields` rows: the new value, the old one is the previous value), closed (the
status becomes completed unless it was already), reopened (a status leaving completed), links added and removed (`task.link`, `task.unlink`), and from the events title, description, GitHub
organisation and repository, every custom value (named by the topic's definitions) and the labels. Each entry names
who (a person from the member directory – for an agent account the person behind it, marked "by agent" –, for an agent
session the person whose instruction it followed when the hub names one (`on_behalf_of`, marked "by agent"), else "An
agent", a device, the platform) and when; entries of the same moment keep the order of their sources, the initial
values of a creation first. An event the browser holds no key for, or whose body does not fit the contract whole,
shows as "locked", never as empty, and the next readable event of its kind names "locked" as the old value of what it
holds. A live change of the task reads the audit again without throwing away the reading that runs: each one answers,
and the newest started one wins. The hub's own status changes
(a prompt that starts or reopens a task) arrive as `task.fields` rows and read like any change. A link names the other task by its number; the other task
of a link row that the browser has not loaded is looked up once (`GET /v1/tasks/{task}`, at most 50 per history), and
one the hub refuses (`not_found`, `forbidden`) reads "a task you cannot read".

### 5.2 Chat (`/o/:org/t/:task?tab=chat`, tab Chat)

- When the main session failed with `model_access_unavailable`, the task's owner sees a card "Connect your Claude
  subscription – the task continues by itself once it is connected" that leads to the connection (§8.2); others see
  that the owner was asked. The hub continues the task when a model credential is stored (ADR-079 §4, E-05).

- Timeline from events of the wg scope filtered by `task` (`GET /v1/scopes/{wg}/events?task=…` + SSE), ordered by
  `(ts, scope_seq)`:
  - `prompt` – right-aligned bubble with author name; plain text (not Markdown) whose bare `http(s):`/`mailto:` URLs
    are links (§2.1 rules); a prompt whose body carries `channel: "telegram"` is marked "via Telegram" next to the
    author (ADR-706, §8.4) only when its verified author is an agent (the author kind the reader's event check,
    `checkEvent`, determines); a prompt a person signed is never marked, whatever its body says - the rule of the
    runner's sender line (`via_agent`), kept in one place (`web/src/core/chat/channel.ts`) for both looks of the chat;
    below it the prompt's attachments (ATT-01, ADR-109): an image
    (PNG, JPEG, GIF, WebP) fetched, checked against the reference and opened at once and shown as a picture
    (`data:` URL, the CSP stays `img-src 'self' data:`), a click toggles full size; every other file as a named entry
    with its size that fetches, opens and saves the file when clicked; a file that cannot be opened says so.
  - `session.output` – Markdown (§2.1 rules), per session; subagent outputs are indented with the subagent label.
  - `session.tool` – collapsed row "Read src/app.py", "Edit …" (expand: input/result summaries, error flag).
  - `operation.params` / `operation.result` + `operation` rows – inline card with type, state badge (live), and
    result links (PR URL, commit SHA, comment URL, issue number and URL, connected login); duplicates show
    "duplicate of …" linking the original. Listed issues and pull requests (`github.list_issues`,
    `github.list_pull_requests`) show number (linked), title, state, draft and labels, with "more on page n" and
    the size-limit notice; a read issue (`github.get_issue`) shows title, author, state reason, its text and its page of
    comments; `github.update_issue` shows the new state and reason (KOR-25), `github.update_pull_request` the pull
    request (linked) and its state (HOT-30). Texts from GitHub are untrusted: they are
    rendered only as text (never as Markdown or HTML), and only `https:` URLs become links.
  - `session.file` – "Changed `path`" with an expandable patch (monospace, no syntax highlighting dependency). The
    patch is rendered only while expanded and at most 20 000 characters at a time ("Show more"). Two or more
    consecutive `session.file` items of one session are one row "N files changed" with the time span (HOT-05); it
    expands to the list of files, 50 at a time ("Show more files", at most 200 rendered; beyond that the first files
    give way behind "Show previous files"), each with its own expandable patch.
  - `session.hook` with `deny` – muted row "Blocked: <tool> (<reason>)".
  - `session.status` errors and task/session state changes – system rows.
  - `session.status` `waiting` (KOR-25, `03-api.md` §10) – a card for the task owner only: "waiting for the GitHub
    connection" with Connect (device flow or existing token, §8.1) right in the card, or "Allow repository
    `<owner/name>` for this workgroup" with the allow action for users who may write the workgroup settings. It shows
    only platform text and the checked repository name, never text of the session, and disappears once the condition
    is met (GitHub connected, repository allowed), the operation is registered or `until` has passed.
    `waiting_for` `github_access` (KOR-65, ADR-077): "GitHub access needed for the repository" with the one next step
    of `next` – Connect right in the card (`connect`), a link that opens GitHub in a new tab (install the GitHub App
    for the owner, request the organisation's approval, authorise SSO, open the repository), or the pre-filled token
    link plus the token way (`new_token`); a new connection does not end it, the registered operation does.
  - Countdown summaries (§4.4).
- Long prompts, messages, patches and tool inputs/outputs show 20 000 characters at a time ("Show more") with
  "Download the full text" (§12.4); a tool row renders its details only while expanded; the Markdown of a message is
  built only once its row comes within one screen of the viewport (before that: its first line).
- Long chats (HOT-05, ADR-086): the timeline is a windowed list (§12.4) in follow mode at the end: 100 rows at first,
  "Show earlier items" adds 50, at most 150 rows are rendered. While following, the window keeps its first row as new
  items arrive and drops the oldest rows beyond 150; once a move drops rows at the newest end, the window is anchored
  (new items stay hidden behind "N newer entries – show"). "Jump to the latest item" returns to 100 rows at the end
  and scrolls to and focuses the last row. Rows are memoized on their content, so a new event renders only the new
  row; rows off screen skip layout and paint (`content-visibility: auto`; rendered rows stay in the accessibility tree
  and in the browser's find-in-page, which does not reach rows outside the window, closed details or text beyond the
  shown characters). The chat reads the newest page of its events when it opens; when the window reaches the oldest
  loaded item and the hub has older events, "Load more" reads the next older page (never all pages). The session
  detail's chat (§5.5) is the same list. Kinds
  with a verified body but without a renderer are skipped and do not break a run of file changes; an event kind the
  client's kind matrix does not know yet stays the neutral row "Unverifiable item (kind_not_allowed)". The
  reader writes settled events to the store at most once per frame (16 ms), so a burst of thousands of events costs
  a few store updates.
- Input: only here, only for `task:write`. Send = `prompt` event via `POST /v1/tasks/{task}/prompts`. While the main
  session is `working`, input stays enabled (prompt is queued by the session). A **Stop** button (`interrupt`) and a
  menu **End session** (`stop`) are shown while the main session's row offers them (`session_row.controls` of the hub:
  `interrupt` while it is `working`, `stop` until it begins to end; `POST /v1/sessions/{id}/control`). "Close task"
  (`POST /v1/tasks/{task}/close`) in the task menu. The task page offers its actions - "Close task", "Rename" of the
  agent, the GitHub identity, the profile ("Change"), the working modes and "Start agent" - only where the hub's
  `task_row.actions` names them (by the task's state; contracts/changes/TASK-SESSION-FACTS.md) and the user is a writer
  by the verified log (zero trust: both must hold). The runtime of the task and of each session is the hub's
  (`runtime_ms`, or the clock from `runtime_since` while it runs), the role badge of a session its `effective_profile`.
- Read-only users see no composer and no control buttons; a notice "You have read access" is shown.
- **Queue (KOR-46, ADR-083 §3)**, above the composer for every reader: `GET /v1/tasks/{task}/queue`, reloaded when
  the task's prompts, sessions or the task change. "N instructions waiting" (none: nothing shown), the waiting prompts
  in event order with the sender's name ("you", "<name> (through their agent)") and their state: waiting, "waiting
  for the device" (the session's device is offline) or "being withdrawn". A prompt the hub marks `undelivered` (still
  waiting 5 minutes after it was received) gets a line "Not delivered to the AI for over 5 minutes: <reason>" - the
  device is offline, the session holds its instructions on purpose (a model-quota wait, a credit or budget stop),
  another turn of the session is still running, the session is paused and has not been resumed, the session is still
  starting, its device has not delivered it, or the session is stopping. Writers see **Withdraw** on their own
  waiting prompts (`POST /v1/tasks/{task}/prompts/{event}/withdraw`; `peer_outdated` reads "the device has to be
  updated first"). The prompt bubble shows the outcome of a withdrawal: "Withdrawn", "Being withdrawn" or "Could
  not be withdrawn: it had already reached the AI".
- **Triggered by**: operation cards and the operation drawer, and session rows of the Sessions tab, name the person
  whose instruction they follow from (`triggered_by`), when the hub reports one.
- Usage strip (per task): tokens (input, output, cache), cost with basis label ("provider", "list price",
  "subscription equivalent"), context-window percentage of the main session - every figure the hub's task totals
  (`task_usage`, 03-api.md §4.6: the same figures as the summary of `GET /v1/tasks/{task}/consumption`, §4.11, from one
  hub function), computed by the hub once per change: `usage` of the task answer the chat reads (when it opens and
  after a reconnect) and `task_usage` of the `session` frame after each usage item and of the frame that creates a new
  main session (the context share then becomes unknown until that session's first request). The strip reads nothing itself and
  never the consumption answer; the newer totals win when an answer and a frame cross. The web sums nothing. Until the
  totals are known the strip says the usage is being read, or that it could not be read when the chat's read failed
  or brought none; totals once shown stay after a failed re-read. With totals that name no basis (no counter yet) it
  says there is no usage yet.

### 5.3 Sessions tab

Tree of sessions (main session, subagent children by `parent_session_id`, any depth, ADR-088) with state, device, model,
usage; each node links to `/o/:org/s/:session`. The tree is flattened depth first (the depth indents a row) into a
windowed list `task.sessions` (100 rows at first, 50 per move, at most 200 rendered); one selector delivers the task's
sessions and their usage, rows are memoized. The reachability of the sessions' devices is read once for the list
(`useDevicePresence`: pages of the device list until every shown device is found, the list ends or the hub's cap of
10 000 is read), not per row. Every row, and every node of the situation view's agent tree (§4.0), shows the role of
the session: the name of the rights profile it works with (its own, else its parent's, else its task's; a built-in role
in the catalog's words; nothing without a profile, KOR-51, ADR-094 §7). The tab is the start tree of the task (rule
E-61, ADR-715): every row also shows when the session started and how many subagents it started; above the tree a link
"Who started whom in the organization" leads to the same view at the scope of the organization (§5.3a).

Below every session that has not ended (`stopping`, `stopped`, `failed` have none), a subagent's as well as the main
session, is the button "tmux starten" (KONZEPT E-56, change of 2026-12-04; ADR-544 section "Change of 2026-12-04";
`TmuxButton`): a link `dfx-agent://open?task=<task>&session=<session>`, outside the row's link to the session detail.
The handler that `agent-platform window install` registered on the person's Mac opens Terminal attached to that
session's Claude Code; the hub decides read or write there. When the browser keeps the focus for two seconds after the
click (no handler took the link), the row says: "Kein Terminal aufgegangen? Einmal auf dem Mac im Terminal ausführen:
agent-platform window install". The browser asks once whether it may open such a link, and macOS asks once whether
"DFX Agent Link" may control Terminal; a refused one is said by the handler itself in an alert (ADR-544, "Change of
2026-12-04" item 5), not by the page.

### 5.3a Who started whom (`/o/:org/starts`, [ADR-715](../adr/715-who-started-whom.md))

A page of the category "Tasks": a tree from the creator of each task over the task's main session down to every
subagent, at any depth. A line from a node down to a node below it means that the upper one started the lower one. The
creator is the one the hub names for the task (the session that captured it with `person.request`, else the author of
its first `task.meta` written by a person or an agent): a creator's session the user reads (the asking session,
labelled "Session that asked a person", or an orchestrator, labelled "Orchestrator") is itself a node and the tasks it created hang below it; otherwise the agent or the person is a node at
the top, named as everywhere (§7.1, ADR-073: "Agent of <name>", "Name not known yet", the ID never as the main line), or "Creator not recorded". Each session shows exactly its short ID (the first two groups
of the ID), its model (the name in a badge whose colour follows the model family – colour and name, never colour
alone), its start time (§12.4) and how many sessions or tasks it started; a task's main session also its title (a link
to the task) and the pin. The header names the time of the data and the number of sessions, in total and per model.
Structure only: no prompt, answer, brief or tool call.

The tree comes from one read (`GET /v1/orgs/{org}/session-starts`, 03-api.md §4.6; never one request per session; the
titles come from the event reader as in the task lists). The order is the hub's: the tasks the user pinned first, then
the latest activity. A pin (`PUT`/`DELETE /v1/tasks/{task}/pin`) is stored on the hub for the person (rule E-50) and
holds in every browser; the top nodes follow the best placed task each holds, also below an orchestrator. The page shows
the read as it is, with the hub's figures of the head (`totals`, also over sessions a cut answer leaves out; owner rule
2026-12-10: no live session is merged into the tree, nothing is counted in the browser). Live: a session the read does
not show that reached the browser after the read was sent (a new session, also of a task created since) or a changed
model of a shown one reads the tree again at most once per window of the
monitoring overview after the last read (§9.1, `RELOAD_MS`, 15 seconds), also after a read that failed. The rows are a windowed list
`starts.tree` (100 rows at first, 50 per move, at most 200), indented by depth up to four levels (deeper rows name their
level). The tree of one task is its tab "Sessions" (§5.3, the same view at the scope of the task); a task's title links
to the task. View type of the UI health report: `starts`.

### 5.4 Operations tab

`GET /v1/tasks/{task}/operations`, newest first; detail drawer shows transitions, decrypted params and result, with
the same readable views of issue and pull request lists and of a read issue as the chat card (§5.2).
The rows are a windowed list `task.operations` (100 rows at first, 50 per move, at most 200 rendered); older pages
(50 each) are loaded by "Load more" when the window reaches the loaded end. One selector builds the views of the task's
operations (memoized per row and per operation's events). The detail's params and result are pretty-printed JSON,
clipped to 20 000 characters with "Show more" and "Download" (`operation-params.json`, `operation-result.json`), built
only while the detail is open.

### 5.4a Test runs and logs (KOR-43, ADR-080)

A `test.run` event is a chat card: kind, command, state (running, passed, failed, error, timed out, cancelled), exit
code, duration and start time of its VM, the summary ("Tests: 3 failed, 12 passed"), the tail (collapsed) and "Open
log"; the operation card of `test.run` shows the summary and "Open log" on the tab "Operations" only, the conversation
shows them once, in the run's card (ADR-642 §3). `workvm.run` items whose job kept a full log offer
"Open full log". The work VM panel of a session shows the state, size and runtime of its work VM; its runs and test
runs are the items of the session's chat, their one place on the page (ADR-642). The log viewer reads
the log's manifest and its chunks on demand (`GET /v1/tasks/{task}/logs/{object}` and `.../chunks/{index}`, 256 KiB of
output each), checks that the manifest's `ref` and object are those of the event that named it, opens each chunk
with the workgroup key of the manifest's epoch (`src/core/crypto/runlog.ts`, `04-crypto.md` §4.12), shows a window of
lines (never the whole log in the page), jumps to the end and downloads the whole log as a file chunk by chunk. A
truncated log says how much was kept. A work VM that starts implicitly (`workvm.state` `starting`) counts down like an
open `workvm.request`; a stopped one (paused session) reads "stopped – starts again on the next use".
A run whose own last event still says running while its operation is `failed` with `device_failed` is shown
cancelled with "Reason: the device failed" / "Grund: Gerät ausgefallen" (the hub cannot write the encrypted run
event; the operation state wins, ADR-087 §5).
An ended test run and an ended `workvm.run` job of a work VM (not of a dedicated Mac, which records none) offer their
memory timeline (JOB-TIMELINE, 08-monitoring.md §4.1) on their chat card, where the session page shows its runs
(ADR-642): a button opens it below the card and only then reads it
(`GET /v1/monitoring/job`, rights of the session's workgroup): the hub's peak, highest pressure and most cores
(`summary`, E-58), a marker when the OOM killer ended the job, the charts of the job's bytes with the VM's MemAvailable,
of the VM's memory pressure (percent) and of the cores the job used; a missed point is a gap, never 0. A job without a
timeline yet (it reaches the hub a few seconds after the end) gets a note and the task tabs' "Reload".

### 5.4b Platform browser (KOR-44, ADR-085)

A `browser.state` event is a chat card: state (starting with the countdown to the 10 s target and "delayed" with the
real step after it, open, restarted, closed with its reason), the current URL, the number of actions, the start time
of its VM and **"Watch live"**, which opens the session's **Browser** tab. The operation cards of `browser.open` and
`browser.close` show the browser ID and the result. The Browser tab of the session detail (§5.5) shows:

- the **live picture**: while the tab is open the stream watches the session (`browser=<session>`, `browser_kbps`);
  each `browser_live` frame is opened with the workgroup key of its epoch (`src/core/crypto/browserframe.ts`,
  `04-crypto.md` §4.13); frames of another browser session than the newest open one, older ones and foreign ones are
  dropped, a frame older than 30 s shows its age, the picture is scaled to the width (phones included)
  and labelled "Live" with its age; without a live frame the newest recorded picture is shown, labelled with its time;
  watch only – no input of any kind reaches the page;
- the **bandwidth choice** "Economical" (250 kbit/s), "Standard" (1000, default) and "Sharp" (3000), kept in the
  browser (local storage) and sent as `browser_kbps`;
- the **action record**: the session's `browser.action` events, newest first, loaded page by page
  (`GET /v1/scopes/{wg}/events?session=…&kinds=browser.action`) and shown in a window (never the whole record in the
  page): time, tool and action, target, typed text (masked for passwords), URL, title, result or error, notice, and the
  picture after the action (decoded only for rows in view); live entries arrive as `browser_action` frames (not
  replayed on reconnect: the tab pulls the newest page again);
- the note that the free browser of the work VM (`workvm_browse` and scripts) is neither recorded nor live (E-09).

- Tabs: **Terminal**, **Chat** (outputs of this session only), **Children**, **Browser** (§5.4b, KOR-44). The Terminal
  tab of a recorded terminal is gone with [E-46](../KONZEPT.md#e-46) (the session view shows the text log); the
  description below is kept as it was built, and its read-only rules (no input, the label) are removed by
  [E-52](../KONZEPT.md#e-52) (changed 2026-12-02): nothing forbids typing into a session's terminal any more.
- Terminal: `@xterm/xterm`, cursor hidden; selection + copy allowed. Size from the asciicast header (`cols`/`rows`, 160 × 48 by
  default); `addon-fit` scales the font to the container width; on narrow screens the terminal scrolls horizontally
  instead of reflowing (no resize is ever sent).
- Data: on open the newest page of `GET /v1/scopes/{wg}/events?session=…&kinds=session.terminal&before=…` (newest
  first, old-hub fallback, §2.3), live via SSE `terminal=<session>` (max 3 watched sessions); the view registers the
  session as shown. Chunks are applied strictly in `scope_seq` order; a gap triggers an ascending pull of at most 3
  pages before further rendering – a longer gap (or a `resync`) reads the newest page again. Chunk lists grow by push
  (no copy per chunk); Follow keeps the newest 8 MiB of output, older output stays on the hub and is read again on
  demand, never lost.
- Modes: **Follow** (default, live tail; xterm scrollback 10 000 lines) and **History** (a window over the loaded
  output, at most 16 MiB: "Load earlier output" reads the previous page newest first; a time slider replays up to the
  chosen offset – at most 2 MiB from a chunk boundary – into an off-screen terminal, then shows it; playback
  1×/4×/16×).
- An orchestrator on DFX hardware (KOR-57, `11-agent-access.md` §11, ADR-082 §6, ADR-432): for the task owner of a
  running main session (the hub's `running` of the session row, TASK-SESSION-FACTS; a row of an older hub without it
  counts as not running) the header asks `GET /v1/sessions/{id}/orchestrator`, again whenever the session's state
  changes, and offers "Make this session an orchestrator" / "Diese Session als Orchestrator" only when the hub says
  `available` (the owner's private organization, a platform device; the hub refuses a `starting` or `suspended`
  session with `not_running`); a session that is an orchestrator already says so. The dialog (loaded when it
  opens) asks for the session's keys, checks `device_sig` and the fingerprint under the device key of the verified
  platform log (`pairing_mismatch` otherwise), names the session, its device and the full access, says "It becomes one
  of your orchestrators. Your other orchestrators stay connected." (it names no orchestrator to replace, ADR-432), runs
  the pairing-tagged passkey ceremony and the confirmation of §8.3, sends the signed handover and waits for the
  session's claim (connected / failed).

### 5.6 Pull requests and "Fix conflicts" (KOR-48, ADR-084)

- **Links.** A pull request belongs to a task through a link: the device registers one after
  `github.create_pull_request`, a person links one by its address. `GET /v1/workgroups/{wg}/pr-links` (`?task=` for
  one task; newest first, 100 per page, "Load more") lists `{epoch, tag, sealed, task_id, session_id, linked_by,
outcome, outcome_at}`; a row without `outcome` and `outcome_at` (the form before contracts/changes/PR-LINKS.md) is
  refused; the browser opens `sealed` with the workgroup key of the row's epoch, bound to the row's workgroup, epoch, tag,
  task and origin (`device:<session_id>` / `user:<linked_by>`), and recomputes the tag (04-crypto.md §4.11a). A
  row without a body (older runner), without the epoch's key or whose body does not open is shown as "Pull request
  (details unavailable)" with its task (`core/pulls/links.ts`).
- **State.** Repository, number and state are read by a device: device request `github.pull_status` to the device the
  hub prefers (`GET /v1/me/devices?purpose=pull_status&wg=…&task=…`, rule E-58: the task's device, else a device of
  the workgroup, online ones first; a central executor assigned to the workgroup that takes device requests, online
  or not, takes the place of a platform device, also where none was preferred, while a device of an organization that
  would be preferred keeps its place, `03-api.md` §4.1, ADR-538 step P1; one whose keys the verified logs do not
  confirm is not used), with every pull
  request of the view batched into one request
  (≤ 50, one request at a time; the task is named when the batch has one, `core/pulls/status.ts`). Rows show open /
  draft / merged / closed and, for an open one, "Conflict" (`mergeable: false` alone), "Being checked"
  (`mergeable: null` – never "No conflict"; read once more after 10 s by itself, then "Check again") or "No
  conflict"; the link to GitHub (https only) and the task. `github_not_connected` offers "Connect GitHub" in the row
  (§8.1, E-05); other failures show their reason and "Check again". A pull request whose head is in another
  repository (a fork) says that "Fix conflicts" is not available. A link the hub knows as merged or closed (its
  `outcome`, reported by the device that registered it; [KONZEPT E-58](../KONZEPT.md#e-58)) is shown as "Merged" /
  "Closed" with the address on GitHub and is never read by itself (`core/pulls/view.ts` `displayOf`, `ended`);
  "Check again" still reads it.
- **Fix conflicts** (users with `task:write`, only for a conflict in the same repository) posts the fixed platform
  instruction v1 (`core/pulls/instruction.ts`, equal to `agent_platform/pulls.py`) as an ordinary prompt to the
  linked task (`POST /v1/tasks/{task}/prompts`), so the task's own conversation resumes (ADR-072). After the send it
  records the person's request as the task's `asked` involvement (`POST /v1/workgroups/{wg}/pr-involvement`, ADR-650);
  a refusal of that record never fails the send.
- **Who worked on it** (ADR-650, `ui/pulls/Involved.tsx`, `core/pulls/involvement.ts`): in every row, on request,
  every task and session that took part in the pull request (`GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`
  under every epoch the browser holds, rows and links opened and bound like links): one row per task (at most 100) with
  its title (the row's own task as "The linked task", its title stands in the row already) and one line naming each
  session that took part (and every main session) with kind, model and roles with their times - "Review 1", "Review 2"
  per reviewing session, "Pushed after a review" - then a person's entries and how many further sessions of the task
  took no part ("N more sessions of the task took no part"). Rows and links that do not verify are counted, never
  shown; a list the hub cut, or more than 100 tasks, says so; a failed read can be repeated. "Who worked on a pull request?" of the workgroup
  view shows the same for any pasted address, also of a pull request without a link, and says when no task or session
  of this workgroup worked on it (the tool's `pr show` reads every workgroup the person may read), or that the hub does
  not record it yet (every read answered `404`).
- **Auto-merge** (ADR-695 §10, `ui/pulls/AutoMerge.tsx`, `core/pulls/autoMerge.ts`): a row whose link carries the
  hub's `auto_merge` (`pr_link_auto_merge`; a hub before it sends none, a malformed one refuses the row) shows the line
  "Auto-merge: <state> – <reason>" exactly as the hub decided it - the state (waiting, merging, merged automatically,
  stopped) or, without one, the setting (on, off, as the task), the reason of the closed list
  `enums/auto-merge-reasons.json` in the user's language (for example "release branch, a person merges it",
  "protected path, a person merges it", "the A38 guard is not green") and the refused attempts of the head. The line
  is left out for a link that only follows its task (`inherit`) while the hub has it not in effect and gives no state.
  Writers of the workgroup get "Auto-merge settings" in the row of an open link, closed until asked for (C6): on,
  off or as the task (the working mode `auto_merge`), the optional extra conditions (GitHub approvals of the head 0-10,
  at most 20 named checks one per line, a quiet time after the last push of 0-1440 minutes; an out-of-range field is
  named and nothing is sent), and the sentence that the platform never merges into staging or main nor a change of a
  protected path. "Save" sends `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge {setting, conditions}` and
  the row shows the hub's answer; a refusal is shown in words. The browser computes neither `effective` nor the state
  (E-58); the agent tool's `pr auto-merge` and `pr show` set and show the same. The working mode itself is chosen in
  the task form's field "Working modes" like every mode of the catalogue (never preselected).
- **Feedback.** "Conflicts fixed, branch updated (merge commit …)" once the task's verified operation events hold a
  succeeded `github.push` to the pull request's head branch of a commit made by `github.commit` with `merge: true`
  (`core/pulls/fixed.ts`); the state is then read again until it shows the merge commit as head.
- **Review verdict.** "Review passed on …" / "Review rejected on …" with the short head from the newest succeeded
  `review.verdict` of the task on that pull request (repository and number of the device's result,
  `core/pulls/verdict.ts`); when GitHub reports another head now, the row adds that the verdict does not cover the new
  commits. Read from the same operation events as the feedback, no further hub request.
- **Where.** The workgroup view `/o/:org/pulls` (default workgroup) and `/o/:org/w/:wg/pulls` with a workgroup bar,
  the page "Pull requests" of the category "Tasks" (its sub-navigation; on phones the bar's Tasks, then the
  sub-navigation, ADR-642); the task tab "Pull requests"; in the situation view
  (§4.0) an entry whose task has links shows a compact line per pull request with "Fix conflicts" (states read only
  for the entries on screen). Whether a task has links, and how many, the hub says on the task row (`pr_links`,
  `pr_open`): the entry loads only its task's own links (`?task=`, again when either number changes, so a link that
  ended shows its outcome at once) and never reads the
  links of the whole workgroup to filter them (`ui/screens/home/PullLine.tsx`). "Paste a pull-request address" (`https://github.com/<owner>/<repo>/pull/<n>` or
  `<owner>/<repo>#<n>`, writers) looks the pull request up under every epoch the browser holds first: a linked one
  is shown with its task and nothing changes; else `POST /v1/workgroups/{wg}/pr-links` under the current epoch. A
  person's link can be removed ("Unlink"); a device's link stays.
- **Volume** (ADR-086 §1): the rows of the view and of the tab are windowed lists (lists `pulls` and `task.pulls`,
  50 rows added per move, at most 200 rendered; only rendered rows read their state) over the hub's cursor pages
  ("Load more"). A situation-view entry names at most 3 links of its task and counts the rest of the hub's `pr_links`
  with a link to the task's tab; the task choice of "Paste a pull-request address" offers the first page of the workgroup's tasks (50).
- Test IDs: `pulls.screen`, `pulls.level`, `pulls.item` (`data-pull`, `data-state`, `data-conflict`), `pulls.state`
  (`data-at`: the hub's time of an outcome),
  `pulls.conflict`, `pulls.github`, `pulls.task`, `pulls.fix`, `pulls.fix.sent`, `pulls.recheck`, `pulls.fixed`,
  `pulls.fork`, `pulls.connect`, `pulls.unlink`, `pulls.unavailable`, `pulls.more`, `pulls.link.input`,
  `pulls.link.task`, `pulls.link.submit`, `pulls.link.created`, `pulls.link.exists`, `pulls.link.invalid`,
  `pulls.list`, `task.pulls`, `attention.pull`, `attention.pulls.more`, `attention.fix-conflicts`; ADR-650:
  `pulls.involved.open`, `pulls.involved` (`pulls.involved.task` with `data-task`, `pulls.involved.own`,
  `pulls.involved.task-link`, `pulls.involved.line`, `pulls.involved.none` with `data-older`,
  `pulls.involved.truncated`, `pulls.involved.unverified`), `pulls.involved.loading`, `pulls.involved.error`,
  `pulls.involved.lookup` (`.input`, `.submit`, `.invalid`).

### 5.6a CI (`/o/:org/t/:task?tab=ci`, one head: `?tab=ci&run=<run>`, [ADR-691](../adr/691-ci-check-page.md))

- **What.** The checks of `.agent/ci.json` that the platform's own CI ran for the task's pull request heads
  (spec 16 §18.1): one block per head (run), newest first, with repository, number and the first 12 characters of the
  commit, the run's state (red as soon as one check is red, green only when every check passed, else in progress) and
  when it was queued; per check its name, state ("Waiting for Review 1", queued, running, passed, failed, timed out,
  cancelled, error, superseded) with the reason, exit code and test counts, start, duration and "Open log" once it
  ended (the log viewer of §5.2, text only, one page at a time). There is no live log: a running check shows "After
  the end". An ended check that names its job (`job_id`) also offers the job's memory and CPU timeline below its row
  (JOB-TIMELINE, 08-monitoring.md §4.1), like the card of a test run (§5.4a): the tab is the check's one place for it.
- **Source.** The verified, decrypted `ci.check` events of the task (`core/ci/checks.ts`): the newest four pages of the
  kind for the task (with `ref` = the run for one head) are read when the tab opens, the live channel adds the rest. A
  body that does not follow `body_ci_check` is left out; a later body of a run that names another head is left out.
- **One head.** `?tab=ci&run=<run>` (a UUIDv7; anything else is ignored) shows that run alone with "All runs of this
  task"; the CI controller gives this address to every status of the head's checks (`agent/ci` and each
  `agent/<name>`). An unknown run says so. A restarted
  controller follows a head again under a new run: the list shows the newest run of each head by the same device (a
  run of another device never replaces one), and an older run reached by its address - its pages are read together
  with the task's newest - says it was replaced and links to the newest (`ci.run.replaced`, `ci.run.newest`).
- **Untrusted content.** Repository, check name, commit and codes are checked against the contract's patterns and
  closed lists; everything is rendered as text, nothing from a pull request becomes markup or a link.
- **Volume** (ADR-086): the runs are a windowed list (`task.ci`, 20 rows per move, at most 100 rendered); the checks
  of one run are at most 20. The view type of the UI health report is `task.ci` (`contracts/enums/ui-views.json`); the
  volume gate measures the tab and the list (`e2e/volume/task-tabs.spec.ts`, one run per round of the volume task).
- Test IDs: `task.ci` (`data-status`), `ci.runs`, `ci.run` (`data-run`, `data-state`), `ci.run.head`, `ci.run.state`,
  `ci.run.open`, `ci.run.replaced`, `ci.run.newest`, `ci.all`, `ci.check` (`data-check`, `data-state`, `data-failed`), `ci.check.state`,
  `ci.check.reason`, `ci.check.exit`, `ci.check.summary`, `ci.check.started`, `ci.check.duration`, `ci.check.log`,
  `ci.loading`, `ci.empty`, `ci.failed` (the shared `LoadError` of §12.6 with its "Try again").

## 6. Whiteboards and notifications

### 6.1 Whiteboards

- Locations: org level (`/o/:org/whiteboard`), workgroup level (`/o/:org/w/:wg/whiteboard`), task level (task tab).
- List: entries newest first (`GET /v1/whiteboards`), decrypted latest text (Markdown), author, updated time,
  "edited" marker.
- Create/edit/delete only with the right of `04-crypto.md` §4.3 (org level: admin; wg/task level: wg write). Create
  form has an optional checkbox **"Notify participants"** (sends `notify:true`, `03-api.md` §4.9).
- History drawer: the versions (`GET /v1/whiteboards/{entry}/history`) newest first with author and time, diff to the
  previous version (line-based, client-side).
- Volume (ADR-086 §1): the board selects only the `whiteboard.*` events of its scope (chat traffic in a workgroup
  scope does not re-render it). Entries are a windowed list (`whiteboard.entries`, newest first, 40 rows at first,
  20 more per move, at most 60 rendered), rows memoized on their content, the Markdown parsed only near the viewport;
  the board reads its events (newest 10 pages) and the first page of rows (`limit=200`); older pages of rows only via
  "Load more" (`before=<next_before>`, ADR-086 §2), never all pages in a loop. An entry known from its events but
  missing from the rows read so far counts as unlisted (`event_conflict`) only when every page is read or the hub
  received its creating event strictly (ms) after the `created_at` of the oldest row read (the hub orders rows by
  `created_at DESC`); otherwise it is shown from its verified events. The history reads pages newest first
  (`limit=50`, then `before=<next_before>` via "Load more"); a hub that refuses `before`/`limit`
  (`400 request_invalid`) is asked once more without them (whole history, capped) and remembered per client. The
  history is a windowed list (`whiteboard.history`, newest first, same sizes); each version's diff is collapsed
  ("Show changes") and computed only when expanded; it shows only the changed hunks with 3 lines of context under
  `@@ -a,b +c,d @@` headers and is clipped at 20 000 characters ("Show more", "Download").

### 6.2 Notifications

- Bell with unread badge: the hub's count (rule E-58) – `unread_notifications` of `GET /v1/me`, then the `unread` of
  each SSE `notification` frame and of the answer of `POST /v1/notifications/read`, the latest of them; the client
  counts nothing itself.
- Center (`/notifications`): newest first, content-free texts built client-side from kind, the hub's `detail` (the
  hub splits the reference once, 03-api.md §4.9; the client reads no `ref`) and decrypted target names
  ("New whiteboard entry in workgroup X", "Task Y is waiting for you", "Task Y failed", "Z accepted the invitation",
  and, for rows of the retired kind `rotation.required` that the hub no longer creates (ADR-058 §3), the neutral
  "Access in X is being updated"; `task.attention`: "Task Y needs your decision" / "Task Y is stuck" with the reason
  from the detail, KOR-39; `device.needed` to admins: "Workgroup X in Y needs a computer – assign one", to the devices
  screen; `operator.request` to operators, account level: "Organization <id> has used up its credit and requests
  more" / "… waits for access to the platform's computers", ADR-079; `model.switched` to the task's owner: "Task Y:
  model switched: own subscription → DFX access over OpenRouter (own subscription used up until 14:05)" from the
  detail `{from,to,until}` (access values `subscription` – "own subscription" / "eigenes Abo" –, `operator` –
  "organization's subscription" / "Abo der Organisation" –, `api_key`, `platform`; without a detail: "Task Y: model
  switched"), to the task, ADR-081 §5); click marks read and navigates to the route of the hub's `target`
  (`task.attention`: to the situation view entry); only a support person who is no member of the row's organization
  (membership as the client verified it from the signed log) opens the support area instead – the one check that stays
  in the client; "Mark all read".
  The rows are a windowed list (ADR-086 §1): 100 rows at first, 50 more per "show older" or loaded page, at most 200
  rendered; older pages come from the hub (`before` cursor) only through "Load more", offered when the window reaches the
  loaded end. The names of all rows come from one selector of the list.
- Toasts for live notifications (auto-dismiss 6 s, accessible live region).
- `prompt.waiting_for_device` (KOR-46): "Your instruction in task Y waits for the device of its session", opening the
  task.

## 7. Organization management

### 7.1 Members and rights (`/o/:org/members`)

- List: members (name: the member's own `member.profile`, else the provisional name an admin gave – marked with who
  gave it –, else "Name not known yet" with what happens next and, for admins, "Enter name"; the ID only behind "Show
  ID", never as the main line; ADR-073), role, workgroups with access; devices are on §7.3. Admins enter or change the
  provisional name of a member without an own name (`member.name`). Admitting an existing account and inviting a user
  ask for the person's name; the invitations list says for whom each invitation is ("Invitation for <name>"), and an
  invitation whose account was meanwhile admitted directly is shown as settled with "Close invitation" (the admission
  closes it by itself). Opening an org whose log has no own `member.profile` of the user writes the user's own name
  from another org, without a dialog. An access a
  member has only because it is an admin (ADR-058) is shown as "reads as admin" and has no ungrant control.
- Volume (ADR-086 §1): the members, the open invitations and every other list of §7.1–§7.4 are windowed lists
  (§12.4: 100 rows at first, "show" adds 50, at most 200 rendered) in the order stated here (members: admins first,
  then by name). The rows are built once per change of their inputs (log, names, the hub's list) and re-render only
  when their content changed. A row's workgroup chips show the first 8 and "N more – show". The members come
  complete with `GET /v1/orgs/{org}` (ADR-086 §2) and are not paged.
- Hub paging (ADR-086 §2, `core/org/pages.ts`): the open invitations (§7.1, §7.3), the devices (§7.3), the platform
  candidates (§7.3) and the platform invitations (§7.4) read the hub's list page by page (`before`/`limit`; 100 rows,
  devices 200) – the first page, the next one only on "Load more" (also offered while a page holds no row the
  verified log keeps open). A re-read (log change, creation, revocation, the device presence poll) reads the loaded
  range again: the same number of pages from the newest one. An old hub that refuses the parameters
  (`400 request_invalid`) is asked once more without them and remembered (per loaded configuration); its whole
  answer is one page, and a note says when its cap cut the list (`truncated`).
- Admin actions:
  - **Invite user:** role (member default, admin), workgroups with read/write (default workgroup always write),
    expiry (72 h default, 1 h–30 d), an optional personal message for the invitee (one line, up to 500 characters,
    sealed in the package, rule E-28). Result screen shows link `<origin>/invite#<code>` and the code, with copy buttons
    and a warning to transmit confidentially; the code is not shown again. The invitations list shows each user
    invitation's state – "Not opened yet", "Link opened – not joined yet", "Account created – not joined yet" (with
    revoke), and "Accepted – <name> is a member" until it expires; the state is the hub's `status` with `accepted_by`
    (`03-api.md` §4.2, KOR-36), the browser computes none of its own. Its one own check is zero trust against the
    verified log: a row is shown only when the log knows the invitation with that kind, "accepted" only with the log's
    `accept` (and the member that accept admitted, where the log names it), an open state only while the log has
    neither revoked nor accepted it, "settled" only when `accepted_by` is an active user member of the log; any other
    row is left out.
  - **Add an existing account (ADR-060):** the account code the person sees in its settings (or one of the accounts
    registered through the admin's own platform invitations), role, workgroups, one button. The identity is checked
    against the platform log before the button is enabled (`core/org/admit.ts`); the person does nothing and finds the
    org at its next sign-in, with the notification `org.admitted`. Settings → Passkeys shows the user's own account
    code (computed from the unlocked identity). An org whose log holds an entry type the bundle does not know is shown
    as "a newer version is available – reload" instead of the blocking error.
  - **Change role** (`role` entry); last-admin protection: the control is hidden for the last admin, the hub
    returns `last_admin` otherwise. Demoting an admin goes through the same batch as a removal (the rotation of every
    workgroup it read only as admin is added automatically); the dialog says in one sentence that already read
    content stays with the person. An admin that demotes itself owes nothing in its batch: the rotation becomes
    pending (job 4).
  - **Remove member** and **ungrant** (of an explicit access only; an admin keeps its inherited read): confirmation
    dialog explaining "already read content stays with the person", then the client builds the atomic batch (entry +
    `rotate` for every affected scope + wraps for all remaining recipients) while the dialog shows only "Saving …"
    (key handling stays out of sight, ADR-058 §4) and sends one `POST /v1/orgs/{org}/log`. On `seq_conflict` the
    client re-reads the log and rebuilds the batch automatically (max 3 attempts; "attempt 2 of 3" is shown).
  - **Grant workgroup access** (read/write) on any workgroup that is not archived, with an option "also give access
    to older content". The batch carries the wraps the admin holds; it does not need to hold the key itself – the
    key holders deliver the rest by catch-up. Granting `read` to an admin makes the access explicit (it then survives
    a demotion).
- Members can **leave** the org (self `remove`; for the last admin hidden).

### 7.2 Workgroups (`/o/:org/workgroups`)

List (windowed, §7.1; default workgroup first, archived last) with names (decrypted `wg.profile`), my access,
devices, archived flag. Admin: create (new `WK_1`, one batch with `wg_create` (the creating admin gets write), `grant` entries for chosen
members, self-wrap + wraps for those members, every other admin and chosen devices (`device_assign`), `wg.profile`
event); the note says "Every admin of the organization can read it. You can write." (ADR-058), rename
(`wg.profile`), archive (not the default workgroup).

Admin: "Rename organization" (`core/org/orgname.ts`, twin of the tool's `org rename`): a new `org.profile` and, in the
same `POST /v1/events`, a `wg.profile` giving the default workgroup the new name while its name still follows the
organization's (the old org name, "Default" or "Standard"); a name chosen on purpose stays. The dialog says "The
default workgroup takes the new name too, unless it was given a name of its own." Opening an org (the layout, once per
org and sign-in, like the own name of ADR-073) an admin's client writes without a question: a default workgroup still
called "Default"/"Standard" gets the organization's name; for the founder only (its signing key is the log's
`founder`) a private organization still called "Private"/"Privat" or "Privat <an earlier own name>" gets
"Privat <own name>", with its default workgroup while that still follows. The hub cannot read the names, so there is
no migration on the hub.

Per workgroup, every VM its device reports outdated (`vms[].upgrade`, ADR-093 §3): "a new version is available",
"moves as soon as its sessions are paused", "is switching" or one line per hold with its time, as the hub's
`upgrade.status` says (`moves`, `switching`, `held`; the client derives no status, KONZEPT E-58); admins get "Switch now"
with the preview as confirmation (the paused sessions that move along). HOT-24: the hold `checkpoint_impossible`
reads "Session … cannot be saved on this VM: its guest refuses to export the conversation and files, for example
because it is older (since …).
Without a switch by hand the VM stays on its version; a switch continues the session without the state of this VM."
(`de`: "Sitzung … lässt sich auf dieser VM nicht sichern …"), and the confirmation lists those sessions – the hub's
`upgrade.without_state` – under "Continue without the state of this VM (what happened there since their last save is
lost)": each "from its save of …" (`checkpoint_at`) or "fresh – it reads the messages of its task".

### 7.3 Devices (`/o/:org/devices`)

- **The one place of a device** (ADR-760, ADR-642): each device of the organization is shown here once, as its card,
  and nowhere else in the organization's pages. Besides what the next point lists, the card shows what the monitoring
  overview (§9.1) measured: the age of the newest value (greyed when stale), "Unreachable", a stopped synchronisation
  (`sync_fatal`), the disk as a third bar of the same style ("10 GiB of 100 GiB disk space in use"; its share is the hub's
  `disk_share`, the client computes none, so without it there is no disk bar), network ("Network:
  ↓ … ↑ …", the hub's rates, else the totals), uptime ("Running for …") and the prepared VMs ("Prepared VMs: 1"), and the
  buttons "VMs of your workgroups (n)" – its VM, session and work VM rows follow the card in the same windowed list, as
  §9.1 describes them – and "Charts". Beside the memory bar stands the installed RAM the runner reports (`memory_total_mib`)
  with the words that the bar counts the memory above the reserve the system keeps ("32 GiB installed; the bar counts
  the memory above the reserve the system keeps for itself"; the client computes no reserve, E-58), so the bar's "18 of
  28 GiB" is never read as a second figure of the same memory; the sample's own CPU and memory figures are not shown
  (the bars carry the hub's, the charts both series), and the details leave out what a bar names (the installed memory is
  never a detail, it always stands beside the memory bar; the free disk only while there is no disk bar). R-7.2 stays met on the card: CPU and RAM by their bars, storage by the
  disk bar or the free disk, network, runtime as uptime, reachability as presence and "Unreachable", state as presence
  and a stopped synchronisation, free capacity as the rest of the memory bar, the prepared VMs and the capacity badge;
  the history of each in its charts.
- List (windowed, §7.1; newest device first): label (decrypted `device.profile`), kind (platform/org), online state,
  last seen, agent version, assigned workgroups (chips bounded as in §7.1) or **"Whole organization"**, first the
  device's **load** (rule E-71, ADR-819 §10): its one load score in percent ("Load 63%", the number the hub places new
  sessions by) with its two inputs as two bars of one style, one under the other – the CPU use and the RAM use of the
  whole device ("CPU 63% in use", "Memory of the device 47% in use"; they carry no verdict and are never red; each
  percentage is written for the locale through `Intl`, `formatPercent`, §12.3c C10) –, all
  read from the hub's `load` of the row; a score the hub does not count as fresh (`load.fresh`, the client judges no
  age) is greyed with "no current measurement", a device that never reported one shows a dash ("Load –"); no second
  card, list or page shows the score. Then the memory bar of the VM budget ("229 of 488 GiB memory in use"), red
  while the hub names the really free memory (or an older runner's VM slots) short
  (`capacity_reasons`, CAPACITY-STATE; the figure and its verdict are the hub's `memory_use`: room, not load) – and
  under the memory bar the memory promised to the VMs and the VMs waiting in the device's queue
  ("16.4 of at most 56 GiB promised to VMs · Queue: 2 VM(s) with 16 GiB"; the queue only while VMs wait), so measured use
  and promise stand apart, the **capacity-low badge** when `capacity_low` (`03-api.md` §4.6.2) with what the hub found
  short (one "Capacity low: …" for the host - "memory", "VM places" -, then "All VM places
  promised" and "VMs waiting for memory", joined by " · "; red while the host itself is short, amber for the promise
  and the queue alone; the plain "Capacity low" from a hub that names no reasons; the client decides no reason itself,
  and the memory bar takes its red from the same reasons; the CPU is no reason of the warning any more - the reason
  `cpu` ended with E-71, and a hub that still names it is read without it) and its (i): the rule with the device's
  really free memory, promise, queue and threshold, each with the hub's verdict (a hub that names no reasons is said
  to be older instead; an (i) still open when a poll ends the
  warning stays and says that the warning has ended); the fleet page (`/platform/fleet`) names the same reasons in its badge, the
  queue there with its number ("VMs waiting for memory: 2", the card has it in its queue line), and on the page of
  one device (`/platform/fleet/:device`) beside the badge
  the device's load score through the card's own component (`LoadFigure`, `web/tests/ui/one-place.test.tsx`), and the
  details CPUs (always: the CPU bar shows percent and names no cores), free disk (only while there is no disk bar), running
  VMs, active sessions and the limits "sessions per VM" and "VMs" (ADR-075; the VMs themselves with their workgroup and
  "Sessions (3 of 16)", the limit the hub's `session_limit`, are the drill-down of the card, ADR-760); for a platform device the line "Organizations served: 12" and, when it joined this
  organization by itself, "Joined by itself, without an assignment by an admin" (`serves` of the hub's list, ADR-471;
  its sessions and VMs are not repeated, the details above name them). The rows come from the verified log, the presence from the hub's list (pages of
  200, newest enrolment first, §7.1): while older pages exist the list ends with the last device the loaded pages
  name, and "Load more" reads the next page; once the hub's list is complete every device of the log is shown (one
  the hub did not send with "status unknown"). The presence poll (every 15 s while visible) and a log change read
  the loaded pages again (one request per page) and re-render only rows whose presence changed.
- **Add org device** (admin): choose workgroups → code + instructions block:
  `agent-runner enroll --hub <origin> --code <code>` (copy button), expiry 24 h default; the device appears live when
  it accepts.
  Invitations carry the keys of the chosen workgroups, so only workgroups whose current key the admin holds are
  offered ("You can add a device as soon as a workgroup is unlocked for you").
- **Assign platform device** / **assign to a further workgroup** (admin; any writer in a private org): every
  workgroup that is not archived; candidate list (`GET /v1/workgroups/{wg}/device-candidates`, pages of 100 in the
  hub's order with "Load more", §7.1), platform-log verification, batch. The batch wraps the keys the admin holds; the transition rule of ADR-058 §2 (`compatSkip`)
  withholds a workgroup key the admin reads only by inheritance and did not create, which the key holders deliver by
  catch-up.
- **Assign to the whole organization** (admin; ADR-075 §5): one batch `device_assign_org` + wraps (`OK`, the `WK`s
  the admin holds, own `CK`); the dialog states plainly: "The device will run tasks of every workgroup, also of
  workgroups created later. To run them it receives the keys of every workgroup: whoever controls the device can read
  their tasks, chats and whiteboards and the access data of their members. To keep a workgroup off the device, assign
  it to single workgroups instead." **Remove from the organization** (`device_unassign_org` + rotation batch; not for a platform device that joined by itself, which would join again: for it "Unpair" alone, ADR-471).
- **Default device of a workgroup** (`PUT /v1/workgroups/{wg}/placement`, writers): "Automatic" or a device and
  optionally a VM; shown in the workgroup list as the hub's `effective_placement` (a default whose device is no
  longer a candidate reads "Automatic", one whose VM is gone the device alone).
- **Unassign** from a workgroup / **Unpair** (remove from org): confirmation ("the device loses access to new
  content; content it already read stays on the device") + automatic rotation batch (§7.1).
- Rename (admin, `device.profile`).
- **Names of devices without a label.** The runner proposes a name from the hardware (`name_hint` of the hub's device
  lists, `03-api.md` §6.2: "Mac Studio M5 Ultra", "MacBook Pro M4 Max", a Linux computer's maker and model, else the
  host name). Wherever a hub list names the device – this list (the one card of a device, ADR-760; the monitoring pages name
  no device), the "Device" choice of the composer and the default device of a workgroup – a device without a label is shown by that proposal; "Device without a name" only
  remains while neither is known. An admin's client writes the proposal once as the label of every device without one
  when it opens the organization (no dialog; only after every page of the org's `device.profile` events was read –
  at most 20 pages of 1 000, a longer history writes nothing –, at most once per org and sign-in). A label a person
  set is never replaced: a device counts as labelled when any `device.profile` event names it in its unchecked header
  (`ref`), whatever the reader made of it – verified, unverifiable or still pending. The set is built from the pages as
  the hub answered them (plus the profile events the store holds from the live channel), never from the store alone,
  which evicts old entries; an event of these pages whose header names no device writes nothing at all.
  `agent-platform device list` does the same for an admin (all pages of the profile events, the same rule), and
  `device add --this-computer` names the new device after its Mac right away under the same rule.

### 7.4 Platform invitations (`/platform/invites`, `platform:inviter`)

Shown to users with the role `inviter` and, while the root-signed switch `open_platform_invites` is on, to every user
(both read from the verified platform log, ADR-079); a user without the role sees only its own invitations. The page
"Invitations" is in the category "Platform" of the main navigation, shown only to these users
([ADR-765](../adr/765-header-without-navigation.md)). Create (code generated client-side, `POST /v1/platform/invites` with `invite_id` and the validity in hours; the hub sets the expiry by its own clock), show link/code once,
list open/used/revoked/expired (windowed, newest first, paged with "Load more", §7.1), revoke.

### 7.5 Org switcher

Header control listing all orgs from `GET /v1/me` with decrypted names; switching changes the SSE `org` parameter and
reconnects the stream. "Create organization" (non-private genesis with a new default workgroup) is available to
every user; such an org cannot use platform devices until DFX grants platform access (ADR-026); the device
screen says so. Private organizations are only created from a platform invitation.

### 7.6 Platform devices and VMs (`/platform/fleet`, `platform:admin`)

Shown to platform admins: users whose verified platform log grants the role `operator` or `inviter` (the switch
`open_platform_invites` grants nothing here); "Devices and VMs" is the first page of the category "Platform" of the
main navigation, next to the platform invitations ([ADR-765](../adr/765-header-without-navigation.md)).
Anyone else gets the neutral "not available" page (§12.6); the hub refuses them too and records every read
(`GET /v1/platform/fleet`, `03-api.md` §4.11, `08-monitoring.md` §6.2).

**A calm page with two sub-pages** ([ADR-796](../adr/796-calm-pages.md), §12.3c); what the two points below list is
all still shown, in these places:

- **The landing page** `/platform/fleet`: five figures – devices, online, VMs (the hub's `summary`), VMs that need
  attention (the hub's count of memory alarms, `summary.memory_alarms`, the count the page always showed; no sum of
  the page's own, rule E-58) and devices with low capacity (the listed devices the hub flags `capacity_low`) – and at most ten devices as one row each: name with the copy control of its ID (or "Device
  without a readable name"), the state in words (online or offline, and a certification state other than active),
  the number of its VMs (the sum of the hub's `group_counts` over its six groups, the counts the device page shows
  per group; a row value, not a summary figure), a notice (unreachable, the capacity-low badge, "n VMs set aside") and CPU and memory as bars
  of the hub's shares. A click on a column orders the rows (a number with the most first, a second click turns it).
  "Show all {n}" leads to the full list. The sentence about memory alarms and what the hub cut stand above the rows.
  The ten rows are the first ten of the hub's order, the newest enrolment first – the page picks none by a rule of
  its own.
- **Every device** `/platform/fleet/all` (`FullListPage`, list `platform.fleet`): the same row per device in the
  hub's order, the newest enrolment first (the default, "newest first"), with a search by name, the further orders
  "needs attention first", name, most VMs, highest CPU use and highest memory use, and the filters state (visible),
  kind and "needs attention" (behind "More filters").
- **One device** `/platform/fleet/:device`: every value of the device listed below (kind, states, reachability, the
  capacity-low badge, the load score beside it ("Load 63%", the hub's `load`, ADR-819 §10, through the component of
  the device card; the landing page and the full list do not show it), the age of its values, version, uptime, the last contact as a relative time with the exact
  time on demand, CPU, memory, disk, network, the organizations) and its VMs in the six groups, each a disclosure
  with its count that is closed unless the group needs attention – it holds a VM set aside, or a VM whose memory
  raised an alarm – or the address names it (`?pool=1`); a search (kind, state, organization, workgroup) and a filter
  by state apply to all groups, and a group with a match opens. The VMs of a group are a windowed list (list
  `platform.fleet.vms`, three at first, the rest by its control). A VM is one line – what it is in words ("Agent
  VM") with the copy control of its ID, its state in the words of the monitoring (`monitoring.vm-state.*`, never the
  code; "Another state" for one it does not know), the memory light and the age of its values – and its values
  (size, CPU, memory, uptime, organization, workgroup, sessions, network) open below the line on request.
- No ID is on any of these pages: an organization the admin cannot name is "a private organization of another
  person" or "an organization without a readable name", a workgroup "Workgroup without a readable name", the session
  of a work VM "one session", each with the copy control of its ID. A failed read is a sentence; its code is a detail
  on request. Plurals come from the catalogs.

The data behind these three pages, as the hub delivers it (where each value stands is said above):

- Every device of the platform, platform and org devices of every org, newest enrolment first: name (the decrypted
  label where the admin reads the device's org, else the runner's hardware name, else "Device without a readable
  name" with the copy control of its ID), kind, state other than active, online/offline, reachable, capacity-low
  badge, the load score ("Load 63%", the hub's `load`, ADR-819), version, uptime, last seen, CPU as cores used of the CPUs present (with the hub's `cpu_share`), memory and
  disk as used of present, network (the hub's rate of the newest sample, else totals), the owning org of an org device
  or the orgs a platform device serves. The hub's `summary`: devices, online, VMs of the whole platform, counted
  before any cap; its figures stand at the top of `/platform/fleet`.
- Per device its VMs in the groups the hub gives them (`group`, with the hub's `group_counts`): agent VMs, reserve /
  pool, work VMs, CI VMs (empty until a runner reports them), stopped, set aside (`runner.vm_broken`). Each group is a
  disclosure on the device page, closed unless it needs attention (above). Per VM: its kind in words with the copy
  control of its ID, state, size (vCPU / RAM / disk), actual CPU and memory (the host footprint against the
  configured RAM), uptime, org, workgroup, occupying sessions or, for a work VM, "one session" with the copy control
  of its session ID.
- Memory inside each workgroup VM and work VM (`08-monitoring.md` §1.1): the light "Enough reserve" / "Memory tight" /
  "Memory at the limit" with its reasons, MemAvailable as number and share of the RAM the VM's kernel sees (`MemTotal`, a little below the allocated RAM),
  the reserve, the memory
  pressure (PSI `some` / `full` over 60 s), the processes ended for lack of memory and whether swap is set up; the host
  footprint only as an extra, labelled "Host (VM process)". A VM without these values says "Memory in the VM not
  measured". Above the list a warning gives the hub's count of the VMs whose sample is not stale and has an alarm
  (below the reserve, memory pressure, a process ended; `summary.memory_alarms`).
- Every share is the hub's (`cpu_share`, a VM's `memory_share`, a sample's `mem_share`/`disk_share`/
  `guest_mem_available_share`), given only between values that fit together (`08-monitoring.md` §1): a VM's footprint
  a little above its RAM shows both values without a percentage. The client computes none of them.
- Names are end-to-end encrypted and the hub sends none. The client shows a name only where the admin decrypts it
  itself: for every org of the admin (`GET /v1/me`) it verifies the log and pulls the org scope's `org.profile`,
  `wg.profile`, `member.profile`, `member.name` and `device.profile` events once. An org the admin is not a member of
  reads "a private organization of another person" or "an organization without a readable name", with the copy
  control of its ID (no ID as visible text, ADR-796 C9); the private org of a member the admin knows from a shared org
  reads "Private – <name>" (the hub names the founder of a private org). No task, no title and no text of another org
  is read.
- Every cut of the hub (ADR-086 §2) is said: a note for `devices_truncated`, `vms_truncated` and `orgs_truncated` (an
  org the hub did not describe reads "an organization without a readable name", with the copy control of its ID), and
  "… and more" under a device's orgs for `org_ids_truncated`. The three notes stand above the devices of the landing
  page and of the full list; the page of one device, the only place that lists the VMs and the organizations, shows
  the notes for `vms_truncated` and `orgs_truncated` above the device's values (not the one about the device list).
- Live like the monitoring: the overview is read again every 15 s while the page is visible (and when it becomes
  visible); a value is greyed once the client clock is past the hub's `stale_at` of its sample (60 s after it), with its
  age counted every second in its own cell.

## 8. Integrations and settings

### 8.0 Rights profiles and merge rules (KOR-51, ADR-094)

- The workgroup settings list the rights profiles usable in the workgroup (built-in roles, the organization's and
  the workgroup's own, each with its types and read reach); writers add or delete a workgroup profile, admins an
  organization profile (`GET/PUT/DELETE …/agent-profiles`, 03-api.md §4.13).
- The settings form has the optional merge rules (passed verdicts of review sessions and their profile, approving
  GitHub reviews, green checks) and "separate duties"; all off by default, saved in `settings.workgroup`.
- The task page shows the task's rights profile ("Every right (no profile)" without one); writers change or clear it
  (`PUT /v1/tasks/{task}/agent-profile`; `409 peer_outdated` names the devices to update first). The choices leave out
  the built-in `orchestrator`, which only the hosted orchestrator's task gets at its creation, and a task with it shows
  no change button; the hub refuses a change of a task with it or to it (`403 forbidden`, reason `orchestrator`,
  ADR-320 section 3).

### 8.1 GitHub

- `/settings/connections` → GitHub: state from `GET /v1/me/credentials` (`github`, login shown after decrypting the record).
- **Connect:** if `GET /v1/me/devices` is empty (fresh private org), first run the device auto-assign batch of §4
  (`03-api.md` §4.6.1 step 1) for the default workgroup; then the device the hub prefers for the way is preselected
  (`GET /v1/me/devices?purpose=github_sign_in|github_oauth_app|request&wg=<default workgroup>`, `preferred`: online,
  of the default workgroup first; for `github_sign_in` and `github_oauth_app` an online central executor that takes
  device requests and serves the way takes the place of a platform device, also where none was preferred, while a
  device of an organization that would be preferred keeps its place - not for `request`, `03-api.md` §4.1, ADR-538
  step P1; rule E-58: the browser chooses no device itself and only drops a device whose keys the verified logs do
  not confirm, also from the preselection)
  → device request `github.connect` (`POST /v1/device-requests`) → response 1 shows `user_code` large with copy
  and the verification link (opens in a new tab) and a countdown until code expiry → response 2 shows success with
  the GitHub login, or the error. Hint to allow the organisations or repositories the agents need. "Connect GitHub"
  is offered only while an eligible device can run a sign-in (`can` of `GET /v1/me/devices`, which the hub computes:
  `github.device_flow` or `github.operator`, or no GitHub ways at all from an older runner; KOR-65), and the flow lists
  only such devices; otherwise the section says the sign-in is not set up and offers the token alone.
- **Release (ADR-636, KONZEPT E-72 point 1B):** a connected account shows checkboxes of the workgroups of the user's
  organizations with explicit access (and those it is released to already); "Save the release" opens the primary
  record, replaces its sealed `use {wgs}` and stores it again as the user with `expected_version` (one retry after a
  concurrent write; `core/github/release.ts`). The agents of the user's tasks act with the account only in the checked
  workgroups. A connect from a task's waiting card sends `release_wg` (the task's workgroup) and the card says so before
  anything is connected, so that connection acts there at once.
- **Store an existing token (KOR-25):** paste field for an existing GitHub token (GitHub CLI login, personal access
  token); it leaves the browser only HPKE-encrypted to the device in the device request `github.connect` `{token}`;
  the device checks and stores it (`05-runner.md` §11.4; target of [ADR-538](../adr/538-a-runner-is-only-hardware.md),
  rule [E-62](../KONZEPT.md#e-62), step P4: the device is the central executor, never a runner device of the
  platform). Afterwards "Connected as `<login>`" with the origin (device
  flow / token) and the scopes; fine-grained tokens are recommended, not enforced. A link opens GitHub's form for a
  classic token pre-filled with `repo,workflow` (KOR-65).
- **Composer hint:** a prompt with an obvious GitHub reference (`owner/name`, a GitHub URL, "issue", "pull request")
  while GitHub is not connected offers Connect next to the composer; the task is sent anyway.
- **Disconnect:** `DELETE /v1/me/credentials/github` + link to the GitHub settings page to revoke the app
  authorization.
- Workgroup settings (`/o/:org/w/:wg/settings`, `wg:write`): optional repository allow-list (`owner/name`, validated
  with the regex of `03-api.md` §9; empty = every repository of the GitHub connection, ADR-054), protected branch patterns (defaults prefilled), PR draft default; saved as
  `settings.workgroup` event (latest wins; concurrent edit warning when a newer event arrived meanwhile).

**Several accounts, company accounts, defaults (KOR-47, ADR-078).** Below the primary connection the section lists the
user's further GitHub accounts (`GET /v1/me/github-identities`, every own record opened and checked like the primary
one; login, source, scopes, signing key yes/no – never the token): "make primary", "reconnect" (`github.connect` with
`identity_id`), "disconnect", "add another account" (device flow or existing token) and the option "also create a
signing key" (`signing_key:true`, outcome shown). The screen **GitHub** of an organization (`/o/:org/github`) lists
its company accounts by metadata only – no browser opens them (key model KM-35): "Company account of <org> ·
connected <date>" (a GitHub App: below, ADR-681). A company account is a GitHub App of the organization's GitHub
organization (ADR-681); a person's token is none, and the browser connects or reconnects no company account. Admins
see instead how to register one – the agent-tool command `agent-platform github connect --org <org> --app-id <app_id>
--private-key <file>` and a link to the setup guide (`docs/github-app-company-identity.md` on GitHub) – remove an
account and set or clear the organization's default. One whose newest version a revoked agent wrote (its header's
author, ADR-082 §9.14) stays listed and says "not verifiable (author_not_writer)": the devices refuse it, so no task,
workgroup default or organization default offers it (a default it already is can be cleared, and the workgroup
settings and the task's GitHub account say the same), until an admin connects it again with the agent tool (a GitHub
App with its App ID and key, the operator's account as before).
The workgroup settings offer the workgroup's default (company accounts of its organization; admins and writers). The
composer offers "GitHub account" (Automatic, own accounts, company accounts of the task's organization; `github_identity` of
`POST /v1/tasks`); the task header shows the task's account and lets a writer change or clear it. The operations tab
shows "as <login>, triggered by <member>" (or "a company account of <org>", "another account"). `409 peer_outdated`
reads "some devices of this organization must be updated first". A job re-seals own non-primary records under the
newest `CK` after a rotation.

**Which account writes (ADR-113).** On the screen **GitHub** of an organization each company account shows the
workgroups it is enabled for ("Enabled for", "Every workgroup (set by an older hub)" while the hub sends no enablement);
admins choose them ("Choose workgroups", checkboxes of the organization's active workgroups, `PUT
/v1/github-identities/{id}/workgroups`). A private organization shows instead that every GitHub action uses the own
account of the task owner (where the owner released it to the workgroup, ADR-636), and offers no company account. The
workgroup's default and the composer's "GitHub account" offer only company accounts enabled for the workgroup, none in a
private organization, where a line says that commits, pushes, pull requests and comments always use the task owner's
released own account. The task header names the account that acts – the chosen one or, for "Automatic", the enabled
workgroup or organization default, else "the task owner's own GitHub account (where released to this workgroup)" – and,
for a company account, that it commits and opens the pull requests (GitHub signs a GitHub App's commits, ADR-681) and
names the person who gave the instruction as co-author (when that person has an own GitHub account; the task owner for a
typed turn, ADR-636). Which accounts a workgroup offers and which account "Automatic" names the hub computes per
workgroup (`choices` of `GET /v1/me/github-identities`, rule E-58; a task of another owner takes `usable_others`, which holds no
own account of the viewer, ADR-628); the browser only leaves out an own record it could not verify, a company account a
revoked agent wrote and, while the verified log does not name a team organization, every company account. Each row of the pull-request list says which GitHub account opened it ("Opened by the GitHub account
<login>", `opened_by` of `github.pull_status`). German and English.

**A GitHub App as company account (ADR-681).** A company account whose metadata names a GitHub App (`app {app_id,
slug}` of `GET /v1/me/github-identities`) is named in one line "GitHub App <slug>[bot] of <org> · connected <date>"
on the screen **GitHub** of the organization, in the workgroup's default and in the composer's "GitHub account" (one
presentation per page, section 12.3b: the kind and the bot are part of that label, not a second rendering). The task
header, the operations tab and the session views name it by its bot login ("<slug>[bot], a company account of <org>").
The browser cannot connect an App or replace its key: admins see for each App the command of the agent tool that gives
it a new key, `agent-platform github connect --org <org> --app-id <app_id> --private-key <file> --identity <record>`;
enabling it for workgroups, the default and "Remove" stay as for every company account. German and English.

### 8.2 Model access

The sections of this part are the page "Model access" (`/subscriptions/access`) of the category "AI subscriptions",
the section "Claude subscriptions" is its page "Manage subscriptions" (`/subscriptions/manage`)
([ADR-642](../adr/642-every-view-in-one-place.md); before, all were sections of `/settings`, whose former anchors lead
there).

**"Manage subscriptions" is a calm page** ([ADR-796](../adr/796-calm-pages.md), §12.3c). The landing page
`/subscriptions/manage` opens with "Add a subscription" and "Add several subscriptions", then six figures –
the subscriptions of the list and, per state, the ones that carry exactly it (login needed, not logged in, not
verifiable, not checked yet, logged in, in the words of the rows; rule E-58: numbers of rows, no rule of the page's
own) – and at most ten subscriptions, the ones that need attention first
(a login the provider asks for, one never logged in, then the ones not verifiable or not checked yet, then the
logged-in ones with the most room first); "Show all {n}" leads to the full list `/subscriptions/manage/all` (`FullListPage`, list
`subscriptions.manage`) with a search (name, address, note, mailbox), the orders "needs attention first", name and
"most room", and the filters use and state. A subscription is one line: its name and address, its state in one word
with a tone (the long explanation, the code of a record that does not verify, the note and the own mailbox are a
detail that opens below the line on request) and its use in one word (own sessions, shared with sessions, only
measured). Its actions are one group: one primary button "Log in now" where a login is needed; "Log in again", "Name
and note", "Use" and "Mailbox" in a quiet menu ("Actions for <name>"); "Log out" and "Remove" as the menu's last
group, below a divider and in red. "Remove" asks for confirmation as before. Every form opens below the line and works
as before; while one is open the actions are away. German addresses the person as "du" and says "Session".

- Preference (`auto`, `subscription`, `api_key`, `platform`) and model choice (`PUT /v1/me/settings`). Allowed model
  IDs per access kind come only from `GET /v1/config` (`models`); there is no build-time list. `platform` explains it is available only on DFX devices.
  This model is the person's default: a task that chooses a model of its own (§4.1 and §5.2b, ADR-641) runs on that
  one instead; "Default (settings)" there means this setting.
- **Fallback** (KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §1), saved with the same button: "Use DFX access when my own subscription is used
  up" (`fallback.own_to_dfx`, default off; charged) and "Use DFX access over OpenRouter when the organization's
  subscriptions are used up" (`fallback.operator_to_platform`, default on). Not shown for a hub whose settings carry
  no `fallback` (an older release).
- **Model access of the organization** (section `model-quotas`, ADR-081 §6; titled "Model access and quotas" before
  KOR-68): `GET /v1/orgs/{org}/quotas` of the
  active organization, named and chosen in place (below) – first the link "Go to your AI subscriptions" to the page
  "My subscriptions", the one place of the subscriptions with what is left, the own one included (ADR-642: the card
  and the own subscription's windows that stood here are gone; the answer has no count of its own), then "Your
  subscription" with the own subscription's last observed limit when there is one (shown here only; its windows are
  on "My subscriptions"), then "The organization's subscriptions" (the operator's pool) when the organization may use them (label, state, what is left
  of the binding window or "quota not readable", release or "used up until", last observed limit) and whether DFX
  access over OpenRouter is available. Shares and the time named are the hub's (`free_percent`, `release_at` of each
  token file, by the rule of the figures of the page "My subscriptions", ADR-091 §3 and §3e; owner rule 2026-12-10:
  never computed on the browser's clock). The section reads again while it is open.
- **Anthropic API key:** paste field (password type), stored as `anthropic_api_key` credential (encrypt with `CK`,
  `PUT /v1/me/credentials/anthropic_api_key`); optional "Check key" device request `credential.check`.
- Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), step P2): the
  device requests `claude.login`, `credential.check` and `mailbox.check` below go to the central executor, never to
  a runner device of the platform.
- **Claude subscription (setup-token relay):** device request `claude.login` → response shows the authorize link →
  user authorizes in a new tab and pastes the displayed code into the field → follow-up device request message with
  the code → success shows the subscription e-mail; the token never appears in the UI. The device choice offers only
  devices that can run the login (`loginDevices`: `GET /v1/me/devices?purpose=subscription_login`, the choice of a
  further subscription and of the agent tool's login), never one whose login program is missing (it announced
  `login.cli_missing`, 05-runner.md §11.2; 2026-12-07); when none can, the section says so and names that cause
  when a device of the user announced it.
- **Mailbox automation:** form for IMAP host/port/user/password/e-mail stored as `mailbox` credential; then
  `claude.login` with "automatic" mode; progress responses are displayed; fallback to the manual relay on
  `login_automation_failed`.
- **Active organization of the settings** (KOR-68): a page outside `/o/:org` opened directly (no active org yet) makes
  the landing org active – the last one used on this browser, else the first that is not private, else the first
  (`AppSession.landingOrg`; also the target of `/app`). The sections of the active org ("Model access of the
  organization", "Credit and usage") name it and let the user choose another in place (it becomes the active and the
  last used one; on the page `/o/:org/billing` the address follows the choice); without any org they say so instead of
  loading. No section waits for an org that never comes.
- The section "My own subscription" (`quotas`, `GET /v1/me/quotas`) is gone (ADR-642): the own subscription is a row
  of the page "My subscriptions" with its windows on the third level; `/settings#quotas` leads there. OpenRouter/API-key
  spend is in monitoring (§9).
- Credentials list with version and "Delete". A `claude_subscription` record shows its origin ("long-lived token" for
  `setup_token`, "from the Claude Code login" for `login_token`, ADR-056) and, for a login token, its expiry
  (an expired one highlighted). A `telegram_bot` record is named only, with a link to the section "Telegram" (§8.4)
  instead of "Delete". The link names the section's anchor (`/settings/connections#settings-telegram`, the ID of its
  heading); a settings page opened with the anchor of a section scrolls that section into view once it is on the page,
  and again while the page's lazy sections render, until the user scrolls, touches, clicks or types
  (`settings/useHashScroll.ts`).

**Claude subscriptions (KOR-69, [ADR-090](../adr/090-every-subscription-logged-in-centrally.md)).** Settings section
"Claude subscriptions" (`settings/subscription-logins`, components `ui/subscriptions/`): every own subscription
(`core/credentials/subscriptions.ts`: list, each record verified and opened in the browser; never the token) as a card
with status, address and note; "Add a subscription" (name, note, optionally "sign in through my mailbox" with an
address) and "Log in now"/"Log in again" start `claude.login` with the subscription's ID on the device the hub prefers
for it (`GET /v1/me/devices?purpose=subscription_login`: online, able to run the login by its announced
`subscriptions`, rule E-58) – no device choice; without such a device the flow says so and names a missing login
program when a device announced `login.cli_missing` (`noDeviceCause`, as "Add several" and the check of a
subscription's own mailbox do) – and continue as the relay of the credentials section (link in a new
tab, paste the code); "Name and note", "Use" (only measure, for sessions of the user's organizations, "The shared
pool of DFX" for the role `operator`; an organization or the pool already chosen stays visible to be switched off), "Log out"
(with the place to revoke the token at the provider) and "Remove" (with a confirmation; also for a record that does
not verify). A record that does not verify says "Nicht prüfbar" with its code and the error catalog's text of it and
offers only "Remove"; one whose author the logs do not name while a log of the user's organizations, or the platform
log one of them needs, is missing is "Noch nicht geprüft" and offers nothing until it is checked (ADR-091 §1, ADR-082
§9.14). "Add a subscription" and "Add several" are on this page only; "Add subscription" of the page "My
subscriptions" (KOR-68) leads here (ADR-642), and its "Log in now" of a further subscription that is not logged in or
not readable opens the same login dialog. A login is started once per attempt; closing the dialog while it starts
sends nothing more.

**Mailboxes (KOR-74, [ADR-099](../adr/099-mailboxes-read-by-the-platform.md)).** Settings section "Mailboxes"
(`settings/mailboxes`, core `core/credentials/mailboxes.ts`): every own mailbox (`GET /v1/me/mailboxes`, each record
opened in the browser) as a card with name, address, purpose, the workgroups it is released to and "for the automatic
login" on the primary one; "Add a mailbox" (name, purpose, address, IMAP host, port 993, user, password), "Change"
(the password field stays empty to keep the stored one), "Release" (checkboxes of the workgroups the user has access
to; the sealed `use {wgs}` and its plaintext mirror), "Check" (device request `mailbox.check` with the mailbox body,
sealed to the device) and "Remove" (one confirmation). Sessions of a released workgroup read the mailbox with
`mail.find`; the password never leaves the record and the device. The view and its texts (area `mailbox`) are a chunk
of their own loaded when the settings show the section, so the first load keeps its budget. A mailbox with the
provider's own sign-in (ADR-904 stage S2c, body `oauth`, made with `agent-platform mailbox signin`) shows "Signs in at
its provider" with the command that signs it in again, and offers "Release" and "Remove" only: there is no sign-in
form in the web, no "Change" and no "Check" (`startMailboxCheck` refuses it); no token or client secret reaches the
DOM.

**Subscriptions side by side (KOR-73, [ADR-100](../adr/100-parallel-subscription-logins.md)).** When the preselected
device can run logins side by side (`can` `subscription_parallel`: it announced `subscriptions.parallel`;
`subscriptionDevices().parallel`; otherwise everything above stays):

- "Add a subscription" also takes the subscription's **own mailbox** (IMAP host, port 993, user, password, address –
  `MailboxFields`), the address to sign in with, the **organizations** that may use it (`use.orgs`, E-31) and, with a
  mailbox, the data of a **new account** (full name, date of birth, and three consents – terms, minimum age, product
  e-mails – each unticked and worded as given by the account holder, the person whose address it is). The record is
  written first (`PUT /v1/subscriptions/{id}`, `expected_version` 0, no token, `kind` `oauth_login`, with the mirror of
  the use), then `claude.login` goes out with `extended: true` and the subscription as plaintext `slot`; with a mailbox
  it is automatic and may carry `account`.
- "Add several subscriptions" (`AddSeveral`, shown only with such a device): at most `MAX_BATCH` (200) rows (label,
  address, own mailbox, new account) and one choice of organizations for all; "Log them all in" starts the logins one
  after another, `START_SPACING_MS` (2 s: five requests a start with the row's first read, 150 a minute, a quarter of
  the hub's limit per browser session) apart (`addSubscriptions`, one record, request and slot each; a start refused
  for the rate waits its `Retry-After`, 1 s without one, and is tried again, three attempts in all), shows each row
  as soon as its login started with the progress of that subscription (stages, the check for humans, link and code,
  done or failed; "again" restarts that row's login) and starts no further login once the dialog is closed. The rows'
  fallback reads together stay within 150 a minute (`watchRequest`, `tickEvery`; a read refused for the rate shows
  "read failed" and is read again on the row's next tick); after finished rows the list is read again at most every
  5 s, and at once when the dialog closes with such a read due.
- **Check for humans** (`HumanCheck`): a `verify` response shows the newest picture of the login sandbox; the owner's
  click into it goes out as the follow-up `{click: {x, y}}` (fractions of the picture), "Sign in myself in my own
  browser" sends `{relay: true}`. The text says the owner does the check and the platform only carries the click. A
  fallback names its `reason`.
- The subscription card shows the address of the own mailbox (never its password) and offers "Mailbox": set or
  replace it (the password is entered anew), remove it, and "Check mailbox" (`mailbox.check {subscription_id}`). "Log
  in now/again" of a subscription with its own mailbox is automatic and goes only to such a device
  (`no_device_available` otherwise).

### 8.2a Personal rules (ADR-344, rule E-48)

Settings section "Personal rules" (`settings/personal-rules`, the first section of the page "Preferences",
`/settings/preferences`): one Markdown field with a character count (at most 20 000 characters, the count turns red
above), "Save rules" and "Remove rules". The rules
are the user's credential record `personal_rules` (`core/credentials/rules.ts`), sealed in the browser under the
user's `CK` like every credential (§8.2); saving stores a new version without trailing white space, removing deletes
the record. A record that does not open or holds a body outside the contract is named with its code and never shown;
saving new rules replaces it. Every new session of the user reads the rules; running sessions keep theirs. The list of
stored credentials (§8.2) shows the record with its length.

### 8.2b Organization skills (ADR-433, rule E-68)

The page "Organization skills" of the category "Organization" (`/o/:org/skills`, ADR-642; settings section
`settings/org-skills`, page `skills` of `settings/pages.ts`; the former `/settings#org-skills` leads there) of the
active organization
(`ActiveOrg`): the organization's source of the team's Claude Code skills (repository, branch or commit, manifest
path, or "No source"), for each workgroup the source its sessions use (its own override, the organization's, or none)
and a link to the starts in the audit of the organization (`/o/:org/audit?action=session.skills`: the commit and the
number of skills, or the error; the audit is their one place, E-61). Admins
choose the organization or a workgroup, enter repository, branch or commit and manifest path and "Save source" (a
`settings.skills` event of the org scope, sealed in the browser, `core/org-skills/skills.ts`) or "Remove source"; a
field outside the rules is named before anything is sent. Members read the section; there is no default source. A
start that could not use the source is a notification `skills.failed` to the admins that opens this section of its own organization (the click makes that
organization the active one, `notificationOrg`), and the
task's chat names the source and the commit of every start (`session.status` `skills`; a setting the device could not
read names no source and says so).

### 8.3 Connected agents (KOR-24, `11-agent-access.md`)

- `/settings` → "Connected agents": `GET /v1/me/agents`, each with name and computer (opened from the sealed label),
  created, last used and state; "Disconnect" (`DELETE /v1/me/agents/{id}`) after a dialog that says the agent loses
  all access at once and keeps what it has already read. The notice after a pairing (`?agent=connected|failed`) is
  only a hint; the state shown is always the hub's list.
- An agent that runs in a session on DFX hardware (`session_id`) is shown "On DFX hardware, in a session of one of your
  tasks"; it is revoked with the reason `session_ended` when the session ends (`11-agent-access.md` §11).
- "Organizations to confirm" (ADR-082 §9.1 as amended, `core/org/trust.ts`): the orgs an agent the user replaced or
  disconnected had joined for the user (`unconfirmed` over the verified logs), each by its verified name; "Confirm"
  opens a dialog that names the org again, and only its confirm button appends the user's `trust` entry. Until then
  the org's devices are no readers of the user's credential key; the catch-up job then wraps it to them.
- The audit view (§9.2) marks rows with `agent_id` "by agent <name>" ("by agent" when the name is not the user's).
- "Security activity" (`GET /v1/me/audit`) is a windowed list like §9.2 (100 rows at first, 50 per move or page, at
  most 200 rendered, "Load more" with the hub's cursor).

### 8.4 Telegram (ADR-706)

One settings section "Telegram" on the page Connections (`/settings/connections`), the one place of the user's
Telegram bot of the hosted orchestrator. It is registered like every section by its `settings/sections/telegram/index.tsx`
and loaded lazily inside its own `ChunkBoundary` (`LazyTelegramSection`):

- **Notice first.** Before a bot is connected the section shows, in English and German whatever the language of the
  interface, that Telegram bot chats are not end-to-end encrypted (Telegram sees every text of the conversation with
  the orchestrator), with the confirmation and its button ("Continue / Weiter") in both languages; the token form appears only after the user confirms it,
  and the time is kept in the record (`notice_confirmed_at`).
- **Token.** A password-type field for the token BotFather gave and an optional bot username for the deep link; the
  browser takes `bot_id` from the token's numeric prefix, seals the record `telegram_bot` under the user's `CK` and
  stores it with `PUT /v1/me/credentials/telegram_bot` (`bot_id` in plaintext beside it). The hub's `409 id_conflict`
  with `detail.reason` `bot_in_use` (a reason, not an error code of its own) means the bot is connected to another
  account; the section shows it in the credential views' failure line of a write (`credentials.save-failed`, "Saving
  failed: {reason}") with its own reason sentence, as every other failed write. The field is cleared after every attempt and the token is never shown again. A new token of the same bot
  (the same `bot_id`) keeps the linked accounts of the stored record when it opens; another bot, or a record that does
  not open, starts without accounts (the agent tool's `telegram connect` applies the same rule).
- **Bot.** A connected bot shows its ID, its username and when the notice was confirmed. "Disconnect the bot" (disabled
  while the section reads again, as "Remove") asks one
  confirmation and deletes the record (`deleteCredential`, `DELETE /v1/me/credentials/telegram_bot`). A record that
  does not open is shown as not verifiable with its code, in the text the list of credentials shows for it
  (`credentials.unverifiable.why`; for `author_not_writer` the repair of the error catalog; for every other code the
  sentence `telegram-bot.unverifiable.action` follows, to connect the bot again or disconnect it), next to the form to connect the bot again and "Disconnect
  the bot"; the same form is shown while the status is `token_revoked` or `mismatch`, whose texts ask to connect the
  bot again. In the list of credentials an unverifiable `telegram_bot` record points to this section, where it is
  managed, instead of asking to delete and store it again.
- **Link code.** "Link a Telegram account" draws a code (8 Crockford base-32 characters) and sends `telegram.link`
  with its hash to the device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`,
  also when closed) while it is running, connecting or paused (its `status` of `GET /v1/me/orchestrator`, `03-api.md`
  §4.6; the request `telegram.link`, §4.10); otherwise the section says that linking needs the
  orchestrator and links to the page "Orchestrator". It shows the code, the deep link `https://t.me/<bot>?start=<code>`
  and the expiry the hub keeps for the request (`expires_at` of the request, once read). The record's username is what
  the user typed, not checked by `getMe`: the deep link is offered only while the status (below) is `ok`; without a
  username or in any other state the section asks to send the code to the bot by hand. The request ends when the code
  matches, it expires (the device counts wrong codes per Telegram sender) or the user closes the flow: "Close" of a
  request that is still open sends its follow-up `{cancel: true}` (best effort, a refusal is ignored), so the device
  drops the code (ADR-706 §3), then leads back to the button. Its answer says whether the account was linked, the code
  expired (the countdown's own text `countdown.code.expired`, §12.3), or another failure with its reason.
- **Linked accounts.** Each with its Telegram user ID and when it was linked (from the opened record); "Remove" writes
  the record's next version without it (nothing when the stored record no longer names it; not while the section
  reads the record again). At most 10 accounts; then "Link a Telegram account" is not offered.
- **Status.** `GET /v1/me/telegram`: the state the device reports (`unchecked`, `ok`, `token_revoked`, `conflict`,
  `unreachable`, `mismatch`) with its time and the counters of refused messages and of answers refused because an
  account blocked the bot, each state in the words of the catalogs (English and German; `unchecked` reads "waiting for
  the check", also right after a new token of the same bot, which the hub sets `unchecked`); the client derives
  nothing. While the state is `unchecked` the section reads it again every 5 s (the state only, not the record) and
  stops at any other state or answer and when the section goes; a failed read keeps the shown state.

The chat marks prompts that came over Telegram (§5.2). The stored credentials (§8.2) name the bot only, with a link to
this section instead of "Delete". Nothing else of the app shows the bot. The user's agent does the same with
`agent-platform telegram status|connect|link|unlink|disconnect`, on a command line or through the connector, the token
on stdin (11-agent-access.md §8.4).

### 8.5 Agent vault (ADR-101 decision 5, ADR-904 stage S1e)

One settings section "Agent vault" on the page Connections (`/settings/connections`), the one place of the agent
vault in the web client (`settings/sections/vault/index.tsx`, loaded lazily inside its own `ChunkBoundary`; its texts
are the lazily added area `vault-view`, its title the area `vault` of the first load). The core is
`core/vault/items.ts` with the record format `core/crypto/vault.ts` (04-crypto.md §4.4a, vectors `vault.json`).

- **Collections.** A choice by name: "Personal" (sealed under the user's `CK`), each organization of `GET /v1/me` with
  a verified log ("Organization <name>", its `OK`) and each workgroup of it the user reads ("Workgroup <name>", its
  `WK`). A sentence says what the collection is: personal (only the user opens it; its items serve only the user's
  tasks in the private organization), shared (every reader opens it; the policy decides the sessions) or read-only.
- **Items.** `GET /v1/vault/items` page by page (200 per page, along `next_before`), each record opened and checked in
  the browser (ADR-101 section S1e). A card per item: name, kind, version, expiry (relative, the exact time on demand),
  revocation, purpose and tags; behind "Details" the policy and the VM release (the IDs of the named tasks and of
  the confirmed sessions only on demand through the shared copy control, C9 - never a count of them). The section is
  a calm overview
  (ADR-796; it shares the page with three sections, and ten cards would exceed C2): two figures, the hub's `counts` of
  the list answer - every item of the collection and the revoked ones among them, counted by the hub over the whole
  collection on every page, never by the browser (C14; the VM release of an item stays in its "Details", no figure
  counts it), and its first three items, then "Show all {n}" ({n} the hub's `counts.items`) to the full list
  `/settings/connections/vault?collection=<scope>:<id>` (`FullListPage`: the windowed list `settings.vault`, a search
  over name, purpose and tags, the collection named in words above it; an unknown or missing `collection` is the
  personal one). The items shown always belong to the collection they were read for: a chosen collection that leaves the
  user's collections falls back to the personal one, which is read anew. An item that does not open is "not
  verifiable" with its code. The volume gate measures the section and the full list with the 24 items of the volume
  user's personal collection (`counts.vault_items`).
- **Actions** (where the user writes the collection; one primary action, the others in the card's menu, "Revoke" apart
  in red, ADR-796 C13): "Add an item" (kind, name, purpose, tags, expiry date and the kind's fields; single-line secrets
  in password fields, keys, certificates and notes in text areas; `PUT /v1/vault/items/{id}` with `expected_version`
  0); "Change" (new values - an empty field keeps the stored one - and a new expiry - an emptied date keeps the stored
  one, as the tool; version + 1); "Who may use it"
  (workgroups as checkboxes by name, every task or task IDs, every tool or chosen tools, the VM tools marked; `PUT
…/policy`; a personal item names the rule of ADR-904 decision 13, which the hub enforces); "Release into VMs" (a task
  ID, 1 to 480 minutes, for an SSH key the confirmation per session; "End the release"; `PUT …/vm`); "Confirm a
  session" (`PUT …/vm/sessions/{session}`); "Revoke" (asked once; `POST …/revoke`). A refusal of the hub is shown with
  its reason.
- **Show a value.** Only for an item of the personal collection: the user chooses one field and presses "Show"; the
  browser opens the item and shows that value until "Hide", another field or closing the panel. The value lives only in
  the panel's state; it is never stored, logged, put into the address or sent. No other view shows a value of an item.

The user's agent does the same with `agent-platform vault list|add|rotate --merge|revoke|policy|vm|confirm`; "Show a
value" has no command (no plain value in the tool's output, ADR-101 decision 5).

## 9. Monitoring and audit

### 9.1 Monitoring (`/o/:org/monitoring`)

- Overview (`GET /v1/monitoring/overview?org=`, live via SSE with `monitoring=1`). The devices are not shown here
  (ADR-760): each device is shown once, as its card on the page "Devices" (§7.3), which holds its measured values,
  the drill-down to the VMs of own workgroups, then sessions (CPU, memory, tasks, workspace size, state, usage: tokens,
  cost, context %), below a session its work VMs (KOR-29: CPU, memory, disk, network, runtime, charts), and the charts
  of each. The page shows a warning with the hub's count of the VMs and work VMs with a memory alarm in a sample that
  is not stale, also while their device is closed (`summary.memory_alarms` of the overview, refreshed with every read
  of it), one with the hub's count of the devices with low capacity (`summary.capacity_low`; the badge of each device
  on "Devices" names what is short), "No warnings: …" while both are 0, and a link to "Devices". A workgroup VM and a
  work VM show the memory inside them like §7.6 (light with reasons, available memory and share, reserve, pressure,
  OOM kills, swap; `08-monitoring.md` §1.1); their host memory is then labelled "Host (VM process)"; a VM of a device
  names the hub's session limit of the device in its toggle ("Sessions (3 of 16)"). The network shows the hub's rates
  of the newest sample (`net_rx_rate`/`net_tx_rate`),
  else the totals; memory and disk the hub's shares of the sample (`mem_share`, `disk_share`), the context % the hub's
  `context_share` of the session; the cost is the hub's `cost_micro_usd` shown in USD (presentation only). A value is
  greyed with its age once the client clock is past the hub's `stale_at` of its sample. Their charts add "Memory in
  the VM" (`guest_mem_available_bytes` against `guest_mem_total_bytes` over the chosen range, raw or rollups;
  `08-monitoring.md` §1.1): the row shows the newest value inside, the chart its course, the "Memory" chart stays the
  host's footprint.
- CPU health of a VM and a work VM (CPU-HEALTH, 08-monitoring.md §1 and §6): on its row the badge of the hub's
  `cpu_state` ("CPU: Enough reserve", "tight", "full"), the CPU pressure, the load and, for a work VM, the busy share of
  its vCPUs and of its job limit (vCPUs − 1); a workgroup VM's busy time stands once, in its "CPU" cell (a work VM's
  "CPU" cell is the host's cost of the VM, another figure); a probe that failed reads "not measured", like the memory
  inside the VM. The badge is a judgement of the sample: a row whose sample turned stale shows none. The charts add the
  CPU pressure ("CPU pressure", PSI some avg10) and the load and, for a work VM only, "CPU busy" (the busy share of its
  vCPUs and of its job limit); a workgroup VM's busy time is its "CPU" chart, so it has no second one. The stall counter
  (`cpu_psi_some_total_usec`) is stored and selectable but has no chart of its own: the CPU pressure is charted once.
- Unassigned entries (`/o/:org/monitoring/unassigned`): VMs whose device the overview does not list and sessions
  without a listed VM (their row's `vm_id`: mostly paused sessions without a VM and sessions being continued) are not
  shown on the monitoring page. They have a subpage of their own, headed "Sessions and VMs without a running VM or
  without a listed device", with the same rows, charts and live values (the same overview and `metrics` frames) and a
  link back. The monitoring page reaches it through one quiet link with the hub's number of them (`summary.unassigned`,
  counted before the session cap), "Not assigned (N)", absent while N = 0. View type of the UI health report:
  `monitoring.unassigned`.
- Volume (ADR-086 §1): the tree is flattened into rows. On "Devices" the VMs of an open card and their sessions while
  opened, each session's work VM rows right after it, follow the card in the device list `devices` (§7.3; its labels
  count entries, a card and each row below it, and while older pages of devices exist its total is every device of the
  log plus the rows of the open cards). On the subpage the unassigned VMs and sessions are shown the same way as the
  windowed list `monitoring.tree`: 100 rows at first, 50 per move, at most 200 rendered. Rows are memoized on their
  content. The ages ("Updated 5 s ago") count in their
  own cells on one shared one-second clock; the tree re-renders only when its data changes or an entity turns stale.
  Task titles come from one selector for the whole list. When the hub cut the overview (at most 2 000 sessions,
  `truncated`, ADR-086 §2) "Devices" and the subpage say "Showing the 2,000 most recently active of N sessions"; when it
  cut the devices at 10 000 (`devices_truncated`) they say "Showing the first N devices; the hub has more".
- Charts (uPlot) via `GET /v1/monitoring/series?range=`: ranges 15 min, 1 h, 6 h, 24 h, 7 d, 30 d, 90 d; the hub
  answers each range's window and whether it read raw samples or rollups, which the line under the range switch names
  once the first chart is loaded; a chart with two metrics reads the second with the window (`from`, `to`, `step`)
  the hub answered for the first, so both have the same buckets; the network chart shows the hub's rate metrics;
  legend and tooltips; values with units; accessible data table toggle. The data table shows at most the bucket count of the
  longest range (360 rows, newest first) and says how many points it shows when a series has more.

### 9.2 Audit

- `/o/:org/audit`: filters action, actor, workgroup, task, session, time; the hub applies every filter, the time
  window too (`from`/`to`, both inclusive; rule E-58 – the client computes no filter of its own and shows the rows the
  hub sends); newest first; rows show actor display
  name, action, result, target names (decrypted where available), link to the referenced event. Admin: "Verify chain"
  (`GET /v1/orgs/{org}/audit/verify`) with result.
- Task tab Audit: same view filtered by task.
- Volume (ADR-086 §1): the rows are a windowed list (lists `audit` and `task.audit`): 100 rows at first, 50 more per
  "show older" or loaded page, at most 200 rendered; "Load more" (hub cursor) appears when the window reaches the
  loaded end. Task titles are pulled once per distinct task of
  the loaded rows and read, like agent names, with one selector per list; rows are memoized and never subscribe to
  the store themselves.

## 10. Build, reproducibility, CSP, SRI, security page

### 10.1 Build output

`npm run build` (Vite) writes to `src/agent_hub/static/`: `index.html`, `assets/<name>-<hash>.js|css`,
fonts, icons, `build-manifest.json`, and `agents.md`, the exact bytes of the guide for AI agents read from its one
source `src/agent_platform/guide.md` at build time (ADR-492; the build therefore needs `web/` together with that file,
and fails without it; it is written after the copy of `public/`, which holds the files of §10.6). All asset names are
content-hashed; `index.html`, `agents.md` and the files of §10.6 are unhashed; `index.html` and `agents.md` are served
with `Cache-Control: no-cache`; assets with `immutable, max-age=31536000`. The hub serves `index.html` for all SPA
routes (§2.4), `/assets/…` statically and `agents.md` as `/agents.md`.

### 10.2 CSP and SRI

- The CSP of `03-api.md` §1 applies to every response; therefore: no inline `<script>`/`<style>`, no `style`
  attributes in `index.html`, no `eval`/`new Function`, Tailwind compiled to a file, fonts self-hosted.
- Every `<script>` and `<link rel="stylesheet">`/`modulepreload` in `index.html` carries `integrity="sha384-…"` and
  `crossorigin="anonymous"` (Vite plugin in-repo, tested).
- **Every script the hub delivers is integrity-checked, including the lazily loaded chunks of §12.2** (screens,
  terminal, charts, markdown): the integrity of every chunk is fixed in `index.html`, so the browser refuses a chunk whose bytes
  differ. Built variant (KOR-04): `<meta name="asset-integrity">` in `index.html` holds the `sha384` of every script
  and stylesheet under `/assets/`; the in-repo preload helper (`web/src/core/assets/integrity.ts`) loads every file a
  dynamic `import()` needs through `modulepreload`/`stylesheet` links with `integrity` before the import, always
  including the chunk itself, and rejects a file without a known or matching hash (fail closed); preload links precede
  the entry script (checked by the build). `npm run build` fails when a chunk can be loaded without an integrity value. This settles the former
  conflict between `04-crypto.md` §9 ("SRI for all assets") and this section (only `index.html` tags) in favour of
  §9 (AUD-01 A-08, DOC-01 decision 4); browser test with a manipulated chunk: `web/e2e/lazy-integrity.spec.ts`
  (Chromium; Safari and Firefox on the manual checklist, §12.7).
- Libraries that inject `<style>` elements at runtime are forbidden; xterm.js and uPlot styles are imported as
  static CSS files. The terminal uses `@xterm/addon-webgl` (fallback `@xterm/addon-canvas`), not the DOM renderer,
  which injects `<style>` elements. M0 verifies that no runtime `<style>` injection remains; if one does, the only
  permitted relaxation is `style-src-elem 'self' 'unsafe-inline'` through an amendment of ADR-019 (script policy
  stays strict). A Playwright test fails on any CSP violation report (`securitypolicyviolation` listener).

### 10.3 Reproducible build

Pinned `package-lock.json`, `npm ci`, Node version in `.nvmrc`, `SOURCE_DATE_EPOCH` = commit time, no timestamps or
absolute paths in output. Two builds from the same commit MUST be byte-identical (CI job compares), whatever the
operating system, the checkout directory and the time: the rules that assign modules to chunks look only at paths
relative to `web/`, never at absolute module ids (HOT-18), and `make platform-ci-linux` builds on the runner device and in the Linux VM below another
directory and fails unless the build hashes are equal. The
`build-manifest.json` lists `{version, commit, files:[{path, sha256, size}], root_key_fingerprint}`; its sha256 is the
**build hash**, published with each release. A release build (`npm run build -- --release`) refuses the test key
and a dirty tree and then runs `npm run build:check` itself, so the check of a pull request (`make platform-web`) runs
exactly the checks of a release: reproducibility, the CSP/SRI rules with every lazily loaded chunk, the budget of
section 12.2 and the manifest (HOT-47).

### 10.4 Compiled configuration

`VITE_PLATFORM_ROOT_KEY` (b64u Ed25519 public key) is compiled in. At startup the client fetches `GET /v1/config` and
compares `platform_root_key`; mismatch → blocking error `platform_root_mismatch`. The RP ID/origin from the config
must equal `location.origin`.

**Feature switches** (ADR-906 §11). The same answer carries `features` (03-api.md §4.1): the switches of the hub's
environment. The client holds no switch of its own – nothing in the build, in the browser's storage or in a setting
(E-50) – and reads a feature as on only where the hub says `true`; an older hub that names none has every feature
off (`core/work/features.ts`). While the hub has a feature off the client shows none of its entry points: a route
that names the feature in its `handle` (`handle: WORK_ROUTE`) is left out when the app builds its router
(`servedRoutes` of `ui/router.tsx`), so its address shows the not-found screen (§2.4, route `*`) and its chunk is
never requested; a navigation entry of it is hidden through its own `hidden` (`workManagementOff`; `NavEntry.hidden`
of `ui/nav.ts`); a header action or another control asks `workManagementOn`. Work management is the first such
feature; this package adds no route and no entry of it yet.

### 10.5 Security page (`/security`)

Shows build hash, commit, platform root key fingerprint (SHA-256, grouped hex), hub key ID, and a plain explanation:
what the hub sees (`04-crypto.md` §7) and what it cannot see; that web E2EE depends on the delivered JavaScript and
how to compare the build hash with the published one; that execution devices process plaintext of their workgroups.

### 10.6 Installable app and push notifications

- The website can be installed on a phone and on a desktop (request of 2026-12-02). The build writes
  `manifest.webmanifest` (name, start URL `/app` – the way into the app, §2.4 –, scope `/`, `display: standalone`, theme colour, icons), `icons/*.png`
  (192, 512, a maskable 512 and the 180 px Apple touch icon) and the service worker `sw.js` next to `index.html`; all of
  them are listed in `build-manifest.json`. `index.html` links the manifest and the Apple touch icon and carries the
  meta lines of an installed app. The hub delivers the manifest and the worker revalidated (`no-cache`) and the icons
  for a day (`agent_hub.static_routes`); the CSP admits them with `manifest-src 'self'; worker-src 'self'`.
- The service worker handles push only: it has no `fetch` handler and keeps no cache of the app, so it can never serve
  or keep code - every script still comes from the hub, integrity-checked (§10.2). It is registered at `/` with
  `updateViaCache: 'none'` only when the person switches push on; at every start of an app that has one, the client
  asks it to update and renews the subscription (`skipWaiting` and `clients.claim`: a new build takes over at once).
  The push code and the settings section load on demand, outside the first load (§12.2).
- Push notifications (03-api.md §4.9): switched on per browser in Settings → Push notifications, which asks the
  browser's permission only on the person's click; the section lists every push subscription of the account from the
  hub (rule E-50: the subscriptions are stored on agent.dfx.swiss, only the browser's consent is given on the device)
  and removes any of them. On an iPhone, push works only in the app added to the home screen; the section says so in
  Safari. The worker turns the content-free payload into a fixed sentence in German or English, opens the task's page
  on a click (same origin only) and sets the app badge to the unread count.

## 11. Background jobs (`core/jobs`)

Run while signed in and unlocked; serialized per org; status visible in a small "Sync" indicator. The long-task monitor
(§12.9) is not one of these jobs: it runs from the start of the page, signed in or not.

1. **Log verification** (`log/`): on login, on SSE `log` frames and on events with `lh` > verified head. Rollback
   (`log_rollback`) or fork (`log_fork`) → **blocking error screen** for that org ("The server presented an
   inconsistent membership history"), no further reads or writes in that org, with the evidence (heads) for support.
   A run that fails with a transient hub error (`unavailable`, including an unreachable hub, or `rate_limited`) fires
   its trigger again after a backoff of 1 s → 30 s with jitter until a run succeeds; a refusal still blocks the org
   (KOR-05).
2. **Wrap verification:** every fetched wrap is checked (signature, W1–W2); violations are ignored and counted
   (`wrap_unauthorized`).
3. **Catch-up wrapping:** after every log change and every 10 minutes: `GET /v1/orgs/{org}/catch-up`, create the
   wraps the user may create, `POST /v1/wraps`. The browser confirms exactly the slots `catchUpEpochs` gives (the
   current epoch; every epoch of a workgroup for an admin reading it by inheritance, ADR-058 §2) and, until every
   runner verifies ADR-058, never wraps a workgroup key for a device when the user reads that workgroup only by
   inheritance and did not create the epoch (`compatSkip`).
4. **Pending rotations:** if `rotation_pending` is non-empty and the user is admin (or wg writer for wg scopes):
   build and send the rotation batch automatically and silently (no notice, ADR-058 §3).
5. **Credential re-wrap:** when a device becomes eligible for the user's `CK` (new assignment in a workgroup where the
   user has explicit access; the inherited read of an admin does not count, ADR-058 §1) wrap `CK` for it; when a
   device lost eligibility, rotate `CK` and re-encrypt all own credential records (`POST /v1/me/credentials/rotate`)
   silently; only a renewal blocked by records the browser cannot open shows one sentence asking the user to delete
   or replace them.
   Additionally every device in `cred_holders` of `GET /v1/me` that no verified log of the user's orgs entitles
   counts as lost: rotate `CK` (and delete the records it wrote) – also for orgs whose log this browser does not hold
   (KOR-04; waits while an org has no verdict yet).
   Right after a rotation the personal vault items are sealed again under the new `CK` (ADR-904 S1e).
   5a. **Vault re-seal** (`vault-reseal`, ADR-904 S1e): on login and on the interval, in the queue of the first verified
   org and serialized with the credential re-wrap, every personal vault item that is not revoked, is sealed under an
   older epoch than the newest own `CK` and was written by the user or a current agent of the user is sealed again by
   the user under the newest `CK` (version + 1, same ID, kind, body and expiry). An item a former agent of the user
   wrote is never re-signed by the browser: the agent tool's `credentials rotate` repairs it under its narrow rule
   (ADR-082 §9.14); the view shows it as not verifiable until then.
6. **Self-wraps after accept:** store wraps of the package keys for the own identity (`04-crypto.md` §5.2).
7. **Session renewal reminder** (§2.6).

## 12. Smartphone, accessibility, time, connectivity, errors

### 12.1 Layout

- The navigation is a tree ([ADR-642](../adr/642-every-view-in-one-place.md), rule
  [E-61](../KONZEPT.md#e-61)): the main navigation shows the top level once – Home, Tasks, Orchestrator, AI
  subscriptions ("KI-Abos"), Community, Organization, Monitoring and audit, Support (support persons), Platform (the
  platform roles) –, a category leads to its first page and is the current item on each of its pages, and the pages of
  a category are a bar above each of its pages (in the look of the light tab bar). The settings are the category
  "Account", reached from the one account entry of the header (an icon named "Account and settings", on every width);
  the header holds no other navigation ([ADR-765](../adr/765-header-without-navigation.md)); the tree with every page
  is ADR-642 §2.
- Mobile-first Tailwind; breakpoints `sm` 640, `md` 768, `lg` 1024 px. Below `md`: a white bottom navigation with a
  24 px icon above each label (Home, Orchestrator (the hosted orchestrator, ADR-320), Tasks (the overview of §5.1a, the
  category "Tasks"), Notifications, More); the other top-level items – AI subscriptions, Community, Organization,
  Monitoring and audit, Platform – and the security page are full-width rows in the More sheet; settings stays in the
  header account entry. From `md` to `lg` the main navigation is a white row with icons. From `lg` it is a 240 px
  full-height white sidebar with a 64 px brand row, 20 px icons, the top level and then the active org's workgroups;
  the content column has its own exactly 64 px white header with the discovered header items right-aligned and its
  bottom border directly below the action bar. Notices never sit in that bar: they take a full-width row below it,
  across the shell below `lg` and across the content column from `lg`. Below `sm`, every header action stays reachable
  as a 44 px icon control; its full accessible name remains, while textual labels are hidden to keep the bar bounded.
- Touch targets ≥ 44 × 44 px; no hover-only functions; composer stays above the on-screen keyboard
  (`visualViewport`).
- Terminal on phones: horizontal scroll at fixed geometry, pinch-zoom allowed on the terminal container only,
  "Follow" toggle reachable with the thumb.

### 12.2 Performance budget

Initial JS ≤ 300 KiB gzip (route-level code splitting: every screen except sign-in, the start redirect and not-found,
the terminal, charts and Markdown load lazily); time to interactive ≤ 3 s on a mid-range phone profile (Playwright CPU throttling ×4,
"Fast 3G"); measured in the E2E suite (median of three loads, no tolerance).

The build enforces a tighter guard than the ceiling: `INITIAL_JS_BUDGET` in `web/build/budget.ts` is the measured first
load plus 10 % (HOT-16: 199.3 KiB measured, guard 219 KiB), raised to 220 KiB by KOR-57: every client verifies the
agent of a user as a sub-principal in the membership logs at sign-in (ADR-082), which needs about 1 KiB gzip in the first
load; the confirmation of a pairing, the revocation, the job `agents` and the community check of agent authors load
lazily; raised to 221 KiB by KOR-48: the error texts of six new operation codes, the navigation entry and the request
kind of the pull-request view (its other texts load with its code, area `pulls`; decisions/KOR-48.md); the orchestrator
dialog of KOR-57 stage b adds its texts in both languages (the catalogs stay in the first load, HOT-16 point 8) while its
code loads lazily. Raised to 224 KiB by KOR-56 (ADR-096): every client verifies support releases, support authors
and wraps to support persons in the membership and platform logs at sign-in, and the background jobs offer the support
slots in catch-up and rotate released workgroups after a person left support – about 2.6 KiB gzip in the first load
together with the packages merged at the same time; the support area, the release dialog and their texts load lazily.
Raised to 225 KiB by KOR-74 (ADR-099): the settings entry "Mailboxes" and the mailbox fields of the credential
reader (about 0.2 KiB gzip); the section's view, its core module and its texts (area `mailbox`) load lazily. The guard runs in every package's gates (`npm run
build:check`, the build tests and the E2E budget test), so growth of the first load is seen deterministically where it
is caused, not later as a narrow timing failure. It is raised only together with a reason in this section. The first
load is three scripts: the framework, the app modules imported statically from the entry (chunk group `$initial`) and
the bundler runtime; what only lazy chunks share stays out of it. The lazily loaded screens share one chunk
(`screens`), loaded on the first switch to any of them; Markdown, charts and the terminal keep chunks of their own with
their libraries. While a screen's chunk loads, its frame is shown at
once (`screen.loading`), also on the first switch to it. A chunk that cannot be loaded or fails its integrity check
(section 10.2) shows "This page could not be loaded" with a reload in place of the screen, inside the shell, so the
connection banner stays; other errors reach the route's error page. A direct link into a lazy screen waits for one more
chunk after the first load.

The pull-request view (KOR-48) keeps its texts in the lazily added area `pulls` (`core/i18n/lazy/pulls.ts`); only its
navigation label and tab title are in the first load, as the area `pullnav`; the labels of the categories and pages
of the navigation tree (`shell.category.*`, `shell.page.*`, ADR-642) are in the area `shell` of the first load, and
the screens of "AI subscriptions" stay lazy (until ADR-642 the area `subscriptionsnav` held the label of "My
subscriptions"). The areas `terminal` (terminal and Claude
Code view) and `operations` (operations tab and operation cards) are lazily added the same way (HOT-35): the counters
of the start page and the situation view (#272, #283) and the Claude Code view (#287) had taken the first load to
225.8 KiB, above the guard; without the two areas it is 223.2 KiB, and the guard stays at 225 KiB. The task tickets
(#274) and the attachments of prompts (#289) then took it to 229.3 KiB; the areas `attach`, `wg-settings` and
`connect` are lazily added as well, which brings it to 223.5 KiB.
`connect` are lazily added as well, which brings it to 223.5 KiB. The device names (#337, #338, #341), the name of the
default workgroup (#334), the start page overview (#335) and the tab "Details" (#342) then took it to 227.9 KiB
(measured with `npm run build:check` on 6432772); the areas `countdown`, `guest-error`, `resume`, `testrun`, `names`
and `agents`, which only lazily loaded parts use, are lazily added as well, and the shell loads the code of its naming
jobs (`core/org/device-names.ts`, `core/org/orgname.ts`) only when it starts them (#356; buildable from #359 on,
HOT-47), which brings it to 220.3 KiB (measured on 0a5f69c4). Later packages took it to 228.3 KiB (measured with
`npm run build:check` on 0287a3a); the landing page (§2.4a, E-42) loads as a chunk of its own and adds about 0.1 KiB
(its route entry), and the areas `requests`, `queue`, `modes`, `vm-memory`, `lists`, `logs`, `account`, `chat-list`
and `children`, which only lazily loaded screens use, are lazily added as well, which brings it to 224.3 KiB. The
navigation tree of ADR-642 (categories, their sub-navigation and the new pages' entries and routes) took it to 225.6
KiB (measured with `npm run build:check` on fd57121, develop at 224.0 KiB); the area `tasks`, which only lazily loaded
screens use (the task overview and list, the task page, the task lines of the start page), is lazily added as well,
which brings it to 223.9 KiB. The slot rules of the sign-in methods in the identity bundle and the AAD of the HPKE seal
(AUTH-02, #615), which every sign-in runs, took it to 225.1 KiB (measured with `npm run build:check` on fe0dbd2c); the
area `platform-fleet`, which only the lazily loaded platform overview uses, is lazily added as well (the label of its
navigation entry is the area `platform-fleetnav`), which brings it to 224.0 KiB (measured on develop f212b33 with this
change). The texts of the one device card (ADR-760: its memory line, disk, network, uptime, prepared VMs, the toggle of
its VMs, the session limit of a VM row and the monitoring page's sentences around it) are the lazily added area
`device-card`, used only by the lazily loaded device and monitoring screens: 223.8 KiB (measured with
`npm run build:check` on the merge of #760 with develop 2101dad2). Later packages took it to 225.0 KiB, 33 bytes
above the guard (measured with `npm run build:check` on develop 53d4d1b6), and the route entries of the sub-pages of
the calm pages (ADR-796: the full lists and detail pages of "AI subscriptions" and of the platform overview) and the
fragment of the sign-in target to 225.2 KiB (measured on 44ec73ab); the areas `tickets`, `workvm`, `mac` and
`profiles`, which only lazily loaded screens, task tabs and chat items use, are lazily added as well, which brings it
to 221.6 KiB (measured on 44ec73ab with this change).

### 12.3 Accessibility

Semantic HTML, labels for all inputs, focus visible, keyboard operable dialogs with focus trap, `aria-live` for
toasts, countdown (announced every 5 s and on step change) and connection banner, contrast WCAG AA, `prefers-reduced-motion`
respected (countdown ring without animation).

### 12.3a Visual design (DFX Work)

The Tailwind `gray` scale maps to the DFX neutrals: `50 #f6f8fc`, `100 #eef3fa`, `200 #dde5f0`, `300 #c5d0de`,
`400 #8d98aa`, `500 #5f6b7a`, `600 #566174`, `700 #3b4658`, `800 #1d2a3d`, `900 #0b1426`, and `950 #051426`.
The `blue` scale is `50 #e6f0ff`, `100 #d4e5ff`, `200 #b3d1ff`, `300 #5fa8ff`, `400 #3d8bfa`,
`500 #1e6ef7`, `600 #1e6ef7`, `700 #1e6ef7`, `800 #0b57cf`, `900 #0a4080`, and `950 #081e3a`.
Existing `bg-blue-700` primary buttons therefore use `#1e6ef7`, which has 4.55:1 contrast with white.
Primary buttons use the existing pattern with `bg-blue-700`; toasts, tooltips, the text protocol of the task tab
"Claude Code" (`.claude-protocol` in `src/index.css`, fixed colours that do not follow these scales), and command blocks
stay dark, in the light and in the dark theme (below).
Existing `text-blue-800` links use `#0b57cf`, which has 6.4:1 contrast on white and 6.1:1 on `gray-50`.
The Tailwind red, amber, green, purple, and indigo scales stay unchanged. The DFX status colours already match the
Tailwind defaults, while the DFX accent red `#f5516c` does not provide AA contrast as text or below white text.
The public landing page (§2.4a) has the `dfx` scale of its own: `navy #0a3055`, `deep #072440`, `panel #0f3a63`,
`line #1f4c78`, `accent #f5516c` (large text and marks only) and `button #d42f4c` / `button-hover #b92640` under white
text.

Inter is the sans-serif font and Source Code Pro is the monospace font. Both are self-hosted under OFL.
Buttons and list rows use an 8 px radius; cards use 12 px. The page background is `gray-50`, with white header and
navigation surfaces. The header shows the DFX logo and the word "Agent". The desktop navigation follows the DFX
Work sidebar with medium neutral links and an active entry in `blue-800` on `blue-50` for WCAG AA contrast.

At application start the DFX loader is centred on `gray-50` until the first application, error, or unsupported page
replaces it. When reduced motion is requested, the loader is paused on its first frame. This start loader is not the
VM or session start indicator prohibited by principle 5.

**Theme: light and dark** (work package WM-04, [ADR-906](../adr/906-work-management.md) §10; only on a hub that has
the feature `work_management` switched on, ADR-906 §11). Everything above is the **light theme**, and it is the one
look of the client on a hub with the feature off.

- **Tokens.** Every colour of an app page that differs between the themes is a semantic token with a light and a dark
  value: `web/theme/tokens.ts` is the one list – surfaces (`surface`, `surface-page`, `surface-sunken`,
  `surface-strong`, `surface-inverse`), text (`text` … `text-subtle`), lines (`border-subtle` … `border-emphasis`),
  the accent, the focus ring, the status families (danger, warning, caution, success, and purple, indigo, pink,
  orange for marks and badges), and own tokens for what no class reaches (the mark of a closed task, the start
  loader, the charts). The classes in `src/` keep their Tailwind names: a token names the palette steps it stands for
  (`text-gray-600` is `text-muted`, `bg-white` is `surface`, a border without a colour class is `border`), its light
  value is the value of that step above – read from the palette, so the light theme is the base look colour for
  colour – and only the dark value is new. `web/theme/tailwind.ts` writes the two sets as custom properties
  (`--theme-<name>`, an RGB triple, so the opacity forms keep working) and draws each class with its property; every
  token is also a colour of the namespace `theme` (`bg-theme-surface`, `fill-theme-mark-closed`), which new parts use.
- **The same in both themes,** on purpose: a solid fill under white text (`bg-blue-700`, `bg-red-700`, …) and the
  marks in a status colour, and light text on a surface that stays dark (`text-white`, `text-gray-100` …
  `text-gray-400`). Toasts, tooltips and command blocks stay dark in both themes (`surface-inverse`, a step lighter
  than the dark page so they stand out). The backdrop behind a sheet (`bg-black/40`) and the light lines of the
  parts that keep their look (`border-white/…`) are the same as well. Each such class stands on the list `SAME` of
  `web/theme/tokens.ts` with its reason. `web/tests/build/theme-tokens.test.ts` reads every `.ts` and `.tsx` source of `src/` with
  the matcher of `web/theme/classes.ts` and fails for a colour class that is neither a token's nor on `SAME`. A
  colour class is there: a colour utility of Tailwind – `bg`, `text`, `border` and its sides, `divide`, `outline`,
  `ring`, `ring-offset`, `shadow`, `from`/`via`/`to`, `caret`, `accent`, `placeholder`, `stroke`, `fill`,
  `decoration`; the test compares this list with the theme keys of the installed Tailwind that hold the palette – with
  a step of any Tailwind scale or `white` or `black`, behind any variant and with any opacity (`hover:`,
  `placeholder:`, `/40`). The test fails as well for an **arbitrary colour**: a colour utility with a value in
  brackets, unless the value is clearly no colour – the rule fails closed. Clearly no colour is (a) a value with a
  type hint of Tailwind that excludes a colour (`length:`, `size:`, `position:`, `percentage:`, `number:`, `url:`,
  `line-width:`, `absolute-size:`, `relative-size:`, `family-name:`, `generic-name:`; `image:` only with an address
  or a variable), and (b) a value all of whose parts – split at `_` and `,` outside brackets – are a number or a
  length (`14px`, `1.5`, `10%`, `1/2`), a length function (`calc(`, `min(`, `max(`, `clamp(`), `url(…)`, or one of
  the listed keywords of that utility (`inset` and `none` of a shadow; the positions and sizes of a background). So
  `text-[14px]`, `border-[3px]`, `ring-[3px]`, `stroke-[1.5]`, `from-[10%]`, `bg-[url(x.svg)]`, `bg-[length:…]` and
  `shadow-[0_1px_2px]` are none. Everything else is a colour use and fails: a hex value, a colour function
  (`rgb(`, `hsl(`, `oklch(`, `color-mix(`), a colour name (`bg-[red]`), `theme(…)`, a gradient, a value with the
  hint `color:`, `any:` or `shadow:`, a shadow with one part that is no length (`shadow-[0_0_0_1px_red]`), and a
  variable without a type hint (`text-[var(--x)]`) – a variable that is no colour gets its hint
  (`text-[length:var(--x)]`). The test does not look at: the keywords `transparent`, `current` and `inherit`, the
  landing page's scale `dfx`, the namespace `theme`, the stylesheet `src/index.css`, and colours that are no class –
  a colour written into an SVG attribute, a style or a canvas call, as the status marks and the terminal look have
  them. So a new colour class is a decision: a token, or the same in both themes.
- **What keeps its own look** takes no part in the theme: the public landing page (§2.4a, `.landing-page`), the page
  "Claude Code" of a task with its text protocol (KONZEPT E-43; `.claude-protocol` and the page's `theme-base`). These
  parts – and whatever names the class `theme-base` – carry the light set themselves, so every class inside them
  draws what it drew on the base, in both themes. While one of these two pages is shown, no look is applied to the
  document at all: the root carries no `data-theme`, so the canvas behind the page, the scheme of the root's scroll
  bar and the browser's `theme-color` (`#ffffff`) are those of before the theme, whatever the person chose and
  whatever the device asks for – the landing page is drawn pixel for pixel the same for a light and a dark device.
  The page says so itself (it renders `OwnLook` of `ui/theme/ownLook.tsx`), so this holds on a first load, on a
  navigation inside the app to and from the page, and when the task page changes between its tab "Claude Code" and
  its other tabs, which take part in the theme.
- **The choice** is a setting of the person at the hub (`settings.theme` of `GET /v1/me`, `PUT /v1/me/settings`,
  03-api.md §4.1): `system` – "Like the device", the value of a person who chose nothing –, `light` or `dark`. The
  section "Appearance" of `/settings/preferences` shows the hub's stored value as a group of three buttons and saves
  a click; the chosen button and the look change only with the hub's answer, and a refusal is said in words. The
  client keeps no choice of its own, in no build and in no storage of the browser (KONZEPT E-50): until the hub's
  answer names the choice – before the sign-in, and after a reload until the profile is read – the client follows
  the device (`prefers-color-scheme`, also when it changes while the page is open).
- **On the page** the look is the attribute `data-theme` (`light` or `dark`) of the document's root, which the dark
  set answers to, with `color-scheme` for the browser's own parts (form controls, scroll bars; a text field stands on
  `surface`) and the browser's `theme-color` (the token `surface`). Before the hub's configuration is read – the
  start loader, the blocking error page, the unsupported-browser page – the client cannot know the switch and
  applies nothing: these pages are light. On a page that keeps its own look nothing is applied either (above). The header's logo has light letters in the dark theme. A chart draws on a
  canvas and in SVG attributes: it reads its colours from the chart tokens when it is drawn and is drawn again when
  the look changes (`ui/charts/colors.ts`); in the light theme its axes are uPlot's own.
- **Contrast** (§12.3) holds in both themes: the token test computes WCAG AA for every pair of a text token and the
  surfaces it stands on (4.5:1) and for the focus ring, the strong lines and the drawn marks (3:1), in the light and
  in the dark set, and `web/e2e/theme.spec.ts` runs axe-core on the dark pages on the desktop and both phones.
- **With the feature off** (and on a hub from before it) the client sets no `data-theme`, shows no section
  "Appearance" and sends no `theme`: the page is the light theme whatever the device asks for and whatever is
  stored.

### 12.3b One presentation per piece of information

Every piece of information is shown only once on a page, in one clean, professionally ordered presentation (rule of
2026-12-02). A page never renders the same data a second time in another form: not a card list and a table of the
same rows, not a second list, table or panel that repeats the fields of items the page already shows. The levels of one
presentation (a total, a click its items, a click an item's details) are not a second rendering: a level summarises
the level it opens (the total of its items, an item's one figure and when it resets – a total over one item may equal
that item's figure and stays its own figure), and each field of an item stands on one level only. A field that only a
second rendering offered moves into the one presentation, so removing the second rendering loses nothing. What a page shows only to explain another value (the (i) of a figure:
how it is computed, with the numbers it is computed from) is not a second rendering.
The same holds across pages (rule [E-61](../KONZEPT.md#e-61) of 2026-12-04, [ADR-642](../adr/642-every-view-in-one-place.md)):
every view of a thing – an overview, a list, a figure, a form – exists in exactly one place of the app; elsewhere at
most a link to it ("Go to your AI subscriptions"), whose label may be the one figure of the place it leads to (the
credit in the header). The former exception "another page may show the same information in its own context" is
withdrawn. `web/tests/ui/one-place.test.tsx` checks it. Reviews check this rule for every change of the web client: a
second rendering of the same data is a defect (REVIEW.md "Every view in one place").
The overview of a landing page and the sub-page of its full list (§12.3c) are two levels of one presentation, not two
renderings: the landing page shows the total and the first rows of that presentation, at most ten, in the page's main
order, and the sub-page is its one place in full – every row, with the search, the sort and the filters. A row of the
overview is the row of the full list, with the same fields (a device with its state, its VMs, its notice and CPU and
memory as bars; a subscription of "Who used how much" with its bar, its reset and its top three people); where the
full list has levels of its own ("My subscriptions", ADR-091 §3) it is the line of one item of them (name, state, "net
free", reset). The overview is the beginning of the list, not a second form of it: a level of one presentation, as a
total is. No field is rendered twice on one page – "each field on one level only" above is a rule of one page –, and
what a row does not show stands in the item's detail or on the item's own sub-page.

### 12.3c Calm pages

Rule [E-70](../KONZEPT.md#e-70) of 2026-12-08, [ADR-796](../adr/796-calm-pages.md) (with the reason of every
criterion). A page opens with a compact, easily understood, professional overview. A long list that needs scrolling on
the page a person arrives at is a bug; the full list is shown only on request, on a sub-page with its own address.
Nothing is removed: every piece of information and every function stays reachable. Filters are discreet. Function and
content do not change, only the presentation. The design of §12.3a, the navigation tree of §12.1 and the one place per
view of §12.3b stay.

A **landing page** is what a route shows when it is opened without a request for more (a navigation entry, a link, a
bookmark). A **sub-page** is a route below it that a person opens on purpose.

| #   | Criterion                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| C1  | Every criterion holds at a desktop viewport of 1470 × 923 and a phone viewport of 390 × 844 CSS px. Principle 4 (360 × 640) stays the floor of the layout.                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| C2  | The height of a landing page, `document.documentElement.scrollHeight` right after the page is ready and with nothing expanded, is at most 1385 px on the desktop size (1.5 screens) and at most 2532 px on the phone size (3 screens).                                                                                                                                                                                                                                                                                                                                                                                          |
| C3  | A list on a landing page has at most 10 items (the direct items of `ul`, `ol`, `tbody`, `[role=list]`, `[role=rowgroup]` inside `main`). A list with more shows its first ten in the page's main order and the link "Alle {n} anzeigen" / "Show all {n}" to its sub-page.                                                                                                                                                                                                                                                                                                                                                       |
| C4  | A full list has its own route below its landing page (`<landing>/<name>`), a heading, a back link to the landing page, a search, a sort, the shared `WindowedList` of §12.4 for its rows (a window, more only on request) and filters as in C5. Its state stands in the address: sort and filters in the query (`?sort=`, one parameter per filter), the search text `q` in the fragment (`#q=…`), because a query reaches the hub on a reload and a search text is usually part of a sealed name or title (ADR-796, open decision D-796-4). The list rules of §12.4 stay; newest first, where it applies, is the default sort. |
| C5  | At most three filter controls are visible, the search included; every other filter is behind one control "Weitere Filter" / "More filters" that shows the number of active hidden filters. Every active filter is a removable chip; "Zurücksetzen" / "Reset" is offered while any is active. The state stands in the address as in C4.                                                                                                                                                                                                                                                                                          |
| C6  | Detail is collapsed by default behind a disclosure: charts, explanations, per-item breakdowns, technical IDs. Deep links keep working (`?tab=`, `?show=`, `?situation=`, `?login=`), and an address that names a disclosure opens it. Exception by the owner's decision of 2026-12-11: on "My subscriptions" (`/subscriptions`) the two charts are the page's main content and stand open at the top; its list is closed instead (§4.0 "My subscriptions", ADR-796 §2 C6).                                                                                                                                                      |
| C7  | Time for people never shows milliseconds. Overviews and lists show relative time ("vor 5 Min.") with the exact local date and time on demand, by keyboard and by touch, not by hover only. Logs (chat, terminal, audit, operations) show absolute local `HH:MM:SS`, with the date in front when not today; milliseconds only inside an opened technical detail (§12.4).                                                                                                                                                                                                                                                         |
| C8  | A state is shown in a word of the interface language from the catalogs, never as the raw code (`running`, `pool`, `active`, `stopped`, `stopping`, `starting`, `pending`, `failed`, `succeeded`, `queued`, `idle`, `working`, `closed`, `error`, `unknown`, `parked`, `ready`). The same holds for types and actions: a label first, the code on demand.                                                                                                                                                                                                                                                                        |
| C9  | No UUID is visible on a landing page, in full or shortened (`xxxxxxxx-…`). Where a name cannot be shown, the page says in words what the thing is. An ID is available on demand behind a copy control ("ID kopieren" / "Copy ID").                                                                                                                                                                                                                                                                                                                                                                                              |
| C10 | German addresses the person as "du" (proposed; ADR-796 D-796-1) and uses one term per thing: Task, Session, Subagent, Workgroup, Organisation, Abo, Gerät, KI-Agent (D-796-2); "ss", never "ß"; numbers, percentages and dates by locale through `Intl` ("23,5 %"), plurals through the catalogs, never "VM(s)". The English catalogs stay in step.                                                                                                                                                                                                                                                                             |
| C11 | A command or an internal code is never the only way to do something and never the only explanation: a control or a sentence first, a command at most in addition, collapsed.                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| C12 | The document never scrolls sideways at either size, and no box inside `main` scrolls sideways except code, terminal and Markdown blocks (`pre`, `.xterm`, `[data-testid="markdown"]`) and a box marked `data-scroll-ok` on purpose. A table gives its columns priorities and becomes stacked rows below `md`.                                                                                                                                                                                                                                                                                                                   |
| C13 | A destructive action (remove, sign out, revoke) never stands side by side with harmless ones: it is in a separated group at the end (a divider, the danger tone) and asks for confirmation as today.                                                                                                                                                                                                                                                                                                                                                                                                                            |
| C14 | A landing page opens with its summary: at most six figures that answer the page's main question, then the overview list.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |

The pages are built from the shared building blocks of `web/src/ui/calm/` (ADR-796 §3): the overview, the sub-page
shell, the filter bar, the disclosure, the time label, the state label, the name with its ID on demand, the responsive
table and the action group.

A spec of the volume suite (`web/e2e/volume/`, with its large data set) opens every route at both sizes of C1 and
checks C2, C3, C7, C8, C9 and C12 on what is visible; for C7 it fails on visible text that matches
`\b\d{1,2}:\d{2}:\d{2}[.,]\d{3}\b` or an ISO time with milliseconds, for C8 on an element whose whole trimmed text is
one of the codes above. C2 is not checked for the landing pages of `C2_ACCEPTED` in `web/e2e/volume/calm.ts`, each
with the decision that accepts it. `web/e2e/volume/calm-allow.ts` lists the routes that do not pass yet, each with the work
package that converts it ([calm-pages-work-packages.md](../calm-pages-work-packages.md)). The list only shrinks: a
listed route that passes fails the run and is removed in the change that made it pass, and no entry is added. Reviews
check the rule for every change of the web client (REVIEW.md "Calm pages"). A change that converts a page lists every
piece of information and every control the page had and the place each has afterwards.

### 12.4 Lists and time

Lists newest first (repository rule) with stable tie-breaker; chat and logs ascending.

Every list of the client is the shared windowed list (`ui/lists/WindowedList.tsx`, ADR-086 §1; a source test,
`tests/scripts/list-markup.test.ts`, allows other list markup only for fixed small lists named there): only a window
of at most `maxRows` rows is rendered (chat 150, tables 200, heavy rows fewer), in follow mode at the newest end or
anchored after a move away from it. The hidden rows at either end are buttons with their count ("4 812 more entries –
show", "Show 12 newer entries"), plus "Jump to the newest"; when the window reaches the loaded end and the hub has
more, "Load more" loads the next page (no automatic infinite scroll, never all pages in a loop) and the page is shown
when it arrives – its rows may land anywhere in the list (a chat ordered by time is paged by scope seq; rows of one
millisecond), so the window and its focus target are always taken from the rows actually shown, never from an index
of the page. Buttons are at least 44 × 44 px. After a move the focus goes to the first newly shown row (after a loaded
page that fit into the window: its first shown row; no such row: focus stays) and the reading position is kept by correcting the scroll offset; rows carry `aria-setsize`/`aria-posinset`; a polite live
region announces the shown range ("Showing entries 51–200 of 4 862") after a user action only, never on live inflow.
Every list has an id of the closed set `core/lists/ids.ts` (the volume gate measures each). Heavy row content
(Markdown, patches, diffs, JSON) is built when its row comes within one screen of the viewport and stays while the
row is rendered; before that the row shows the first line of the text. A large single text shows 20 000 characters at
a time ("Show more"); "Download the full text" saves it as a file made in the browser (`blob:` URL of a download
link; the CSP of §10.2 restricts fetches and embedded content, not downloads); JSON is pretty-printed before it is
clipped.

Time is shown for people, never with milliseconds (rule [E-70](../KONZEPT.md#e-70), §12.3c C7,
[ADR-796](../adr/796-calm-pages.md); until 2026-12-08 event times were `HH:MM:SS.mmm` and a relative label was only
secondary). Event times in logs (chat items, tool calls, operations, status steps, terminal positions, audit rows,
whiteboard history) are shown as absolute local time `HH:MM:SS` (user time zone,
`Intl.DateTimeFormat().resolvedOptions().timeZone`), prefixed with the date when not today; the order of the rows
gives the order of events within one second. Overviews and lists (task lists, notifications, members, invitations,
devices, subscriptions) show relative time ("2 min ago") with the exact local date and time on demand, reachable by
keyboard and by touch, not by hover only. Milliseconds appear only inside an opened technical detail (the drawer of an
operation, the detail of an audit row). The tooltip and the data table of a chart show `HH:MM:SS`. The time formats of
the protocols (`04-crypto.md` §1) are unchanged.

### 12.5 Connectivity

Banner states: **Live**, **Reconnecting… (n s)** (SSE backoff 1 s → 30 s with jitter), **Offline** (`navigator.onLine`
false). Writes are not queued offline: send buttons show "Offline" and retries re-use the same IDs (idempotent,
`03-api.md` §1). After reconnect the client pulls all cursors before showing "Live".

### 12.6 Error pages

Not found, forbidden (without revealing existence), blocking crypto/log errors (§11), session expired, hub
unavailable (`503`), unsupported browser (missing WebAuthn, X25519/Ed25519 in WebCrypto, or `fetch` streaming) with the
list of supported browsers.

### 12.7 Browser support and manual checklist

Automated: Chromium (desktop and mobile emulation: Pixel 7 and iPhone 15 profiles) with the CDP virtual authenticator
(`hasPrf: true` and `false`). Manual checklist per release (no virtual authenticator available): Safari macOS and iOS
(iCloud Keychain passkey with PRF, registration, login, recovery, terminal view, countdown), Firefox desktop
(registration with a security key, login, chat), Chrome Android (Google Password Manager passkey); in Safari and
Firefox also that a changed lazy chunk or stylesheet is refused (§10.2, automated in Chromium only). Results recorded in
`docs/platform/manual-checks/<version>.md`.

### 12.8 Community

The community screen (`/community`), its navigation entry with the unread badge, the settings section "Account" and
the background job are specified in `14-community.md` §6 (KOR-26, ADR-069). The badge shows the hub's unread count,
the message menu the hub's actions of the message and the first-post notice the hub's `posted`; the client computes none
of them (`14-community.md` §4.2).

### 12.8a Support release (ADR-096, KOR-56)

- **Workgroup settings, section "Support"** (admins and writers of the workgroup, `OrgState.canRelease`): whether the
  workgroup is released to DFX support (read or write, since when), the current support persons by name
  (`GET /v1/orgs/{org}/support`), and before a release the texts of ADR-096 §5: what support then sees (every task,
  conversation and the whiteboard, also earlier ones, and technical IDs of the members; with write: writing in
  existing tasks), that what support read stays read after a revocation (idea 30), and that tasks on DFX devices are
  processed there in clear independently of this release (A7). Release, change read ↔ write, revoke – each one
  batch (`support_grant` with the wraps of every epoch the browser holds to every person of the roster of the
  verified platform log and the `support.info` event; `support_revoke` with `rotate` and the wraps of the new epoch).
- **Support area** (`/support`, only for a person of the support roster of the verified platform log): the releases
  (`GET /v1/support/releases`) with the names of `support.info`, a read-only workgroup view (tasks, conversation)
  and, with a write release, the composer of an existing task. The view refreshes by polling (no org live channel).
- **Members see support:** support authors as "Support <Name>", support persons in the audit view as
  "Support <Name> #XXXX", the notifications `support.release`, `support.access`, `support.people`.
- **Background jobs** (§11): catch-up offers the support slots of released workgroups (keys from the verified platform
  log); the owed-rotation job rotates released workgroups the hub lists in `rotation_pending` after a person left.

### 12.8b Production logs (ADR-775, LOKI-01)

- **Workgroup settings, section "Production logs"** (readers of the workgroup; the switch only for admins of the
  organization): whether the workgroup's sessions may query the production logs through the hub and since when,
  whether the platform holds a login at the log store, and the record of the workgroup's log queries newest first -
  per query its text, start, outcome, number of entries and task, never a log line (`GET /v1/workgroups/{wg}/logs`,
  paged with `before`; `PUT /v1/workgroups/{wg}/logs {enabled}`; `web/src/core/wg-settings/productionLogs.ts`). The
  answer also carries who released the workgroup and each query's time range, limit and direction; the agent tool
  shows them with `agent-platform wg logs --wg <id> [--on|--off|--before <next_before>] [--limit <n>]`.

### 12.8c Auto-merge of a workgroup (ADR-695 §10)

- **Workgroup settings, section "Auto-merge"** (readers of the workgroup; the switch and the account only for admins
  of the organization; `ui/screens/wg-settings/AutoMergeSection.tsx`, `core/wg-settings/autoMerge.ts`): whether the
  platform may merge pull requests of the workgroup and since when, a warning while it is on without a merge account
  (nothing merges then), "Switch auto-merge on/off", and the merge account - a select of the company accounts the hub
  lists for the workgroup (`choices`, as for the default GitHub identity), "No merge account", and an account the hub
  names but does not offer here shown as such. `GET /v1/workgroups/{wg}/auto-merge` reads `{enabled, identity_id,
set_by, set_at}`; every change sends both values with `PUT /v1/workgroups/{wg}/auto-merge {enabled, identity_id}` and
  shows the answer; a refusal is shown in words. Readers see the state and the account's name without a control. The
  agent tool shows and sets the same with `agent-platform wg auto-merge --wg <id> [--on|--off] [--identity <id> |
--no-identity]`.

### 12.9 UI health (early warning, ADR-086 §5)

`core/monitoring/longtasks.ts` counts main-thread blocks over 200 ms (`PerformanceObserver('longtask')`; where the
browser lacks it, the lateness of a 1 s timer; hidden pages and gaps over 60 s are ignored) per view type of
`contracts/enums/ui-views.json` (`core/monitoring/views.ts` maps the route pattern and tab to it; anything else is
`other`) – never an ID, a path or content. Per view: `count`, `blocked_ms`, `max_bucket` (index into the contract's
`buckets_ms`). At most once an hour and only when something was counted (checked every minute and on page hide) it
sends `{version, views}` to `POST /v1/telemetry/ui` with a plain `fetch` (`credentials: 'omit'`, `keepalive`), without
a signature; `version` is `config.version`. A failed report keeps its counters (clamped to the contract's limits);
the time of the last report and unsent counters are kept best effort in `localStorage` on page hide. It starts once
after the configuration check (`ui/app/boot.tsx`).

## 13. Test hooks

- `data-testid` convention: `<screen>.<element>[.<qualifier>]`, lowercase kebab parts, e.g. `invite.create-passkey`,
  `countdown.digits`, `countdown.step.vm-ready`, `chat.composer.send`, `terminal.viewport`, `members.invite.submit`.
  IDs are part of the contract with the E2E suite; renaming needs the E2E change in the same PR.
- No test-only code paths in production builds: no `import.meta.env.MODE === 'test'` branches in `src/`; test
  configuration only through the public config and the hub test server. A build check fails if the production bundle
  contains the string `__TEST__` or exposes globals on `window`.
- Coverage: `src/core` and `src/ui` 100 % lines/branches in Vitest alone; whole `src` 100 % lines merged from
  Vitest and Playwright (monocart), branches merged outside `src/core` and `src/ui` (whose branches count from Vitest
  alone, decision WEB-03 18), gate details in `07-testing.md`.
- Playwright coverage per screen (web-level specs; full-chain scenarios in `07-testing.md`): invitation (user/platform,
  PRF/no PRF, cancel variants), login/unlock, recovery, passkey add/remove, first task countdown (on time, delayed,
  offline), chat and controls, read-only rights, terminal follow/history, whiteboards and notify, notifications, members/rotation batch, workgroups, devices, GitHub connect,
  model settings, monitoring, audit, platform invites, security page, CSP-violation listener on every page, mobile
  viewports.
