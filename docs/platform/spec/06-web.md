# 06 Web client

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#06-web) (DOC-01).

Status: binding.
Implements the user-facing parts of KONZEPT §1–§13 in `web/` (former repository agent-core, ADR-061).
Uses the contracts of
`03-api.md`, the formats and flows of `04-crypto.md` and the data model of `02-data-model.md`.
Stack decision:
ADR-019.
Everything confidential (`00-overview.md` §3) is decrypted **only** in the browser; the UI never sends
plaintext of confidential content to the hub.

## 1. Principles

1. **Thin hub, smart client.**
   The client verifies the membership log, platform log, wraps and every event
   (`04-crypto.md` §6) before rendering.
   Unverifiable items are shown as a neutral "unverifiable item" row with the
   error code, never as content and never silently dropped.
2. **Rights in the UI mirror the hub.**
   Controls that the user's verified rights do not allow are not rendered
   (not just disabled); the hub enforces again (`03-api.md` §3).
3. **Push is a hint, pull is the truth.**
   Every live frame can be lost; the client repairs gaps by pulling with its
   cursors (`03-api.md` §5).
   The tabs of one browser profile share one live stream per user and query (§12.5): only
   its frames travel between the tabs, and every tab keeps its own cursors and pulls its own data from the hub.
   Such a pull has to follow a frame or a reconnect at once, never an interval ([E-105](../KONZEPT.md#e-105)).
   Where this document names a read by an interval, it describes the built state; where no live frame carries the event, that place is a defect against [E-105](../KONZEPT.md#e-105).
   Beside a live frame the interval may only be a safety net.
   "Reload" of a page reads what the hub stored last; that it orders no comparison with the source is a defect against point 4 of that rule.
4. **Mobile first.**
   Every screen works on a 360 × 640 CSS-pixel viewport (§12).
5. **No spinner for VM/session start.**
   A countdown with real status is shown instead (§4).

## 2. Stack and structure

### 2.1 Dependencies

- Purpose: Language
  - Package: TypeScript (strict, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes`)
- Purpose: Build/dev
  - Package: Vite
  - Notes: output §10
- Purpose: UI
  - Package: React 18, React Router 6 (data router)
  - Notes: `react-router` and `@remix-run/router`, the parts `react-router-dom` consists of, are named as dependencies too: the router takes a history of our own (§2.4, ADR-2813)
- Purpose: Styling
  - Package: Tailwind 3 (compiled, no runtime CSS-in-JS)
  - Notes: DFX Work theme in `tailwind.config.ts` (DFX colour scales under the Tailwind names `gray`/`blue`, Inter and Source Code Pro self-hosted under OFL in `src/assets/fonts/`)
- Purpose: Terminal
  - Package: `@xterm/xterm` + `@xterm/addon-fit` + `@xterm/addon-webgl` (fallback `@xterm/addon-canvas`)
  - Notes: §5.5 (no read-only rule since KONZEPT E-52)
- Purpose: Markdown
  - Package: `react-markdown` + `remark-gfm` (ADR-104: bare URLs and tables; no `rehype-raw`, `skipHtml: true`, links `rel="noopener noreferrer nofollow"` in a new tab, only `http(s):`/`mailto:` URLs; tables scroll in a focusable box of their own like code blocks)
  - Notes: chat outputs and whiteboards; plain texts (prompts, fallbacks, operation cards) link their bare URLs under the same rules
- Purpose: Charts
  - Package: `uplot`
  - Notes: monitoring, §9
- Purpose: OPAQUE
  - Package: `@serenity-kit/opaque` (a WASM build of `opaque-ke`, pinned by version and hash)
  - Notes: the one crypto library besides WebCrypto (ADR-563 §11.1, `04-crypto.md` §1 and §4.17); only `src/core/crypto/opaque.ts` imports it
- Purpose: Tests
  - Package: Vitest, `@vitest/coverage-v8`, Playwright, `monocart-coverage-reports`, Testing Library
  - Notes: dev only
- Purpose: Lint/format
  - Package: ESLint (`--max-warnings 0`), Prettier (`singleQuote`, `printWidth 120`) as in the DFX `app` repo
  - Notes: dev only

No further **runtime** dependency without an ADR.
Crypto is WebCrypto only, except OPAQUE through
`@serenity-kit/opaque` (`04-crypto.md` §1).
Node 24 LTS for build and test; npm with committed `package-lock.json`.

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
decrypted event bodies, metrics, connection state, job state.
Scope keys and the identity private keys live only in
memory.
A browser that **stays signed in** (rule E-40, [ADR-102](../adr/102-stay-signed-in.md); the default, §3.4)
keeps the identity at rest under its non-extractable device key (`persist/device-key`, §3.3): at start-up `restore()`
opens it and unlocks (`GET /v1/me`, logs and wraps verified) without a gesture, in every new tab, after closing and
reopening the tab and after a browser restart.
Without that entry ("Stay signed in" off, "Forget on this browser") a
page reload is `locked` and requires the passkey (or recovery code) again.
The store is updated only by core modules;
React reads via selectors.

Volume bounds (ADR-086 §1, `decisions/KOR-35.md` §4):
- **Event store.**
  A bounded store per scope in two classes with a bound each: the bulk kinds of sessions (`session.output`,
  `session.tool`, `session.file`, `session.hook`, `session.terminal`, `usage`) and every other kind (titles,
  whiteboards, profiles, prompts, statuses, operations); each class holds at most 5 000 events and 64 MiB
  (ciphertext plus decrypted body), so chat traffic never evicts titles or whiteboards.
  A class over its bound drops
  its oldest events (lowest `scope_seq`) first.
  Eviction never leaves a silent gap: every list's page state (`pages`
  slice: scope, query, boundary = its `before` cursor) whose boundary lies at or below an evicted event is raised
  just above it, so "Earlier" reads the evicted rows again; every mounted list (the newest page a view just opened
  as much as pages read back with "Earlier") keeps its rows at or above its boundary up to twice the bound before
  the oldest go, so bulk inflow of other tasks never empties a chat that was just opened.
  Task titles keep their read position in the same
  slice, so an evicted title is read again.
  Terminal chunks of watched sessions are kept in the `terminal` slice
  (§5.5).
- **Shown tasks.**
  Mounted views register the tasks and sessions they show (`core/store/focus.ts`,
  reference-counted).
  A live event of a bulk kind whose header names neither is not decrypted and not stored (only
  the channel's cursor moves); the view that opens such a task later reads its newest page.
- **Loading.**
  Chat, session chat and operations read the **newest** page of their query
  (`GET /v1/scopes/{scope}/events?before=…`, `core/net/pages.ts`) and older pages only on "Earlier"
  (`core/tasks/pages.ts`, state in the `pages` slice); stored bulk events below a newest page read again after a
  skip lie before a gap and are dropped (except what another mounted list shows at or above its boundary); a view
  renders only events at or above its list's boundary, and a re-read of
  the newest page raises the boundaries of overlapping lists of the same scope (e.g. the session chat).
  A forced
  refresh (after `resync`) while a read runs queues one fresh read after it instead of joining the running one.
  Single pulls (profiles, one task's title or prompts, an operation's events)
  read one newest page; a board at most 10; task titles of a list are read per workgroup, newest pages first, at
  most 10 pages per call.
  Nothing loops over all pages.
  An old hub that refuses `before` (`400 request_invalid`) is
  asked once more without it and served by bounded ascending windows from then on: the scope head is cached per
  client and scope (only the first page reads it); when the windows below the head find nothing, a search by halves
  finds the newest older match, so a chat whose content lies far below the head never opens empty (the view shows
  its loading state meanwhile; an emulated page is empty only when nothing older exists).
- **After `resync`** the channel pulls only the non-bulk kinds up to the head - without the kinds of a feature the
  hub has switched off, publishes no switch for or whose configuration is not read yet, because the hub refuses a
  read that names such a kind like one that names an unknown kind (`core/work/kinds.ts`, ADR-906 §11) -; every
  mounted view reads its newest
  page again.
  A `resync` that arrives while an earlier one still waits in the channel's queue is dropped (the waiting
  one covers both): a burst of oversized frames brings hundreds of them.
- **Timeline.**
  A change of the events alone is merged into the sorted timeline (new and replaced items only); a
  change of the task or its sessions rebuilds it.

### 2.4 Routing

- Route: `/`
  - Screen: public landing page (§2.4a): presents the platform, "Sign in" top right → `/login`; on an unlocked browser "Open app" → where `/app` leads
  - Right: anon
- Route: `/app`
  - Screen: the way into the app: unauthenticated → `/login`; else the landing org (last used, else first not private) → `/o/:org`, without org `/settings`
  - Right: –
- Route: `/invite` (code in fragment `#…`)
  - Screen: invitation (§3.1), with the inviter's personal message of the package; with agent pairing parameters after the code: new account through the user's agent (`11-agent-access.md` §5.2), with the agent's request message (`t`) in the agent block
  - Right: anon
- Route: `/connect` (pairing in fragment `#…`)
  - Screen: confirm the pairing of the user's AI agent with one passkey gesture (`11-agent-access.md` §5.1); shows the agent's request message (`t`) as a quote
  - Full access: the page says that it includes acts on GitHub with the person's own account; the same confirmation is the person's one statement: the certificate names it for an agent tool that reads that form, else the entry `agent_access` follows without the person once the agent claimed its pairing (§8.3); a refused statement never stops the pairing and is named once (`connect.github.later`)
  - Right: anon → user
- Route: `/login`
  - Screen: login and unlock (§3.4)
  - Right: anon
- Route: `/recover`
  - Screen: recovery (§3.5)
  - Right: anon
- Route: `/o/:org`
  - Screen: home, an overview without a single task, step or deploy request (§4.0, ADR-796, ADR-3861), in this order:
    the head with "New task with agent", the tile of the deploys that wait for approval, the first-task composer (§4), the organization card with its task states,
    the tiles "Tasks assigned to you", "Waiting for you" and "My open tasks", "Model availability" and the link "Situations";
    the period filter stands in the header (§4.0, ADR-4707)
  - Screen while the feature `start_net_free` is on: the start page of net free, the same page without the composer (§4.0 "Start page of net free", ADR-1189)
  - Right: org:member
- Route: `/o/:org/situation`
  - Screen: the situations of the open tasks: the overview of all tasks and every task of one situation (`?show=`) with search and order (§4.0, ADR-796)
  - Way back while the feature `start_net_free` is on: "Home" to `/o/:org`, whose link "Situations" opens this sub-page (§4.0, ADR-1189)
  - Right: org:member
- Route: `/o/:org/people`
  - Screen: the full list of its view "By person": every person with open main agents, with search and order (§4.0a, ADR-796)
  - Way back while the feature `start_net_free` is on: "All tasks" to `/o/:org/tasks`, which links this sub-page with "By person" (§5.1a, ADR-1189)
  - Right: org:member
- Route: `/o/:org/situation/organizations`
  - Screen: the list page behind "In other organizations": every other organization with tasks of one situation (`?show=`) or with open tasks (`?by=person`), each with the hub's number, with search by name and the orders of the hub, by number and by name (§4.0, ADR-796)
  - Right: org:member
- Route: `/o/:org/people/:person`
  - Screen: the full list of the open main agents of one person, newest activity first or by title, 50 a page from the hub while scrolling, with search over the titles (§4.0a, ADR-796)
  - Right: org:member
- Route: `/o/:org/github-quota`
  - Screen: the full list behind the section "GitHub quota" of "Model availability": every GitHub identity of the period (`?range=`) with its free share and the time until its reset, in the order of the hub, the scarcest first or by name (`GET /v1/platform/github-quota/identities`), with search over the names (§4.0, ADR-796)
  - Right: platform:admin
- Route: `/o/:org/tasks`
  - Screen: the tasks of the readable workgroups: the summary and the ten newest tasks (§5.1a, KOR-32, ADR-796)
  - Right: org:member
- Route: `/o/:org/tasks/all`
  - Screen: its full list: every task with list, table and board, the saved views, every filter and "Capture task" (§5.1a, ADR-108, ADR-796)
  - Right: org:member
- Route: `/o/:org/w/:wg`
  - Screen: the tasks of a workgroup: the summary, "New task" (composer and "Capture task") and the ten newest tasks (§5.1, ADR-796)
  - Right: wg:read
- Route: `/o/:org/w/:wg/all`
  - Screen: its full list: every task of the workgroup with its filters (§5.1, ADR-796)
  - Right: wg:read
- Route: `/o/:org/t/:task`
  - Screen: the task (§5.2b Details, default since 2026-12-02), tabs: Details, Claude Code (§5.2a, `?tab=terminal`), Chat (§5.2), Sessions, Pull requests (§5.6), CI (§5.6a, `?tab=ci`), Operations, Costs, Whiteboard, Audit
    With the task at a glance its head is the one of §5.1e.
  - Right: task:read
- Route: `/o/:org/t/:task/pulls`
  - Screen: the full list of the pull requests of the task at a glance (§5.1e, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/pulls/linked`
  - Screen: the full list of the pull requests linked to the task, newest first as the hub answers them (§5.2b, §5.6, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/ci`
  - Screen: the full list of the runs of the platform's own checks for the task (§5.6a, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/ci/checks`
  - Screen: the full list of the checks of one of these runs (`?run=`, §5.6a, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/ci/waiting`
  - Screen: the full list of the checks of the task that wait for a device, with `?run=` those of one run (§5.6a, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/links`
  - Screen: the full list of the links of the task (§5.2b, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/fields`
  - Screen: the full list of the custom fields of the task (§5.2b, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/labels`
  - Screen: the full list of the labels of the task (§5.2b, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/queue`
  - Screen: the full list of the waiting instructions of the task (§5.2, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/operations`
  - Screen: the full list of the operations of the task (§5.4, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/operations/:operation/result`
  - Screen: the full list of the issues, pull requests or comments one operation answered with (§5.4, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/sessions`
  - Screen: the full list of the sessions of the task (§5.3, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/charges`
  - Screen: the full list of the charges of the task per session (§5.2c, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/charges/people`
  - Screen: the full list of the charges of the task per person (§5.2c, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/consumption/sessions`
  - Screen: the full list of the sessions of the task with their consumption (§5.2c, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/consumption/machines`
  - Screen: the full list of the work VMs and test runs of the task (§5.2c, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/sessions/:session/record`
  - Screen: the full action record of the session's platform browser (§5.4b, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/sessions/:session/files`
  - Screen: the full list of a run of file changes of the session (§5.2, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/people`
  - Screen: the full list of the people of the task (§5.2, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/history`
  - Screen: the full list of the history of the task (§5.2d, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/whiteboard`
  - Screen: the whiteboard of the task with every entry (§6.1, ADR-796)
  - Right: task:read
- Route: `/o/:org/t/:task/whiteboard/:entry/history`
  - Screen: every version of an entry of the task's whiteboard (§6.1, ADR-796)
  - Right: task:read
- Route: `/o/:org/s/:session`
  - Layout (DFX Work design, §12.3a): the whole content column; the head with the task's title, below it the session's name ("Main session", "Subagent 1.2 · started by subagent 1") and on its right the session's state ring and the row menu of the head with "Make this session an orchestrator";
    then the cards "Sessions", "Overview" (the facts as tiles: state, where it runs - the device, quiet below it its VM and whether the hub reaches the device -, the model's name with its ID quiet below it, tokens, cost, and the work VM time of the session with the task's quiet below it - the session's runtime while the task had no work VM), "Subscriptions" beside "Work VM",
    and the card of the tabs Chat, Subagents (`?tab=children`), Browser and Details (`?tab=details`: the session's whole ID and its VM in the monospace, and its start; the view type `session.details` of the UI health report).
    The work VM time reads "at least" when the hub cut its list of the task's work VMs (1,000), since it is counted from the listed ones alone; it is a dash when none of the listed ones belongs to the session.
  - The chat of the session shows the prompts and the agent's messages as the design's messages (`MessageBubble`: the round mark "Ag", "You", "Su" or the person's initials, the bubble with the name and the time), the other rows as quiet lines.
  - The page of the task's main session has the task's composer above its chat for writers (§5.2), since a prompt to the task goes to its main session; a subagent's page has no composer, a person does not prompt a subagent.
  - Screen: session detail: terminal (§5.5), chat of that session, children; below its facts the subscriptions that served it, each named as in §5.2c with its provider, tokens, requests, share and first and last use, the one in use now, or "now on no subscription (<access>)" (`session.subscriptions`, ADR-103 §5);
    below that one line why it runs on its model access (`session.access`, `SessionAccess.tsx`, ADR-818 §8, from `subscriptions.decision` of the detail answer): "Runs on <name> – 72.5% free, other sessions counted: 2." - the free quota (`free_percent`, written as "My subscriptions" writes a figure) and the sessions (`placements`) the hub decided with by [KONZEPT E-73](../KONZEPT.md#e-73) -,
    then what decided, by the hub's word alone: "No other subscription it may use had more free quota" (`most_free`), "Another subscription it may use had no less free quota, but more sessions" (`in_flight`),
    else "It keeps the subscription it runs on while that stays usable"; a session that waits on a subscription says why instead of "Runs on" ("The subscription it waits on, <name>, is used up" / "does not cover its model right now" / "cannot be used right now");
    the owner's own subscription or API key, DFX platform access and "Waits for model quota until <time>" with their own sentences - a session that waits on its owner's own subscription or on DFX access says why it waits on that access, never that it runs on it:
    DFX access is used up, and the own subscription "is used up or does not cover its model right now" ("The owner's own subscription, which it waits on, is used up or does not cover its model right now" - the hub orders that wait for both, and its decision names no cause for an own access, so the sentence never says "used up" alone);
    a session without an access says the text of the error catalog for the hub's reason (the `body` of `model_access_unavailable` or `model_quota_exhausted`, §2.5 - no second wording), for a reason the catalog does not know "No model access: no subscription was eligible";
    then how many other subscriptions it may use are usable and not usable, a note when the session's device does not carry out the hub's choice yet, when it was chosen, and the link "Go to your AI subscriptions" to that list, `/subscriptions/all` (`shell.link.subscriptions`, the link the home screen and the settings section of the model quotas have - no second wording).
    The other subscriptions are counted, never listed: their list is `/subscriptions/all` (E-61; `one-place.test.tsx` holds the link).
    The chosen one is named as the reader may read it - a record as "My subscriptions" names it, one the hub sent without a name as "a subscription of the organization", a token file of a decision from before 2026-12-27 by its label.
    The client computes and compares no figure (E-58).
    Nothing is shown for a session the hub never decided for.
    Below the head stands the card "Sessions" (`session.graph`, `SessionGraph.tsx`): the path from the task's main session down to this one, at most ten sessions, each session above a plain link named as the task tab "Sessions" names them, with the handle where the task has a number (`sessionName` of `SessionsTab.tsx`), then this session with its state.
    Every place that shows the state of a session takes the word from the `meaning` of its row (`shownState`, `core/sessions/shown.ts`, ADR-4759) and derives nothing itself: a wait reads "Goes on by itself", an unknown one "Not known", an ended turn "Resting"; a row without a meaning shows its state.
    "Show all {n}" with the hub's number leads to the list page of the task's sessions with this session marked (`/o/:org/t/:task/sessions?session=<id>`, §5.3); its head holds "Back to the task".
  - Right: task:read
- Route: `/o/:org/whiteboard` and `/o/:org/w/:wg/whiteboard`
  - Screen: whiteboards (§6.1)
  - Right: org:member / wg:read
- Route: `/o/:org/whiteboard/:entry/history` and `/o/:org/w/:wg/whiteboard/:entry/history`
  - Screen: every version of an entry (§6.1, ADR-796)
  - Right: org:member / wg:read
- Route: `/o/:org/members`
  - Screen: members and rights (§7.1)
  - Right: org:member (edit: admin)
- Route: `/o/:org/members/all`
  - Screen: every member of the organization (§7.1)
  - Right: org:member (edit: admin)
- Route: `/o/:org/members/invites`
  - Screen: every user invitation that is open, or accepted and not past its expiry (§7.1)
  - Right: org:admin
- Route: `/o/:org/members/:member/access/:kind`
  - Screen: every passkey, connected agent or valid browser session of one member, oldest or newest first (`kind`: `passkey`, `agent` or `session`, §7.1)
  - Right: org:admin
- Route: `/o/:org/messages`
  - Screen: direct messages: the newest ten conversations, the hub's counts, writing to another member (§6.3, ADR-1050; feature `direct_messages`)
  - Right: org:member
- Route: `/o/:org/messages/all`
  - Screen: its full list: every conversation, read page by page from the hub (§6.3)
  - Right: org:member
- Route: `/o/:org/messages/:member`
  - Screen: one conversation: the newest five messages (`MESSAGES_SHOWN`, C2) and the composer (§6.3)
  - Right: org:member
- Route: `/o/:org/messages/:member/all`
  - Screen: its full list: every message of the conversation, newest first (§6.3)
  - Right: org:member
- Route: `/o/:org/workgroups`
  - Screen: workgroups (§7.2)
  - Right: org:member (edit: admin)
- Route: `/o/:org/w/:wg/pulls`
  - Screen: pull requests of a workgroup, a secondary page of the one entry "Pull Requests" (owner decision of 2026-12-19): the summary, the ten that need a person first, "Fix conflicts" (§5.6, KOR-48, calm pages WP-6); `/o/:org/pulls?people=1` of before is replaced by the default workgroup's `/o/:org/w/:wg/pulls?people=1`
  - Right: wg:read (link, fix: wg:write)
- Route: `/o/:org/w/:wg/pulls/all`
  - Screen: its full list: every open pull request linked to a task of the workgroup with search, the filters age, responsible person, merge state and auto-merge and three orders, the newest first by default while `pulls_one_page` is on, else what needs action first (§5.6);
    with `?held=unknown` the linked pull requests whose state the hub does not know, each with its reason, and `&reason=` for one reason (ADR-1516 section 15);
    with `?list=involved&epoch=&tag=` every task that worked on the link of that epoch and tag, for a link that names no pull request here (ADR-650)
  - Right: wg:read (link, fix: wg:write)
- Route: `/o/:org/w/:wg/pulls/people`
  - Screen: every responsible person of the open pull requests older than 24 hours of the workgroup with the hub's numbers, search and two orders (§5.6, PR-STALE-BY-PERSON)
  - Right: wg:read
- Route: `/o/:org/w/:wg/pulls/obligations`
  - Screen: the merged pull requests of the workgroup whose reviews or fixes are pending, with search (§5.6, ADR-1153 decision 8)
  - Right: wg:read (fix: wg:write)
- Route: `/o/:org/w/:wg/pulls/release-keys`
  - Screen: every key the person can approve a production release with, the sign-in passkeys first, each with its kind, fingerprint and allowed-signers line, with search and two orders (§5.6, ADR-1821 section 2); "Use this key for approvals" chooses the key the approval pages offer first
  - Right: wg:read (the keys are the person's own, `GET /v1/me/approval-passkeys`)
- Route: `/o/:org/pulls/all`, `/o/:org/pulls/people` and `/o/:org/pulls/obligations`
  - Screen: none: the default workgroup's addresses of before are replaced by the same page of the default workgroup (`/o/:org/w/:wg/pulls/all`, `/people`, `/obligations`), query and fragment kept (ADR-1516 section 6)
  - One page: while the feature `pulls_one_page` is on, the landing page `/o/:org/w/:wg/pulls` leads to `/o/:org/pulls?wg=<wg>` instead, query kept, and takes the defaults of the one page (ADR-1516 section 9)
  - List pages: the sub-pages `/all`, `/people` and `/obligations` of the workgroup are the list pages of the one page's lists, whatever the switch says (ADR-1516 section 12)
    - they have no defaults: an address that names no person and no age shows every entry, so a link of the one page names both choices
  - Right: wg:read
- Route: `/o/:org/repos/:owner/:name/branches`
  - Screen: every red check, row of the lists and pull request in question behind the red branches of one repository, with search, two orders and the filters branch, cause and kind, and above them the repair of each cause (§5.5b, ADR-4679, ADR-4983)
  - Right: org:member
- Route: `/o/:org/repos`, `/o/:org/repos/all`, `/o/:org/repos/:owner/:name` and `/o/:org/repos/:owner/:name/pulls`
  - Screen: the central repository overview: the core repositories with the hub's figures, every one, one repository with its first five pull requests and the user's own ignore list, and every pull request of it (§5.5b, ADR-1035 section 7, ADR-1137 sections 7 and 9)
  - Right: org:member
- Route: `/o/:org/repos/measuring`
  - Screen: the measuring runs of develop: the repositories a run can be started for, the setting, the newest runs with their state, counts and pull request (§5.5b, ADR-2852)
  - Right: org:member (start, stop and setting: org:admin)
- Route: `/o/:org/repos/measuring/runs/all`
  - Screen: every measuring run, the newest first, with search and the filters repository and state (§5.5b, ADR-2852)
  - Right: org:member (stop: org:admin)
- Route: `/o/:org/repos/measuring/nights/all`
  - Screen: every night without a measuring run of a measured repository, the newest or the oldest first, with search and the filters repository and reason (§5.5b, ADR-2852)
  - Right: org:member
- Route: `/o/:org/repos/measuring/given/all`
  - Screen: every row of develop that needs a person before it is too old, the first that is too old first, with search and the filters repository and kind (§5.5b, ADR-2852)
  - Right: org:member
- Route: `/o/:org/repos/:former`
  - Screen: none: an address of before with one segment (the watched repository `/o/:org/repos/:watch`, the retired manage page `/o/:org/repos/manage`; ADR-1137 section 9) is replaced by `/o/:org/repos`
  - Right: org:member
- Route: `/o/:org/pulls`, `/o/:org/pulls/open` and `/o/:org/pulls/repos`
  - Screen: the landing page of the one entry "Pull Requests" (ADR-1516 sections 4 and 5, owner decisions of 2026-12-18 and 2026-12-19), the open pull request overview, a calm page
    - heading, the chart, the hub's two figures, the filter "Responsible person" above the table, the first ten rows "Organization" / "Repository" / "Open pull requests" with "Show all {n}", and every row on the sub-page
    - the repositories, in the hub's order: those of the setting, then the core repositories it does not name, then every other repository of a GitHub owner with an active webhook into the hub
    - a repository of such an owner that the hub cannot read, or an archived one, is in no figure: one sentence says how many there are, and an admin finds each by name with its reason at the end of the sub-page's table (`Unreadable`, `core/repos/openCounts.ts`); any other member gets the number alone
    - each repository a link to its open pull requests, and a link to the pull request pages of the workgroups; a dash where the hub holds no count; one read at a time, live and every 20 s while visible
    - the filter "Responsible person" (default "All") of the calm filter bar on both pages, the choice in the address (`?person=`), its counts the hub's for that person (ADR-1516 section 6)
  - Chart, only while `pulls_one_page` is off: the open pull requests over time at the top of the landing page, below the heading (ADR-1516 section 8), the page's one exception to the calm pages (C6, C14; ADR-796 section 10); it follows the filter "Responsible person" through the address
    - every point counts the repositories that count now (ADR-1516 section 17), as on the overview below (`OpenPullHistory.tsx`)
  - Overview: while the feature `pulls_one_page` is on, `/o/:org/pulls` is an overview of figures without a single pull request instead (ADR-1516 section 15, `OnePullsPage.tsx`)
    - every figure is one value the hub stored and the link to the list it counts, with the page's workgroup, person and age; the page computes none, and "–" stands for one the hub does not hold and leads to its list as well, which says what is missing there
    - the list pages: `/o/:org/pulls/open` for every open pull request (`?kind=feature` or `?kind=release` for one kind), `/o/:org/pulls/repos` for the repositories, and `/o/:org/w/:wg/pulls/all`, `/people` and `/obligations` for the workgroup's linked ones, its persons and its merged ones
    - heading: "Pull Requests" with what "open" means behind the i symbol (C15), and the time of the hub's count (`counted_at` of the answer)
    - filters: "Responsible person" and "Age" hold for the whole page (ADR-1516 section 16): no part of it reads or shows a figure of another person or age, which `web/tests/ui/pulls-one-filter.test.tsx` checks for every combination
    - the filter "Responsible person" also offers the pull requests without a responsible person (`?person=none`) and those of a workgroup the user does not read (`?person=hidden`), on this page and on the lists of the counted repositories
    - total: one figure of the set filter directly below the filters, whose label names the person and the age
    - main chart: one bar per responsible person with the number at the bar, the largest first (`people` of `open-counts`, `PersonBars.tsx`); the bars add up to the total, and a bar is the link to the list of exactly its pull requests, with the filter set to its person
    - the course over time stands below the bars and lower than they are (ADR-1516 section 17, `OpenPullHistory.tsx`): every point counts what the total counts, for the set person and age, and the last point is the total; its period (24 hours, 7 or 30 days, `?history=`) is its own choice;
      the total and the course are read together and change on the page at the same moment (`openView.ts`), and a check at GitHub that fails or is held is said beside the line with its time
    - with a person chosen one sentence beside it says that each pull request counts for the person responsible for it today, also in the past; while the hub counts the past anew the page says so and draws no line
    - workgroup: the tabs stand at the linked ones, which alone depend on a workgroup; a person counts over every workgroup the user reads
    - unknown workgroup: for a `wg` of the address that the organization's log does not show as one the user reads, also a malformed one, no request names it, and the page says that the workgroup was not found and falls back to no other
    - the counted repositories are those of the setting, the core repositories and every other repository of a GitHub owner with an active webhook into the hub (ADR-4518), and each further one with an open pull request the platform created, for those pull requests alone (ADR-4675)
    - figures of the counted repositories: one answer of `GET /v1/orgs/{org}/pulls/open-counts` (`limit=1`, with a chosen person also `form=3`, without one no form) for the set filter holds the total, the bars and the cards "What holds them" (each state), "Who acts next" (each actor) and "Kind and task" (feature, release, without a responsible task while no person is chosen)
    - below the cards the link to `/o/:org/pulls/repos`, without the number of repositories, which follows neither filter; the repositories without a current read are named with their number, because of their pull requests only the ones the platform created are in the figures until the hub reads them again
    - that sentence is the link to `/o/:org/pulls/repos?show=uncounted`, which shows exactly these repositories as the hub names them (`show=uncounted` of `open-counts`), as many as the number, with the way to all repositories; the page selects none itself
    - without a row that view has a sentence of its own, never the one of an overview without a repository: that every repository has a current count, or, while the hub's stored state does not name these repositories yet (`uncounted_named` false), that they follow with its next count
    - below it the sentence on the repositories the hub cannot read and the one on those it has not read completely yet, each with the link to the table that names them (`Unreadable`)
    - the link stands only for an admin of the organization, whom the hub names them (`unreadable`, `pending`); the table lists each after the counted ones with its reason: `archived`, `not_installed`, `forbidden`, and for one not read completely yet `not_read_yet`, `read_failing` or `budget_pause`
    - a setting without a repository shows its sentence in place of these figures, with the link to the list of the release pull requests
    - figures of the pull requests linked to tasks of the workgroup (`counts` of `GET /v1/workgroups/{wg}/pr-links?state=open`): open, auto-merge waiting, not told or not read, merged with reviews or fixes pending, state unknown, and the responsible people while no person is chosen; with an unknown state one figure per reason
    - refresh of the figures of the counted repositories: on every live frame `pulls`, every 20 s while the page is visible, when it becomes visible or its window gets the focus again, and after a reconnect (`useOrgRead`)
    - refresh of the figures of the linked ones: on every live frame `pr_links` of the workgroup, which the hub sends once it stored a changed list or figure, and after a reconnect (`useLinkQuery`); no interval reads them
    - both are read one at a time with at most one follow-up, and the figures shown stay until the answer
    - then "Who worked on a pull request?", closed until asked for (C6); "Link a pull request" stands on the list of the open linked ones and the entry of the production release on the list of the release pull requests
    - defaults: an address without a person means "Mine" and one without an age "> 24h", each for itself; with `#people` or `otask=none` an address without a person means "All"; the controls show it, nothing is read without it and the address stays as it was opened (`core/pulls/filters.ts`, `open-pulls/filters.ts`, ADR-1516 section 9, amendment of 2026-12-26)
    - "All" stands in the address as `?person=all` and `?age=all`; the links of the page and the way back from one repository name both choices, and a link inside the platform that promises every pull request names both as `all`
    - nothing matches: one sentence with "Show all" directly below the filters while the hub's stored total of the chosen filters is zero, which sets both filters to `all` in one entry of the history
    - why the figures of the counted repositories and those of the linked ones differ stands behind the i symbol beside the heading of the linked ones (C15)
  - `/o/:org/pulls/open` (ADR-1516 sections 10 and 15, contracts/changes/PULLS-EVERY-OPEN.md, `EveryOpenScreen.tsx`): the hub's list of every open pull request of the counted repositories, with or without a task (`GET /v1/orgs/{org}/pulls/open-all`)
    - each row has the four columns of ADR-1516 section 15: the pull request (repository and number as the link to GitHub, title, author, responsible task and person or "No task"), "State and what blocks it", "What happens next" and "Opened"
    - the state, the blockers, the next actor and the next step are the hub's stored `state`, `blockers`, `next` and `work`; a blocker the state already names is not repeated
    - a pull request the hub's merge decision holds is no ready one: its row, here and on the page of one repository, names the condition of the hub's answer (`merge_hold`, `pulls.every.hold`, `repos.pull.hold`)
    - what happens next (the hub's field `work`, ADR-3368): running, ordered, waiting for an event, the owner's merge or "Nothing is running", with the step, who has it, since when and until when; a time the hub does not know is not shown, and for a pull request the hub has not worked out yet the row says so
      - while something repeats without an end (`work.repeats`, ADR-4718) one more line names it with its count: how many rounds there were so far, or how often the same job came again without a result
    - filters repository, state, age, "No task" (while no person is chosen), "Who acts next" and "Kind", orders newest, oldest, last change and state, all sent to the hub and kept in the address (`orepo`, `ostate`, `oage`, `otask`, `onext`, `kind`, `sort`)
    - the filter repository offers every repository the hub counts (`GET /v1/orgs/{org}/pulls/open-counts` without a limit), above ten choices as a searched field
    - it shows the total the hub stored for exactly its filters, and no number where the hub stores none (`total` null); a person counts over every workgroup the user reads, as on the overview
    - every read names the form of the answer, `form=3` with a chosen person and `form=2` without one, which a hub from before knows and which means the same there; `?ostate=review` of a kept link holds both states of a review with the hub's one figure
    - with `?kind=release` it holds the entry of the production release (`ReleaseCard`) for a person who may release
  - Former addresses: an address of `/o/:org/pulls` with a search text (`#q=`, `#list&q=`), a filter or an order other than the first (`sort`) of the linked list goes on to the list page of the linked pull requests, `#obligations&q=` to that of the merged ones, and one with a filter or order of the list of every open pull request (`osort` among them) to `/o/:org/pulls/open`
    - with choices of both lists the section of the address (`#list`, `#open`) decides; without one a filter of the linked list goes first, then the list of every open pull request, then the order of the linked list
    - the list it opens offers one link to each other list the address named choices of, with these choices (`FormerLists.tsx`); they go along in the history entry, which a filter change hands on, so the address holds only what its own list reads and the links stay after a reload
    - `#people` and `#obligations` show the figures of the linked ones
  - Both, the overview and the list pages:
    - the chosen person reaches the hub as the query `person` of the workgroup's lists (contracts/changes/PULLS-ONE-PAGE.md) and of the list of every open pull request, on the page and on the list pages alike
    - without the feature `pulls_one_page` the hub answers no list of every open pull request, and `/o/:org/pulls/open` leads to the landing page
    - volume: the overview holds no pull request, and the list pages keep the window of heavy rows (`PULLS_MAX_ROWS`, §5.6 "Volume")
    - age filter: while the feature `pulls_age_filter` is also on, the filter "Age" (All, > 24h, > 3d, > 7d; the segmented control, `age.tsx`) stands beside "Responsible person" (ADR-1516 section 11)
    - the chosen age stands in the address as `?age=` (`24h`, `3d`, `7d`, `all`; the former `stale` reads as `24h`), goes with the links between the pages and reaches every read of the page as the query `age` (contracts/changes/PULLS-AGE-FILTER.md)
    - the list of every open pull request takes the chosen age for its rows and totals, and its own filter "Age" (`oage`) is not shown while the feature is on
    - the chart shows the slots before the figures by age as a gap with one sentence since when they exist
  - Right: org:member (the workgroup's parts: wg:read; link, fix: wg:write)
- Route: `/o/:org/pulls/repos/:owner/:name`
  - One page: while the feature `pulls_one_page` is on, this address leads to `/o/:org/pulls/open?orepo=<owner>/<name>` with its person, age, workgroup, order and search text kept, and every link to a repository leads there directly (ADR-1516 section 15); without it, as follows
  - Screen: the open pull requests of one repository the overview counts, exactly the ones its count counts, a full-list sub-page in the shared shell (C4): search, three orders, the filter "Responsible person" of the filter bar (C5), the shared windowed list, which reads the next page of 50 while scrolling (`?pages=`, at most 20), and the way back
    - live and every 20 s while visible (ADR-1516 sections 5 and 6)
    - an order other than the newest number first reads every page before it shows a row
  - Defaults: none; an address without a person shows all, and the way back names the choice, "All" as `all` (ADR-1516 section 9)
  - Right: org:member
- Route: `/o/:org/open-pulls` and `/o/:org/open-pulls/all`
  - Screen: none: the former addresses of the overview are replaced by `/o/:org/pulls` and `/o/:org/pulls/repos`, query and fragment kept (ADR-1516 section 5)
  - Right: org:member
- Route: `/o/:org/starts`
  - Screen: who started whom: the start tree of the sessions of the organization, pins (§5.3a, ADR-715)
  - Right: org:member (only readable workgroups)
- Route: `/o/:org/w/:wg/settings`
  - Screen: workgroup settings: repositories, protected branches, PR draft default (§8.1)
  - Right: wg:read (edit: wg:write)
- Route: `/o/:org/workgroups/:wg/vms`
  - Screen: every outdated VM of a workgroup with what holds it, `?vm=` one VM, `?kind=` its holds, the sessions that move along or the ones that continue without its state (§7.2)
  - Right: wg:read
- Route: `/o/:org/w/:wg/settings/logs`
  - Screen: every production log query of the workgroup, newest or oldest first, with search and the filter by outcome, all the hub's (§12.8b)
  - Right: wg:read
- Route: `/o/:org/w/:wg/settings/profiles`
  - Screen: every rights profile usable in the workgroup (§8.0)
  - Right: wg:read (edit: wg:write, the organization's: admin)
- Route: `/o/:org/w/:wg/settings/merge-grants`
  - Screen: the full list of the merge grants of the workgroup, newest first or by name, 50 a page from the hub while scrolling, with search and the filter of their state (§8.1, ADR-796); only while the hub has `merge_requests` on, else it says that the hub merges nothing
  - Right: wg:read (revoke: admin or merge manager)
- Route: `/o/:org/w/:wg/settings/merge-managers`
  - Screen: the full list of the merge managers of the organization, newest first or by name, 50 a page from the hub while scrolling, with search and the filter of their state (§8.1, ADR-796); only while the hub has `merge_requests` on, else it says that the hub merges nothing
  - Right: org:member (end a right: admin)
- Route: `/o/:org/w/:wg/settings/deploy-targets`
  - Screen: the full list of the deploy targets of the workgroup, newest first or by name, 50 a page from the hub while scrolling, with search, each with its status and its actions (§8.1, ADR-796)
  - Right: wg:read (retire: wg:write)
- Route: `/o/:org/w/:wg/settings/deploy-targets/:target/people`
  - Screen: the full list of the people whom a session may ask to approve a deployment to that target, in the order of the target or by name, with search (§8.1, ADR-796)
  - Right: wg:read
- Route: `/o/:org/devices`
  - Screen: devices (§7.3)
  - Right: org:member (edit: admin / private-org writer)
- Route: `/o/:org/devices/all`
  - Screen: every device of the organization, `?state=retired` the retired ones still to remove (§7.3)
  - Right: org:member (the retired ones: admin)
- Route: `/o/:org/devices/invites`
  - Screen: every open device invitation (§7.3)
  - Right: org:admin
- Route: `/o/:org/devices/:device`
  - Screen: one device: its card with the first ten VMs of the reader's workgroups on it (§7.3)
  - Right: org:member
- Route: `/o/:org/devices/:device/vms`
  - Screen: every VM of the reader's workgroups on one device, `?vm=` one VM with its sessions (§7.3)
  - Right: org:member
- Route: `/o/:org/monitoring`
  - Screen: monitoring (§9.1)
  - Right: org:member
- Route: `/o/:org/monitoring/unassigned`
  - Screen: monitoring entries not assigned to a listed device or VM (§9.1)
  - Right: org:member
- Route: `/o/:org/monitoring/runner-usage`
  - Screen: the full list of "Who used how much" of the monitoring page, only while the hub has `device_capacity_charts` on (§9.1, `08-monitoring.md` §6.3)
  - Right: org:member (only sessions of readable workgroups count)
- Route: `/o/:org/audit`
  - Screen: audit (§9.2)
  - Right: org:member (scope per `03-api.md` §4.11)
- Route: `/o/:org/github`
  - Screen: company GitHub accounts of the organization (§8.1, KOR-47)
  - Right: org:admin
- Route: `/o/:org/github/all`
  - Screen: the full list of these accounts (§8.1, ADR-796)
  - Right: org:admin
- Route: `/support/:org/:wg/:task/sessions/:session/files`
  - Screen: the full list of a run of file changes of a released task (§12.8a, ADR-096, ADR-796)
  - Right: an active release of the workgroup to support
- Route: `/support/:org/:wg/:task/operations/:operation/result`
  - Screen: the full list of the issues, pull requests or comments one operation of a released task answered with (§12.8a, ADR-096, ADR-796)
  - Right: an active release of the workgroup to support
- Route: `/community/mutes`
  - Screen: the full list of the muted users of the community, behind "Show all {n}" of the dialog "Muted users" (`14-community.md` §6)
  - Right: community moderator
- Route: `/notifications`
  - Screen: notification center (§6.2)
  - Right: user
- Route: `/orchestrator`
  - Screen: the user's one hosted orchestrator (ADR-320, ADR-763, 11-agent-access.md §11a): opening the page finds it, or creates it on first use (the hub refuses a second one), continues it and opens its task; no list, no "New orchestrator"; the hub's status while it starts, "Try again" after a refusal.
    It shows the state as the hub computes it (`status`: starting with its step, paused with the reason, since when and when it continues, "Jetzt fortsetzen" where possible) while the orchestrator is created or started, continued and approved in the background (ADR-320 §1a)
    The page belongs to no organization (ADR-763 §3a): once the orchestrator runs it shows its task here, and opening or using it never changes the selected organization.
    While the task is shown the live channel of the private organization runs without making it the active one (`AppSession.show`), and its frames belong to that organization (`session.liveOrg`).
    A click on a link of the page to the orchestrator's own task stays at `/orchestrator`, "← Tasks" leads to the start page of the selected organization, and an old link `/o/<private org>/t/<task>` to it is redirected to `/orchestrator` with its search and fragment.
    The parts of the task page (authors, attachments, the links of a browser session, key links) work in the task's org, not in the selected one (`ui/task-org.ts`).
  - Right: user
- Route: `/monitors`
  - Screen: the monitors of the tasks the user reads: the hub's six figures and the ten most recently changed monitors, "Show all {total}" (§5.1d, ADR-940 §8, ADR-796); outside the navigation tree, reached from a task's monitor block (§5.2b)
  - Right: user
- Route: `/monitors/all`
  - Screen: its full list: every monitor the hub lists with search, order and the state filter (§5.1d, ADR-796)
  - Right: user
- Route: `/github/:owner/:repo/pull/:number`
  - Screen: the overview of one pull request by the path of its address on GitHub: its links in every organization and workgroup the user reads, who is responsible and who else took part (§5.6b, PR-DEEP-LINK); outside the navigation tree, reached by its address
  - Right: user (every link: wg:read; actions: wg:write)
- Route: `/github/:owner/:repo/pull/:number/all`
  - Screen: its full list: every link of that pull request with search and the orders newest and oldest first (§5.6b, ADR-796);
    with `?list=` one other whole list of the page instead:
    `release` every workgroup of the release approval, `reviews` every organization with the reviews of the release,
    `involved` (`&org=&wg=`) every task that worked on it in one workgroup, `tasks` (`&org=`, `&without=<wg>`) every task that took part in the organization,
    `records` (`&org=`) every record of its earlier heads, `findings` (`&org=&record=`) every finding of one review,
    `blockers` (`&org=`) everything its stored decision still misses, `passed` (`&org=&act=`) everything one act of a person passed over
  - Right: user (every link: wg:read; actions: wg:write)
- Route: `/github/:owner/:repo/pull/:number/ci-starts/:wg`
  - Screen: the full list of the starts of checks of that pull request in one workgroup, newest first, 20 a page from the hub while scrolling, with search and the orders newest and oldest first (§5.6b, ADR-796; docs/platform/pull-request-records.md, "The comments end"); only while the hub has `ci_start_action` on, else it says that the action is off
  - Right: user (the starts: wg:read)
- Route: `/github/:owner/:repo/pull/:number/notes/:org`
  - Screen: the full list of the notes of tasks about that pull request in one organization, newest first, 20 a page from the hub while scrolling, with search, the filter by class and the orders newest and oldest first (§5.6b, ADR-796, ADR-2925)
  - Right: user (the notes: org:member; their texts: wg:read)
- Route: `/github/:owner/:repo/pull/:number/merge-history/:org/:wg`
  - Screen: the full list of the transitions of the newest merge of that pull request in one workgroup, newest or oldest first, 50 a page from the hub's audit while scrolling, with search (§5.6b, ADR-796); only while the hub has `merge_requests` on, else it says that the hub merges nothing
  - Right: user (the merge: wg:read; its transitions: the right of the audit)
- Route: `/github/:owner/:repo/pull/:number/release/:org/:wg`
  - Screen: everything the release pull request `staging` -> `main` brings, as one list: its checks, pull requests, migrations and feature switches, by part or by name, with search and the filter `?part=` (§5.6b, ADR-796, ADR-1821 section 12); only while the hub has `merge_requests` on, else it says that the hub merges nothing
  - Right: user (the overview: wg:read)
- Route: `/github/:owner/:repo/pull/:number/release-steps/:org/:wg`
  - Screen: the full list of the steps the production target reported of that release, in the order of the rollout or newest first, with search (§5.6b, ADR-796, ADR-1821 section 11); only while the hub has `merge_requests` on, else it says that the hub merges nothing
  - Right: user (the status of the target: wg:read)
- Route: `/github/:owner/:repo/pull/:number/release-sign/:org/:wg`
  - Screen: the page a release is approved on: every line of the release text with the approval's one button, and above it the open checks an admin releases in spite of (§5.6b, ADR-1821); only while the hub has `merge_requests` on.
    As steps (`?step=`), without search and sort (the exception of C4, §12.3c): every open check to confirm where more than ten are open (`checks`), every check GitHub requires (`required`), every approval given (`approvals`) and every open condition the person's own act passes over (`conditions`)
  - Right: user (the overview and the approvals: wg:read; the approval: a live release grant, or wg:write with the person's own act of ADR-3726)
- Route: `/github/:owner`
  - Screen: the overview page of a GitHub owner: its maintained repositories with their pull requests, branches, release pull requests, test runs and endpoints (§5.6c, ADR-2895); outside the navigation tree, reached by its address
  - Right: user (every repository: org:member)
- Route: `/github/:owner/tests`, `/github/:owner/endpoints` and `/github/:owner/ignored`
  - Screen: the full lists behind its figures: the test runs, the endpoints and the ignored entries of both, 100 a page from the hub while scrolling, filtered by repository, state and branch (§5.6c, ADR-796)
  - Right: user (every repository: org:member)
- Route: `/github/:owner/ignored/repositories`
  - Screen: every maintained repository of that owner with its ignored measurements and tests, with a search over the names and two orders (§5.6c, ADR-3234)
  - Right: user (every repository: org:member)
- Route: `/settings`
  - Screen: account and security: the account ID, passkeys and recovery code, connected agents, sign out (§3.6, §8.3; ADR-642: a former anchor `/settings#<section>` leads to the page of that section)
  - Right: user
- Route: `/settings/passkeys`
  - Screen: every passkey of the account, newest or oldest first (§3.6)
  - Right: user
- Route: `/settings/confirmations`
  - Screen: every open confirmation of a step of the person, newest or oldest first, with search in the method, the route and the target (§8.3, ADR-1750; feature `step_confirmation`)
  - Right: user
- Route: `/settings/agents`
  - Screen: every agent ever connected to the account, newest first, oldest first or by name, `?state=live|ended` the orchestrators or the earlier agents (§8.3)
  - Right: user
- Route: `/settings/activity`
  - Screen: every row of the account's audit, newest or oldest first (§8.3)
  - Right: user
- Route: `/settings/preferences`
  - Screen: personal rules, push notifications, language, and the appearance – the theme (§2.5, §8.2a, §10.6, §12.3a)
  - Right: user
- Route: `/settings/preferences/push`
  - Screen: every push device of the account, newest or oldest first (§10.6)
  - Right: user
- Route: `/settings/connections`
  - Screen: GitHub, mailboxes (§8.1), Telegram (§8.4), agent vault (§8.5)
  - Right: user
- Route: `/settings/connections/github`
  - Screen: every GitHub account of the user (§8.1)
  - Right: user
- Route: `/settings/connections/mailboxes`
  - Screen: every mailbox of the user, newest change first or by name (§8.1)
  - Right: user
- Route: `/settings/connections/mailboxes/workgroups`
  - Screen: every workgroup one mailbox is released to, in the order of the release or by name (`?mailbox=`, §8.1)
  - Right: user
- Route: `/settings/connections/vault`
  - Screen: the full list of one collection of the agent vault (`?collection=`, §8.5, ADR-796)
  - Right: user
- Route: `/settings/connections/vault/workgroups`
  - Screen: every workgroup one item of the agent vault may be used in (`?item=`, §8.5)
  - Right: user
- Route: `/subscriptions`
  - Screen: the overview of the category "AI subscriptions", "My subscriptions": the hub's figures, how many subscriptions wait for the user, the totals per category and provider, one link to the list of the subscriptions and the two charts, no list (§4.0 "My subscriptions", ADR-091, ADR-796)
  - Screen: below the hub's figures the line of the urgency rule while its switch is on (ADR-1148).
  - Right: user
- Route: `/subscriptions/all`
  - Screen: the one list of the subscriptions, one row each: the user's own and those of another owner the user's sessions may use, each with its state, login, row menu and windows; search, filters and "Sort by" (§4.0 "My subscriptions", ADR-091, ADR-703, ADR-754)
  - Right: user
- Route: `/subscriptions/orgs`
  - Screen: the subscriptions of the user's organizations that wait for a login or check, one row each with its login and own mailbox, above them the notices of the organizations; search, "Sort by" and, with several organizations, their filter (§4.0 "My subscriptions", ADR-1892, ADR-796)
  - Right: active admin of an organization, while the hub has `org_subscriptions` on (else the not-found page; a user who is no admin reads that the page is for admins)
- Route: `/subscriptions/paused`
  - Screen: every organization of the user that holds a task by its urgency now, the most held first, each the link to its paused tasks (§4.0 "My subscriptions", ADR-1148; feature `urgency_quota_pause`)
  - Right: user
- Route: `/subscriptions/limits/:subscription`
  - Screen: the refusals and limits of one own subscription, reached from its third level on the full list: every limit the hub made of it, newest first, with what ended it, 50 at a time while scrolling, search and the filters kind and state (`GET /v1/subscriptions/{id}/limits`, SUB-LIMITS, ADR-796)
  - Right: user
- Route: `/subscriptions/usage`
  - Screen: who used how much of the user's subscriptions: the figures of the people and the eight people who consumed most (`PEOPLE_SHOWN`, C2), the subscriptions only as each person's detail (owner decision 2026-12-11) (§4.0 "Who used how much", ADR-103)
  - Right: user
- Route: `/subscriptions/usage/people`
  - Screen: its full list: every person of the period with search and order (§4.0, ADR-796)
  - Right: user
- Route: `/subscriptions/usage/all`
  - Screen: the view per subscription, a secondary link: every subscription of the period with search, order and filters (§4.0, ADR-796)
  - Right: user
- Route: `/subscriptions/usage/:subscription`
  - Screen: one subscription: its people, their tokens and their ten latest sessions (§4.0, ADR-796)
  - Right: user
- Route: `/subscriptions/usage/:subscription/people/:person`
  - Screen: every session of one person on one subscription in the period, the latest use first (§4.0, ADR-103)
  - Right: user
- Route: `/subscriptions/manage`
  - Screen: manage the Claude and ChatGPT subscriptions: add, and the ones that need attention first with their actions – log in, name, use, log out, move to an organization, remove (§8.2)
    For an active admin of an organization also its subscriptions of both agent programs, with the same actions (§8.2, ADR-1882)
  - Right: user
- Route: `/subscriptions/manage/all`
  - Screen: its full list: every subscription with search, order and filters (§8.2, ADR-796); with `?org=<id>` the full list of that organization's subscriptions, for its active admins
  - Right: user
- Route: `/subscriptions/access`
  - Screen: model access, credentials, model access of the organization, and for an active admin the KAS login of each of its organizations (switches `org_kas` and `org_subscriptions`, §8.2)
  - Right: user
- Route: `/o/:org/billing`
  - Screen: credit and usage of the organization (12-billing.md §9)
  - Right: org:member
- Route: `/o/:org/billing/credits`
  - Screen: every entry of the credit history, newest first (12-billing.md §9)
  - Right: org:member
- Route: `/o/:org/billing/days`
  - Screen: every day of the last 30 with usage, newest first (12-billing.md §9)
  - Right: org:member
- Route: `/o/:org/billing/workgroups`
  - Screen: the usage of the last 30 days of every workgroup, the largest amount first (12-billing.md §9)
  - Right: org:member
- Route: `/o/:org/billing/people`
  - Screen: the usage of the last 30 days of every person, the largest amount first (12-billing.md §9)
  - Right: org:member
- Route: `/o/:org/billing/prices`
  - Screen: every model price of the price list in force (12-billing.md §9)
  - Right: org:member
- Route: `/o/:org/billing/market-prices`
  - Screen: every market price with its source, newest first (12-billing.md §9)
  - Right: admin
- Route: `/o/:org/skills`
  - Screen: the organization's skill source and the source of each workgroup (§8.2b, ADR-433)
  - Right: org:member
- Route: `/o/:org/settings/task-handling`
  - Screen: the organization's role models and preselected task handling (§8.6, ADR-1012); only while the feature `task_handling` is on
  - Right: org:member (edit: admin)
- Route: `/o/:org/settings/pull-overview`
  - Screen: the organization's list of the repositories that come first in the open pull request overview, one `owner/name` per line (ADR-1516 section 1); after them the overview shows the core repositories and every other repository of a GitHub owner with an active webhook into the hub
  - Right: org:member (edit: admin)
- Route: `/o/:org/settings/merge-rules`, `…/all`
  - Screen: when the hub merges, per repository and target branch: the first ten stored rules, and the full list (`FullListPage`, list `merge-rules`) with, for an admin, the form that sets one rule (ADR-1153, amendments of 2026-12-26 and 2026-12-27; ADR-3374; ADR-3478; ADR-3826, amendment of 2026-12-28)
    The form offers the release gate for `main` alone, and the repair of ignored test runs, the verified verdict on the heavy test rows and the hub's judgement of the database change notice for every other branch.
    Below the first rules the card of the organization's release branches, whose runs a session never re-runs: the names, and for an admin one line that saves the whole list, an empty one only with its own check mark (ADR-3800, amendment of 2026-12-29)
  - Right: org:member (edit: admin)
- Route: `/o/:org/milestones`, `…/all`, `…/new`, `…/:milestone`, `…/:milestone/edit`, `…/:milestone/prs`, `…/:milestone/tasks`, `…/:milestone/items`
  - Screen: milestones: the overview, the full list, the form, one milestone and the full lists of its three sections (ADR-1049 §9; hidden while the feature `milestones` is off).
    The page of one milestone reads and shows at most ten rows of each section and of "What is missing", with the hub's numbers on the ways to the lists; `?missing=1` on `…/prs` and `…/items` lists only what is missing.
    The full list `…/all` has a search over the titles and stands in the hub's order (the open ones by target, the ended ones by their newest change).
    It can be ordered by title as well: titles are sealed, so the hub cannot order by them, and the page reads the whole list first and keeps the hub's order until then.
    The overview offers no order, because it reads only the first ten.
    The lists of the sections have a search; the pull requests stand with the not merged ones first, the tasks in the order they were added (or the newest first), the checklist in its own order, and each list can be ordered by name.
  - Right: org:member (a workgroup milestone: wg:read)
- Route: `/platform/invites`
  - Screen: platform invitations (§7.4)
  - Right: platform:inviter
- Route: `/platform/invites/all`
  - Screen: every platform invitation, newest or oldest first, with search by the ID (§7.4)
  - Right: platform:inviter
- Route: `/platform/operations/sources`
  - Screen: the operations sources: each registered hub environment and the live tests with their newest results (§7.7)
  - Right: platform:admin
- Route: `/platform/fleet`
  - Screen: the platform's devices and VMs: the figures and one row per device (§7.6)
  - Right: platform:admin
- Route: `/platform/fleet/all`
  - Screen: its full list: every platform and org device with search, order and filters (§7.6, ADR-796)
  - Right: platform:admin
- Route: `/platform/fleet/work-starts`
  - Screen: its full list of scheduling: every device with central work starts waiting, with search and order (§7.6, ADR-796)
  - Right: platform:admin
- Route: `/platform/fleet/:device`
  - Screen: one device with its values, its VMs in groups and the memory inside them (§7.6, ADR-796)
  - Right: platform:admin
- Route: `/platform/fleet/:device/vms`
  - Screen: the VMs of one device, with search and the filters by group and state (§7.6, ADR-796)
  - Right: platform:admin
- Route: `/platform/fleet/:device/orgs`
  - Screen: every organization one device serves, with search (§7.6, ADR-796)
  - Right: platform:admin
- Route: `/platform/alerts`
  - Screen: every alert rule of the platform with its state, the most urgent first, with search, order and the filter by state (§7.6a, ADR-4754)
  - Right: platform:admin
- Route: `/platform/operations`
  - Screen: the state of every item in operation: the number per colour and the worst ones (§7.8, ADR-4753)
  - Right: platform:admin
- Route: `/platform/operations/all`
  - Screen: its full list: every item, by kind or the worst first (§7.8, ADR-4753)
  - Right: platform:admin
- Route: `/security`
  - Screen: security page (§10.5)
  - Right: anon
- Route: `/offers`
  - Screen: offers and prices: what an agent gets, the sizes, the Mac mini and the calculator (§2.4b)
  - Right: anon
- Route: `*`
  - Screen: not found
  - Right: –

The fragment of `/invite#<code>` is read once, then removed with `history.replaceState` so it does not remain in
history; it is never sent to the hub, logged or stored.

Every way into the app that used to name `/` names `/app`: the sign-in without `next`, "to my account" of an
invitation, the end of a recovery, leaving an organization, "Home" of the not-found and "not available" pages, the brand
of the app's header while unlocked (anonymous: `/`) and the start URL of the installed app (§10.6).

**Unique name of an organization** (ADR-2813).
An organization may have a unique name; its addresses then read `/o/<name>/…` instead of `/o/<ID>/…`, on every page below `/o/:org`.

- Inside the app every location, route parameter and request carries the ID; the browser's address and the `href` of every link carry the current name.
- One place translates: the router's history (`ui/history.ts`, pure functions in `core/org/unique-name.ts`).
  Its `location` and `listen` turn a current or former name into the ID, its `push`, `replace` and `createHref` turn the ID into the current name.
  Only the segment after `/o/` is translated; `/support/:org/…` and every other address stay as they are.
- The names come with `GET /v1/me` alone (`orgs[].unique_name`, `orgs[].former_names`).
  There is no request that resolves a name, and the page view of a known name or of an ID of the user's own organizations asks for no more than before.
- When the names become known or change, the address is replaced in place: the same history entry with its state, query and fragment, no navigation and no request.
  The links of the page follow at once (`ui/shell/NamedLinks.tsx`).
- A name that reaches the router untranslated (opened before the sign-in, `next=` of the sign-in, a push message) becomes the ID in the shell, before any screen mounts and before the organization becomes the active one.
- Links with the ID and with a former name keep working for ever; without a name every address shows the ID as before.
- An organization the user does not belong to is the not-found page in place of the screen, the same for an unknown name, a foreign name and a foreign ID.
  For a foreign ID the client reads `GET /v1/me` once, because the organization may have been joined in another browser.
- The stream frame `org` makes the browsers whose stream is of that organization read `GET /v1/me` again.
  A tab that shows another organization hears nothing of it, so a push message can lead to a name its profile does not know yet.
- For a name no organization of the profile has, the shell therefore reads `GET /v1/me` once more before it says "not found", and opens the page when the name is known then.
  That is one read per navigation to such a name; the screen area shows its loading state meanwhile, and a read that fails ends in "not found".
  The page the app starts with and the one the sign-in leads to come right after the first read of the profile and ask for nothing more.
- Reads of `GET /v1/me` may overlap: an answer that arrives after the one of a later read is dropped (`AppSession.loadMe`), so an older name never replaces a newer one.

### 2.4a Landing page

The public page at `/` ([E-42](../KONZEPT.md#e-42), interpretation [A23](../KONZEPT.md#a-23)).

- **Look.**
  In the look of dfx.swiss: navy page (`dfx-navy #0a3055`), a deeper navy footer and bands (`dfx-deep
  #072440`), panels `dfx-panel #0f3a63`, Inter; the DFX accent red `#f5516c` only for large text (4.0:1 on navy) and
  marks, a darker red `#d42f4c` under white button text (4.8:1).
  The page has no app shell: its own sticky header with
  the DFX logo in white letters and the word "Agent" on the left, anchors to the sections from `md` followed by the
  link "Prices" to `/offers` (§2.4b), and the button top right; its own footer.
- **Button.**
  "Sign in" → `/login` (after the sign-in `/app`); on an unlocked browser "Open app" → the landing org, else
  `/settings` – the target of `/app`.
  The page never redirects: an unlocked browser stays on it until the button is used.
  The same button stands in the hero and in the closing band.
- **What the page sells** ([E-84](../KONZEPT.md#e-84) point 8).
  Autonomous AI agents that run in high numbers, each with everything it needs to work.
  Parallelism is the main advantage: the hero names it, and the features section opens with it (dozens of agents at once instead of the handful a laptop runs, around the clock, each isolated, no artificial limit); the phone and the team are its cards "Live, also on your phone" and the section teams.
  The page is no taller than before the offers (calm pages, criterion C2): the offers, prices and calculator are the page `/offers` (§2.4b).
- **Sections, in this order.**
  Hero (title and lead of the main advantage, the button, "How it works" and "Prices" → `/offers`) · how it works (passkey sign-in, a
  task per request, decide where it matters) · features (parallelism; agents in roles, every action a checked operation, GitHub, work VM / test runs /
  browser, live on the phone, resume) · security (what the server cannot read, where content is processed – the
  execution devices –, link to the security page §10.5) · teams and own resources (rights, shared sessions, whiteboards,
  devices, subscriptions, support release; pricing: no DFX fee with own hardware and own AI access, otherwise tokens and
  the time a VM is held from prepaid credit in USD; agents as users) · closing band (access by invitation, button, DFX support).
  Every statement names a built requirement of `01-requirements.md`; what is a concept only is not shown; each piece
  of information is shown once (§12.3b): the execution devices are named once in security (who holds the keys) and once
  in teams (where the capacity comes from), the access by invitation only in the closing band.
- **Footer.**
  As on dfx.swiss: Resources (Brand Kit, GitHub of this repository, Support, Status),
  Company (Imprint, Privacy Policy, Disclaimer, Terms and Conditions, DFX Services AG) and the address of DFX AG.
  The
  legal entries link the existing DFX pages in the page's language (`docs.dfx.swiss/<de|en>/…`); no legal text is
  written here.
- **Drawings.**
  Own SVG drawings inline (hero: a main agent, its subagents and the checked line of the platform; line
  icons of the features), decorative (`aria-hidden`); no mark other than DFX's.
- **Weight.**
  The page and its texts (area `landing`, `core/i18n/lazy/landing.ts`) are a chunk of their own
  (`build/chunks.ts`), loaded after the first load, without the screens chunk; nothing of a user is read before sign-in.

### 2.4b Offers and prices

The public page at `/offers` ([E-84](../KONZEPT.md#e-84) point 8, [ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md) D14), linked from the hero and the header of the landing page; a calm page in the app's shell like the security page (one purpose; `screens/offers`, texts of the area `offers`).

- **What an agent gets.**
  An Ubuntu VM on request, a whole Mac mini as the dedicated Mac of ADR-325 and more than the visitor's own hardware, without a price there.
- **Prices** (`Offers.tsx`).
  Every figure is the answer of the public hub route `GET /v1/public/vm-offers?agent_ram_gib=<n>&agents=<n>`, requested anonymously; the page checks the answer and formats it, and computes nothing ([E-58](../KONZEPT.md#e-58)).
  The section shows the price of one package as "from … per hour" with the smallest package, the billing granularity of the Ubuntu VMs the route names (`vm_billing_granularity`, "to the second") and that only the time a VM is held is charged.
  It lists exactly the sizes the route answers (class M6 only; today 1, 2, 4, 8 and 12 cores) with cores, RAM, disk space and price per hour in the calm table `ResponsiveTable` (§12.3c, C3: at most ten rows).
  The largest size shows the RAM the route names for it, 24 GiB today; the page claims no more (that it gets the whole VM memory of the device is decided in E-84 point 12 but not built).
- **The Mac mini.**
  Its hour (`mac_per_hour_usd`, what a VM of 12 packages costs, [E-84](../KONZEPT.md#e-84) point 10); "to the second" is never said of the Mac.
  While the route answers `mac_booking: true` (the hub switch of [E-86](../KONZEPT.md#e-86)), the page says that the workgroup books it, that any of its agents can use it without it being erased and that it is erased completely before another customer gets it (E-86 points 2 to 4).
  While it answers `false`, the page says that a Mac mini is held for one task or session and erased before the next one gets it (ADR-325).
  Either way it shows the minimum because of the macOS licence (`mac_minimum_hours`, `mac_minimum_charge_usd`, E-86 point 1) whenever `mac_minimum_hours` is above 0.
  The route names the minimum the hub charges: while the switch is on, that of one booking, at least 24 hours ([ADR-1106](../adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md) §1 and §4); while it is off, that of one assignment under the price list (`12-billing.md` §2).
- **Calculator.**
  Its heading stands open, its fields and figures are behind a `Disclosure`, closed by default, so the page opens within the height of calm pages (criterion C2); the values chosen stay while it is closed and opened again.
  It takes the RAM of one agent (2, 4, 6, 8, 12, 16 or 24 GiB; 8 GiB is today's session VM of four packages) and the number of agents (1 to 1000) and shows the packages in total and the cost per month of continuous running as the figures of the calm `Overview`; the breakdown (packages per agent, the VM per agent, the cost per hour and per day) is behind a `Disclosure`, closed by default.
  The route rounds the need up to the next size offered; when it answers `rounded_up: true`, the calculator says so.
- **No answer.**
  While the route does not answer, or answers another shape (also without a Mac price or without `mac_booking`), the section shows a neutral notice and no figure.

### 2.5 Internationalisation and messages

- Locales `de` and `en`.
  Initial locale = `user_settings.locale` if signed in, else the first supported
  `navigator.languages` entry, else `en`.
  Switch in `/settings/preferences` (`PUT /v1/me/settings`).
- All UI strings come from `core/i18n/<locale>.json`; a unit test asserts both catalogs have the same keys.
  An area whose texts only lazily loaded screens use may live in `core/i18n/lazy/<area>.<locale>.json` and is added
  to the catalogs by `core/i18n/lazy/<area>.ts` when the first of those screens loads (the area `model`, KOR-50), so
  it stays out of the first load (§12.2); the same parity test covers it.
- **Error catalog:** every error code of `03-api.md` §11 and `04-crypto.md` §8 has an entry
  `{title, body, action}` in both languages; unknown codes render a generic message showing the code.
  A unit
  test enumerates the codes from `contracts/` and fails on a missing entry.
  The texts of each locale (`core/i18n/errors.<locale>.json`) are a lazily loaded chunk of their own, not part of the first load (§12.2).
  The start requests the texts of its locale together with the configuration check and waits for them only before the blocking error page.
  The app renders without waiting for them and renders again once they are there, also for the person's own locale and for a locale it switches to; until then, and when their chunk cannot be loaded, an error shows the generic message with its code.
  The first load keeps only the list of the codes (`core/i18n/errors.codes.json`, generated with the catalogs), from which a hub error is mapped onto a known code (§2.6).
- Numbers, money (USD, 4 decimals below 1 USD) and dates via `Intl` with the active locale.

### 2.6 Signed requests and the session

`core/net` signs every non-anonymous request with the session key (`03-api.md` §1).
A browser that stays signed in
renews its session by itself (rule E-40, [ADR-102](../adr/102-stay-signed-in.md)): every minute it looks at the stored
session and takes over an end (or a new key of the same user) another tab wrote; when this browser's last renewal is an
hour old, or less than 5 minutes are left, one tab – under the Web Lock `agent-platform.session-renew` – sends `POST
/v1/session/renew`, signed by the still valid key, and stores the new end (30 days) with the time of the renewal; a
sign-in renews at once.
Otherwise (and if a renewal fails), on `401 session_expired` or less than 5 minutes before
`expires_at` the UI shows a non-blocking "Sign in again" prompt; the re-login (§3.4) replaces the session key without
losing the screen.
`POST /v1/session/end` on explicit sign-out, then IndexedDB session entries and this browser's
device-key entry of the user are deleted and memory is cleared.

## 3. Invitation, registration, login, recovery, passkeys

### 3.1 Invitation screen (`/invite#<code>`)

States and steps (`04-crypto.md` §5.1–§5.3):

- State: `parsing`
  - UI: –
  - Calls: parse code (`invite_code_length`/`invite_code_invalid` → error state with "Check the code")
- State: `lookup`
  - UI: "Checking invitation…" (short, no countdown)
  - Calls: `POST /v1/invites/lookup`
- State: `invalid`
  - UI: one message for unknown/used/revoked/expired (`invite_unknown`), `invite_expired` separately
  - Calls: –
- State: `org_verify` (org invites)
  - UI: –
  - Calls: open package, verify the log **returned by the lookup** (the invitee is not a member yet and cannot call `GET /v1/orgs/{org}/log`); failure → blocking error (`invite_not_in_log`, `log_*`)
- State: `intro`
  - UI: what the invitation grants: org name and workgroup names (from the package fields `org_name`/`wg_names`), the inviter's personal message when the package has one (`message`, rule E-28: a quote marked as the inviter's words, plain text; also on `existing_account`), role, expiry, "You have not joined <org> yet";
    org invitations: "I already have an account – sign in and join" first (the login ceremony, unlock and `accept` in one action), then "New here – create an account with a passkey" with the display name, and a sentence against a second account by mistake;
    platform invitations in a browser with a stored session: "This invitation would create a second, separate account" with "Go to my account" and "Create a second account anyway"; the step waits until the stored session was restored (a session still starting never lands in the new-account path); with a valid session the client goes to `existing_account` directly (KOR-36)
  - Calls: –
- State: `existing_account` (org invites)
  - UI: "Join <org> with your existing account", "You have not joined <org> yet"; one main button: "Join <org> as <name>" when unlocked (the name of the account's own `member.profile` in its orgs), else "Join <org> with my account" (one passkey gesture signs in, unlocks and joins);
    the name is the account's, "Use another name in this organization" opens the field (asked for only when no org of the account has a name); side paths "Use another account", "Create a new account instead" (KOR-36)
  - Calls: login ceremony §3.4 if locked, in the same action; then `accept` with the registered identity (`04-crypto.md` §5.2a); `invite_registered` → error state
- State: `create_passkey`
  - UI: gesture 1: the button "Create passkey" says "Waiting for your device…" while the browser asks for the passkey
  - Calls: `POST /v1/passkeys/register/begin` (ES256 only), `navigator.credentials.create()`, `POST /v1/passkeys/register/finish` (incl. the self-wrap of the user's new `CK_1`)
- State: `unlock_passkey`
  - UI: gesture 2 explained ("Confirm once more to sign in")
  - Calls: login ceremony §3.4; `PUT /v1/me/bundles/{slot}` with the PRF output
- State: `prf_required`
  - UI: §3.3 – the new passkey gave no PRF output: the registration is withdrawn, "Try again with another passkey" returns to `intro` (KOR-22); with PRF the flow goes from `unlock_passkey` straight to `accept`
  - Calls: `DELETE /v1/me/registration`
- State: `accept`
  - UI: progress "Joining …"; a failure (hub unavailable, new release) says "You have not joined yet – try again" with "Try again" in the same tab (the code stays in the screen's memory); a retry after an accept whose answer was lost finds the membership (`GET /v1/me`) and continues with `done`
  - Calls: `POST /v1/orgs/{org}/log` (`accept`) or `POST /v1/orgs` (genesis for platform invites, §3.1.1)
- State: `done`
  - UI: navigate to `/o/:org` with the first-task composer (§4); after an org invitation the header shows "You are now a member of <org>" until closed (KOR-36)
  - UI while the feature `start_net_free` is on: `/o/:org` is the start page of net free, which has no composer; "New task" of each workgroup page holds it (§4.0 "Start page of net free", §5.1, ADR-1189 §5)
  - Calls: –
- State: `missing`
  - UI: no code in this tab (reloaded after the code left the address): "The invitation link is no longer in this tab … Nothing was joined.
    Open the invitation link once more."
    (KOR-36)
  - Calls: –

Cancel handling (`AbortError`, `NotAllowedError`): return to the previous step with "Passkey creation was
cancelled – try again"; never create partial users twice (register/begin is repeated with a new ceremony; the hub
ignores the abandoned one).

#### 3.1.1 Platform invitation

No package.
After gesture 2 (with PRF) the client creates the private organization: name "Privat <display name>" (every locale),
default workgroup named like the org, `OK_1`, `WK_1`, self-wraps (the user's `CK_1` exists since registration), `genesis{private:true}`, profile
events, `member.profile` with the display name entered on the intro screen (required, 1–80 chars), all in
`POST /v1/orgs` with `platform_invite_id` (`04-crypto.md` §5.3).
Org invites also ask for the display name and send
`member.profile` right after `accept`.

### 3.2 Recovery code (KOR-22, ADR-055)

No step of the registration asks for the recovery code, and nothing re-types it.

- **Passkey with PRF (normal case):** after gesture 2 the platform opens.
  No code exists (the unset recovery slot of
  `04-crypto.md` §4.1) and none is shown; no reminder, no banner, no dialog.
- **Code display** (wherever a code is shown): one screen with the code in groups `XXXXX-XXXXX-XXXXX-XXXXX-XXXXXX` in a
  monospace block, "Copy", "Download as text file" (file generated client-side via `Blob`, name
  `agent-recovery-code.txt`), one line saying what it is for here, and **one** button.
  No re-typing, no "Skip".
- **Passkey without PRF:** not accepted for a new account (§3.3 "PRF required"); with ADR-563 (AUTH-06) accepted
  with a passphrase (§3.7).
- **No mandatory code for any account (ADR-563 §9):** where a password or a passphrase is set, one plain sentence
  says that the account cannot be recovered if it is lost (§3.7); nothing else, no code step.
- **Settings** ("Passkeys and recovery", §3.6): "Recovery code" with one line of purpose and, while no code exists (the
  slot is the unset one), one quiet line "You have no recovery code yet."
  The button reads "Create recovery code", or
  "Create a new recovery code" once one exists.
  The browser draws the code, seals the identity in memory with it and
  shows it with "Done"; "Done" runs `POST /v1/me/recovery/begin`, the passkey gesture and `PUT
  /v1/me/bundles/recovery` with `assertion` (KOR-01); an old code stays valid until the hub accepted the new one.
  A
  cancelled gesture keeps the shown code for another try; "Cancel" leaves without sending anything.
- **After a recovery** (§3.5) the new code replaces the used one and is shown with "Continue".

### 3.3 PRF required; `prf_missing` guidance

> **Superseded by ADR-563 §6 (rule E-55; built by AUTH-06).**
> A passkey without PRF output is no longer refused: at
> registration, when added and in a recovery it is kept, the non-blocking notice of §3.7 appears and the user sets a
> passphrase for it; at a later sign-in without PRF the device key unlocks, else the passphrase, else the recovery
> code.
> The "PRF required" message and its clean-up below are the built state until AUTH-06; the `prf_missing`
> guidance keeps the device key ("Remember this browser") and the recovery code and gains the passphrase.

**PRF required (KOR-22, ADR-055).**
A passkey whose sign-in gives no PRF output is not accepted – at registration
(gesture 2 of §3.1), when adding a passkey (§3.6) and for the new passkey of a recovery (§3.5).
One message for all
three: "This passkey cannot open your data.
You need a passkey that can open your data.", one line about what happened
(registration: no account was created, the invitation is still valid; adding: the passkey was not added; recovery:
the passkey was not added, the recovery code still works), what works (the passkeys built into the device: iCloud
Keychain on Apple devices from iOS 18 / macOS 15, Google Password Manager on Android and in Chrome), what does not
(Bitwarden currently does not support PRF for the passkeys it stores), the hint to delete the unusable passkey in the
password manager, and "Try again with another passkey".
The provider list lives in one place, the `passkeys`
catalog (`passkeys.prf-required.*`).
Clean-up before the message: registration – `DELETE /v1/me/registration`
(`03-api.md` §4.1) deletes the unfinished account and frees the invitation at once, then the browser signs out; if the
hub cannot (older hub), the message adds that the invitation is usable again after 24 h at the latest (orphan job);
adding – the previous session removes the new passkey (`DELETE /v1/passkeys/{id}`, which also ends its new session);
recovery – the new passkey removes itself (its session ends), the browser signs out, and "Try again" begins the
recovery again with the same code (nothing was replaced).

**`prf_missing` guidance** – for accounts that exist already (made before KOR-22, or a PRF passkey that signs in from a
browser or password manager that gives no PRF output, e.g. a synced passkey in a browser without PRF support).
Shown
when the login ceremony returns no PRF result (detected **per login**, `04-crypto.md` §5.4):

1. Explain: "This passkey cannot open your data on this device."
2. Options: (a) enter the recovery code (unlock only: bundle from the signed `GET /v1/me/bundles/recovery`, no rotation and
   no new passkey; the §3.5 recovery flow is only for users without any working passkey); (b) "Remember this browser":
   after unlocking, create a non-extractable AES-GCM key in IndexedDB that encrypts the identity bundle locally
   (`persist/device-key`); the browser then stays signed in (rule E-40) and the next login on this browser unlocks
   with it; (c) add a PRF-capable passkey from another signed-in device (§3.6).
   The device key is per browser profile and is also the key of "Stay signed in" (§3.4, rule E-40,
   [ADR-102](../adr/102-stay-signed-in.md)): written after every unlock while that choice is on, deleted when it is off
   and at sign-out.
   `/settings` lists it under "Stay signed in" ("This browser stays signed in and opens your data without
   a passkey (since …)") with "Forget on this browser" (deletes the IndexedDB entry and stops the renewal of §2.6; a reload
   then asks for the passkey), or, without an entry, "Stay signed in on this browser".

### 3.4 Login and unlock (`/login`)

One button "Sign in with passkey" → `POST /v1/passkeys/login/begin` → new session key (P-256, non-extractable) →
statement → `get()` with PRF → `POST /v1/passkeys/login/finish` → decrypt bundle with `KEK_i` (or device key / recovery
code per §3.3) → load `GET /v1/me`, verify logs of all orgs (§11.3), fetch wraps (`GET /v1/wraps`) and open scope keys
→ route.
Unlock failure after a valid login (`decrypt_failed`) shows §3.3 options.

The page shows the heading and the button, nothing else; its header has the brand but no
"Sign in" link (the other signed-out pages keep that link).
Only after a sign-in the user started has failed (the passkey dialog dismissed, or the sign-in refused) does the page
show the link **"Recover your account"** (`/recover`, §3.5; `login.recover`) beside the error; a new attempt, a
success and a freshly loaded page hide it again, and a check of the session in the background never shows it.

**"Stay signed in"** (rule E-40, [ADR-102](../adr/102-stay-signed-in.md)) has no switch on the page: it is on by default.
The choice is kept for this browser
(`localStorage`, `Prefs.staySignedIn`; only a choice "off" kept from before switches it off, and "Stay signed in on
this browser" in `/settings` turns it on again) and applies to every unlock, also the sign-ins of invitations and
recovery: on, the device key of §3.3 keeps the identity and the session renews itself (§2.6), so a reload, a new tab,
a closed and reopened tab and a browser restart open unlocked without the passkey until the user signs out; off, this
browser's entry is deleted and a reload is `locked` as before.

### 3.5 Recovery (`/recover`)

Enter code → `POST /v1/recovery/begin` → decrypt recovery bundle → sign proof → `POST /v1/recovery/finish` → create a
new passkey (gesture 1) → login (gesture 2) → upload passkey slot (a new passkey without PRF is refused, §3.3) → **new
recovery code** (§3.2: stored at once, shown with one "Continue", no re-typing) → home.
Rate-limit responses (`429`) show the retry time.
With ADR-563 (AUTH-04 … AUTH-06) the new method after the code is the user's choice among all three (§3.7), and a new
passkey without PRF is kept with a passphrase instead of refused.

### 3.6 Passkeys in `/settings`

List (`GET /v1/me`: created, last used, `prf_seen`), "Add passkey" (`04-crypto.md` §5.6: first a confirmation with an
existing passkey, `get()` over the challenge of `POST /v1/me/recovery/begin`, then `create()`; option "on another
device" uses the platform's hybrid/QR UI of `create()`; a passkey without PRF output is removed again, §3.3), "Remove" (`DELETE /v1/passkeys/{id}`; disabled for the last one,
`last_passkey`).
The section reads the ten newest passkeys with the hub's total (`GET /v1/me/passkeys?limit=10`); "Show all {n}" leads to the list page `/settings/passkeys` (list `settings.passkeys`, §12.3c C3) with the same cells and the same "Remove".
There the hub also gives the oldest first (`sort`, §12.3c C4).
A passkey is named by the stored time of its creation, to the second and with the UTC offset, in its row, in its menu and in the dialog of its removal, never by a number: the hub names none, and one counted from the rows a page holds would move with every row left out (KONZEPT E-101).
The offset tells the two hours apart when the clock is set back.
Two passkeys of one second share the name and are told apart by their credential ID: the row and the dialog hand it out behind the copy control (`NameWithId`, C9), and the accessible names of that control and of the row's menu name it.
`GET /v1/me` still names every passkey: the browser confirms an addition with any of them.
With ADR-563 this section becomes "Sign-in methods" (§3.7).

### 3.7 Sign-in methods **(new, ADR-563, rule E-55; built by AUTH-04 … AUTH-06)**

One screen model for the invitation (§3.1 `intro`/`create_passkey`), `/login` (§3.4), the recovery (§3.5) and the
settings (§3.6).
Steps and endpoints: `04-crypto.md` §5.14, `03-api.md` §4.1a.

- **Choice.**
  Registration and sign-in always show all three methods, in this order: **Passkey** first, visually
  preferred, with the mark "Recommended – the most secure way" (`methods.passkey`); **Email and password**
  (`methods.password`); **Key file** (`methods.key`).
  The mark is information only: nothing else differs.
  "Stay signed
  in" (§3.4) applies to every method.
- **Passkey.**
  As §3.1 and §3.4.
  Without PRF output (gesture 2, a sign-in, an added passkey, a recovery) the flow
  goes on: one non-blocking text block – "This passkey cannot open your data by itself, so it needs a passphrase.
  A
  passkey that can do this (for example the one built into your device) is more secure." – next to the passphrase
  field (`passkey.no-prf`), the strength check of ADR-563 §8 and, as plain text, "If you lose this passphrase, your
  account cannot be recovered."
  (`passphrase.notice`); no confirmation, no extra screen, no "try again".
  At a later
  sign-in without PRF: the
  device key opens without a question, otherwise "Enter the passphrase of this passkey" (`passphrase.unlock`), with
  the recovery code as a side path.
- **Email and password.**
  Fields email and password; at registration the password field has the strength check of
  ADR-563 §8 (a meter, the reason in words, "Generate a passphrase" filling in five words) and below it, as plain text,
  "If you lose this password, your account cannot be recovered."
  (`password.notice`).
  After "Create account" the
  page asks for the code of the verification mail (also reached through the mail's link
  `/verify-email#<method_id>.<code>`, which carries both values); then it signs in.
  Sign-in is email and password only – never a link or a code.
  A wrong password and an unknown email
  give the same message.
- **Key file.**
  Registration generates the key in the browser and downloads the key file (`agent-access-key-<first
  8 characters of the fingerprint>.json`) with the plain sentence "If you lose this file, your account cannot be
  recovered." and the fingerprint.
  Sign-in: "Choose key file" (a file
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

Home (`/o/:org`, `HomeScreen.tsx`, `home.screen`) is a calm landing page in the form of the DFX Work prototype's Home (rule [E-70](../KONZEPT.md#e-70), [ADR-796](../adr/796-calm-pages.md), §12.3c).
It is an overview only ([ADR-3861](../adr/3861-start-page-overview-only.md)): counts, tiles and charts, and no single task, step or deploy request.
A tile is a count of the hub and as a whole the link to the page that lists what it counts (`SummaryTile.tsx`); a number that is not known is a dash, never 0.
It shows, in this order, and nothing else:

1. the head `home.head`: the heading "Home", "Capture task" (`home.capture`, the capture form of "Tasks", `/o/:org/tasks?capture=1`, while the user may write a workgroup) and "New task with agent" (`home.new.toggle`);
2. the first tile (`home.deploys`, `DeployTile`): how many production deploys wait for the reader's approval, the link to `/o/:org/deploys`;
3. the composer of §4.1 (`home.new`, `home.new.panel`) with its context line, the suggestions and "Optimize processes", open while the organization has no task yet or the address names `?new=1`, closed with `?new=0`;
4. the organization card (`home.org-card`, `OrgCard.tsx`): the name of the organization, the hub's number of its open tasks (`home.org-card.open`), "Members", five task states as tiles (`home.org-card.tiles`): "Waiting for merge", "Waiting", "Running", "No agent" and "Finished today",
   and below them one line of links with the numbers of "Goes on by itself" and "Not known" (`home.org-card.waits`, ADR-4759; the summary keeps its six figures, C14);
5. the reader's own numbers (`home.work`, `HomeCards.tsx`) as three tiles: "Tasks assigned to you" (`home.steps`), "Waiting for you" (`home.card.waiting`) and "My open tasks" (`home.card.mine`);
6. the card "Model availability" (`home.availability`, `ModelAvailability.tsx`): the figure of net free of "DFX Workspace", the usable subscriptions, the next release, and the two charts of "My subscriptions" one below the other in the full width (`home.availability.charts`, ADR-1189 §11): "Net free over time" and "Token use per hour";
7. one quiet line (`home.links`): the link "Situations" (`home.situations`) to the sub-page `/o/:org/situation`, and the line of the milestones (`home.milestones`) while one is open.

The one period of the page (`home.filters`, `PeriodFilter.tsx`) stands in the header directly after the organization switcher ([ADR-4707](../adr/4707-period-of-the-start-page-in-the-header.md), §12.3a), on both forms of the start page and on no other page.
It has the ranges 1 h, 5 h, 24 h, 7 d, 30 d and 90 d, its accessible name is "Time range", and the choice is in the address as `?range=`, 24 hours without it.
Where the header leaves 24rem it is the segmented control (`home.period.<range>`), its ranges in one row with 8 px at their sides and from 27rem with 12 px.
A window of 1280 px has that room beside a short organization name while the bar shows no credit; with the credit it depends on the width of its words, and a large balance in English and already a small one in German leave less (ADR-4707 decision 4).
With less room, also because of a long organization name, it is one button with the chosen range (`home.period.open`) that opens the same ranges one below the other (`home.period.menu`).
That button is visibly 44 px high below `md` and 36 px from there, and its hit area is at least 44 px high and 44 px wide at every width (§12.1, ADR-4707 decision 3).
There the arrow keys choose as in the segmented control; Enter, Space or a click on a range and Escape close the menu with the focus back on the button.
A second click on the button closes it too, and so does a press or a focus outside of it; the menu of the organization switcher closes in the same way, so one of the two is open at a time.
The end of the loading of the page leaves an open menu and the focus in it alone.
A width that changes the form closes the menu and moves a focus in the control to the form then shown: to the chosen range, or to the button.
It holds for every chart and every other figure of the page that depends on a period; none of them has a range switch of its own there.
The page has no filter by workgroup: the workgroup selector of the composer chooses where a new task goes and stays there.
On other pages the charts keep a range switch of their own.
"My subscriptions" holds its choice in the page alone: it is not in the address, and the page starts with 24 hours again when it is opened anew.
The monitoring page keeps the range of each chart in the address (`capacity_range`, `runners_range`, `hours_range`), and so does the platform overview with its own charts (`fleet_range`).

The first tile always stands at its place, also with 0, because the web knows no fact that says whether the reader may approve deploys: the hub decides it per request and workgroup, and somebody who may approve none reads 0.
A failed read says so below the tile with "Reload" (`home.deploys.failed`), beside the last good number or a dash.

"Tasks assigned to you" (`StepTile` in `OpenSteps.tsx`, [ADR-2911](../adr/2911-sessions-ask-nothing-open-steps-for-a-person.md)) counts what people assigned to the reader and older steps of sessions, across every organization: the hub's `total` of `GET /v1/me/open-steps?limit=1`.
It leads to `/o/:org/situation?show=steps` (`home.steps.page`), the full list in the hub's order (the most urgent and within it the longest waiting first), which brings the hub's next page while scrolling (section 12.4).
A row there has the title as the link to its task, the urgency, the organization and since when it waits.
That page has a search over the titles of the loaded steps and the orders "Most urgent first" (the hub's) and "Title".
The number and the list are read again on a new `task.attention` notification, when the hub's number of tasks that wait for a person changes and after a reconnect.
A failed read, also the first one, says so at both places with "Reload" (`home.steps.failed`) and keeps what the last good one said, so a failure never looks like "nothing waits".

"Waiting for you" leads to `/o/:org/tasks?org=<org>&mine=1&overview=waiting`, "My open tasks" to `/o/:org/tasks?org=<org>&mine=1&open=1`.
While work management is off the hub cannot filter the open tasks: the tile is then "My tasks", every own task, and leads to `/o/:org/tasks?org=<org>&mine=1`.
Both count this organization alone; without `org` the Tasks page lists and counts every organization of the user, so the links name it.
A failed read of their counters says so once below the tiles (`home.work.failed`).
When the organization changes, the tiles that count one organization (the deploy requests, the seven task states, "Waiting for you" and "My open tasks" or "My tasks") show a dash until the hub answered for the new one, never the number of the one before.
"Tasks assigned to you" counts every organization and keeps its number then, unless the page first has to load the new organization.

The page's opening summary is the first tile and the five tiles of the organization card, six figures (C14).
A tile of the card leads to the tasks of this organization with the hub's filter of its state: `/o/:org/tasks/all?org=<org>&work_state=<state>`, for "Finished today" `/o/:org/tasks/all?org=<org>&done_today=1`.
The rows of that list are the tasks the tile counts.
The counters of the Tasks page behind "More filters" have a wider scope: for a state the number of tasks is the tile's, but the counters by situation leave the state out (03-api.md section 4.6), and for "Finished today" none of them narrows, so they count every task of the organization.
A failed read of the card's counters says so below its tiles (`home.org-card.failed`), which then show a dash.
"Model availability" is a card of its own, not part of the summary.
The situations of the open tasks (below) are not shown on Home: their one place is the sub-page `/o/:org/situation?show=<tile>`, which Home links once ("Situations"; rule E-61, §12.3b).
An address of the situation view of before leads there: `/o/:org?show=<tile>` to `/o/:org/situation?show=<tile>`, `/o/:org?by=person` to `/o/:org/people` (§4.0a), and `?by=person` wins where an address holds both.
This is the start page while the feature `start_net_free` (`src/agent_hub/features.json`) is off.
While it is on, `/o/:org` shows the start page of net free instead ("Start page of net free" at the end of this section, [ADR-1189](../adr/1189-start-page-net-free.md)); the sub-pages `/o/:org/situation` and `/o/:org/people` stay in both states.

- **The sub-page of the situations** (`/o/:org/situation?show=<tile>`, `HomeSituationScreen`, `home.situation`; work package WP-1 of [calm-pages-work-packages.md](../calm-pages-work-packages.md)) shows ONE overview of all tasks, across every organization of the user and every workgroup they read (2026-12-01: "ich brauche eine grosse übersicht aller tasks, nicht zwei").
  It stands in the sub-page shell (`FullListPage`) with the way back "Home" to `/o/:org`.
  Its introduction holds, in this order, the overview (`overview`) and the numbers of the shown situation (`home.situation.scope`); what that situation means stands behind the i symbol of the heading (`home.situation.info`, C15).
  The overview shows six figures, the situations that need a person (`answer`, `person`, `merge`, `decision`, `stuck`, `result`); the number is the switch of the list below.
  The other situations (`paused`, `pull`, `todo`, `unknown`, `pending`, `working`) and "Finished today" stand in the open below "More situations" (`overview.more`), each a line with its number and name; none is removed, and what each means stands behind the one i symbol beside "More situations" (`overview.more.info`, C15).
  The other organizations with tasks of the shown situation stand behind one link with their number, "In other organizations ({n})" (`overview.elsewhere`), to the sub-page `/o/:org/situation/organizations` of the same situation (list `home.situation.organizations`), whose every row leads to the same sub-page there.
  The number of that link is the hub's own `total` of `GET /v1/me/attention/organizations`, and the sub-page reads the same route in pages of ten while the reader scrolls (LISTS-ELSEWHERE); the client counts nothing.
  Both read again at once when the live frame `attention_orgs` arrives and after a reconnect.
  An organization's name is sealed for the hub, so a search and every order but the hub's read all pages first and say so until the last one is there.
  That page finds an organization by its name and orders by the hub (`newest`), the most tasks first (`?sort=count`) or the name (`?sort=name`); `?show=person` is the situation "With a person", `?by=person` every open task for the view by person.
  The switch "By person" leads to `/o/:org/people` (§4.0a).
  For "Needs a decision" the introduction also holds the link "Show all {n} subscriptions that need you" (`home.situation.subscriptions`) to exactly them on the list of the subscriptions (`/subscriptions/all?waiting=1`) with the hub's number, and for an admin beside it the link to those of the organizations (`/subscriptions/orgs`, `home.situation.subscriptions.orgs`).
  For the same tile it holds the link "Production deploys waiting for your approval ({n})" (`home.situation.deploys`) to `/o/:org/deploys`, with the hub's number, while one waits.
  The page shows one list only, the tasks, which reads on while scrolling (§12.3c C3): everything else that waits is a link to its own page.
  The list is every task of the situation in this organization: a search over the titles of the loaded entries (sealed, so the browser searches them; `#q=`), the order (the hub's or by title, `?sort=title`) and the shared windowed list (`attention.list`, §12.4) that loads the hub's next page while scrolling.
  While the order by title is chosen, the page reads every further page by itself; until the last one is read, also after a failed one, the entries stand in the hub's order and the page says so (`attention.reading`, §12.3c C4).
  Opened again, the page starts over with its first page, also while a further page of the earlier visit still loads, whose answer is dropped; "Try again" repeats the read that failed.
  An entry is one line: the title once, as the link to the task, the card's one state, and since when as a relative time or a duration (never milliseconds, C7).
  Its detail is closed until it is asked for; its control reads "Next step" when the entry has one, else "Details".
  The detail holds the other columns of a task row (the agent's handle – its name only when a person gave it one, the automatic name is the title again –, the working modes, the ticket fields, workgroup, owner, last activity), the exact time, the pull requests with "Fix conflicts", the next step and the agent tree.
  The agent tree is read when it is opened: the ten newest agents of the task (`GET /v1/tasks/{task}/sessions?limit=10`), each below the agent it reports to where that one is among them, else at the top with its own handle; with more agents one link "Show all {n}" (`attention.tree.all.show-all`, the hub's number) leads to the list page of the task's sessions (`/o/:org/t/:task/sessions`, §5.3).
  The hub counts the agents up to 10,000; above that the link says "Show all, more than 10,000".
  The open deploy requests that wait for the reader stand on Home as the first tile with the hub's `total` (`DeployTile`, `GET /v1/orgs/{org}/deploy-attention?limit=1`).
  It leads to `/o/:org/deploys`, which reads 50 a page while scrolling, with search and the order by workgroup (`?sort=workgroup`).
  The hub counts these requests up to 10,000; above that the tile says "more than 10,000".
  Above the lists "Needs a decision" and "Waiting for me" (`tasks.situation.deploys`), which read on while scrolling, only the link with this number stands (`DeployApprovalsLink`, `limit=1`: only the number is read).

- **One overview of all tasks** at the top of the sub-page of the situations (`core/attention/tiles.ts`; the counting of
  contracts/changes/HOME-COUNTS.md): one set of tiles with one way of counting, over every organization of the user
  as the hub sums them (`GET /v1/me/attention/summary`, HOME-TOTALS, rule E-58: the page shows the hub's `total`,
  `open_total` and each org's counters and adds nothing up but the subscriptions of "Needs a decision") – one tile per
  situation instead of the collective tile "No agent"
  (HOT-53, [ADR-387](../adr/387-tasks-the-system-books-as-completed.md) §3; the owner on 2026-12-01: „dann muss es
  auch im system so gebucht und angezeigt werden“):

  - Tile: `answer`
    - English: Waiting for an answer
    - Deutsch: Wartet auf Antwort
    - Counter: records: `open_answer`: `needs_decision/question`, `approval`
  - Tile: `person`
    - English: With a person
    - Deutsch: Bei einer Person
    - Counter: records: `open_person`: `needs_decision/assigned` (the entry names the person: "Waiting for Ada" / "Wartet auf Ada")
  - Tile: `merge`
    - English: Waiting for the merge
    - Deutsch: Wartet auf Merge
    - Counter: records: `open_merge`: `needs_decision/merge`: only a person's merge is missing (the entry names its pull requests, `PullLine`)
  - Tile: `decision`
    - English: Needs a decision
    - Deutsch: Braucht eine Entscheidung
    - Counter: records: `open_decision`: every other `needs_decision` (a connection, credit, a computer, model quota) and the user's subscriptions that need their owner
  - Tile: `stuck`
    - English: Stuck
    - Deutsch: Steckt fest
    - Counter: records: `open_stuck`: `blocked` except the reasons of `paused` (what somebody must push; its restart is HOT-51's); cards "Failed"
  - Tile: `paused`
    - English: Paused
    - Deutsch: Pausiert
    - Counter: records: `open_paused`: `blocked/quota_wait` – waits for model quota and continues by itself; cards "Paused"
    - Counter: `open_paused` also counts `blocked/urgency_hold`, held by the urgency rule, which continues by itself (ADR-1148).
    - Counter: `open_paused` also counts `blocked/wake_pending` and `blocked/wake_unknown`, whose agent the hub is waking for the end of a step (ADR-4685); `open_stuck` does not.
    - Counter: `open_paused` also counts `blocked/model_retry`, a refused turn the platform continues by itself at its time (ADR-4686).
  - Tile: `pull`
    - English: Pull request open
    - Deutsch: Pull Request offen
    - Counter: records: `open_pull`: `done/pull_*` – the agent rests and an open pull request of the task lacks something else than a person's merge; no step of the user is due
  - Tile: `result`
    - English: Result ready
    - Deutsch: Ergebnis liegt vor
    - Counter: records: `open_result`: `done` without `done/closed`, `done/unstarted` and `done/pull_*` – the agent ended its turn and nobody booked the task done
  - Tile: `todo`
    - English: No agent started
    - Deutsch: Kein Agent gestartet
    - Counter: records: `open_todo`: `done/unstarted` – nobody started an agent on the task (a captured task); cards "No agent started"
  - Tile: `working`
    - English: Running
    - Deutsch: Läuft
    - Counter: records: `open_working`: `working`: a session is in a turn or a machine carries out an operation (ADR-4759)
  - Tile: `pending`
    - English: Goes on by itself
    - Deutsch: Läuft von selbst weiter
    - Counter: records: `open_pending`: `pending`: nothing of the task works now, and it waits for something other than a person
  - Tile: `unknown`
    - English: Not known
    - Deutsch: Nicht bekannt
    - Counter: records: `open_unknown`: `unknown`: its computer does not answer, so the hub cannot see whether it works

  Every task that is not closed counts in exactly one of them; their sum, the hub's `open_total`, is shown as "n
  open" (the same numbers as
  the task dashboard, §5.1a, and `task overview`).
  Beside them, apart and not part of the sum, "Finished today"
  (`closed_since`, `since` = local midnight: the tasks closed today, by a person, by the system after their pull
  requests ended, or by their agent).
  There is no second set of counters on the page.
  The head links the task
  dashboard (§5.1a).
- **A tile is a switch**: right below the tiles the list of exactly its tasks of the shown organization
  (`?show=answer|person|merge|decision|stuck|paused|pull|result|todo|unknown|pending|working|done`; "Waiting for an answer" while the address names
  none, the former `no_agent` opens "Stuck" and `waiting` "Waiting for an answer", so what needs a person comes first): the lists `…/attention?situation=<tile>` and, for "Finished today",
  `…/attention?situation=closed` with `since` = local midnight (with the link to the default workgroup's task list).
  Every other organization with tasks in
  the chosen tile is named with its number (the hub's count of that organization) as a link to the same tile there.
  The numbers are loaded again after every batch of the shown organization's live frames (at most once a second),
  after a reconnect and every 30 s for the other organizations.
  The navigation entry Home (sidebar,
  icon rail, phone bottom bar) carries as its red count the hub's number of Home's tile "Waiting for you" (the user's
  tasks in the states "Waiting" and "Waiting for merge", `mine` with the overview `waiting`), so the two never differ.
  Home shows that tile in both states of the feature `start_net_free`, so the badge stays on Home in both; while the feature is on, the navigation entry "Tasks" also carries the count of decisions on the user's own tasks (`needs_decision_mine`, §5.1a, ADR-1189 §6).
- **My subscriptions** (KOR-68, [ADR-091](../adr/091-subscriptions-at-a-glance.md), rule E-30): below the composer the
  link "Go to your AI subscriptions" to the page `/subscriptions`, with the list `/subscriptions/all` the one place of the subscriptions in the app
  ([E-61](../KONZEPT.md#e-61), [ADR-642](../adr/642-every-view-in-one-place.md); until then a card here repeated its
  first two levels).
  While the feature `start_net_free` is on, the start page shows no such link, and the navigation entry "My subscriptions" leads there (ADR-1189 §1).
  By the owner's order of 2026-12-14 its figure "Net free (DFX Workspace)" and its chart "Net free over time" also stand on the start page of net free while the feature `start_net_free` is on, as the same components from the same reads (ADR-1189 §2 and §7).
  Its chart "Token use per hour" stands there too, directly below that chart (ADR-1189 §11).
  **A calm page with its list on a page of its own** ([ADR-796](../adr/796-calm-pages.md), §12.3c).
  The navigation entry and the
  heading have one name, "My subscriptions" ("Meine Abos"; the entry said "Overview" before).
  The overview `/subscriptions` holds no list; every single subscription stands on `/subscriptions/all` (ADR-796 §13).
  The overview is the card "Model availability": the "net free" of "DFX Workspace", how many of its subscriptions are usable now and the next release, then the totals of every category with those of its providers (level 1 below), then one link "Show all {n} subscriptions" (`subscriptions.all.link`) to `/subscriptions/all`, then the charts.
  Its {n} is the hub's `total` of the shown variant (SUB-OVERVIEW-COUNTS).
  A number the page does not know - from an older hub, or while the summary failed - is left out, never counted from rows: the link then reads "Go to the list of subscriptions".
  Beside it an active admin of an organization, while the hub has `org_subscriptions` on, has the plain link "Subscriptions of your organizations" (`subscriptions.orgs.link`) to `/subscriptions/orgs`, also while none of them waits, because the notices of the organizations stand there.
  Without a listed subscription there is no card; such an admin then gets both links as well, the one to the list without a number, "Go to the list of subscriptions".
  While the newest read of the summary failed, the reason and "Reload" stand above, then "Add subscription" (`subscriptions.add`), the link to the list without a number and for such an admin the one to the organizations' subscriptions.
  Figures of an earlier read stay in the card with their time, as on the start page, and the two links stand there; without an earlier read there is no card.
  Nothing of an earlier read asks for an action or counts the list: "Action needed" and the "action needed" of a category are absent, and a reader whose earlier answer held no subscription is not told that there is none.
  This holds until the next good read, also while "Reload" waits for its answer, so no old number comes back in between.
  While subscriptions wait for the user's login or check, "Action needed: {n}" (`subscriptions.waiting.link`) stands right below the heading, outside the card, and leads straight to exactly them (`/subscriptions/all?waiting=1`); none waits, no line.
  Its number is the hub's `count` of `owner_requests` of the page's summary: the own ones, which are the rows of that list.
  While an organization's subscription waits for its admin (ADR-1892), "Subscriptions of your organizations need action" (`subscriptions.waiting.orgs`) stands in the same red and leads to `/subscriptions/orgs`, in place of the plain link, also while the figures load or failed.
  Whether one waits says the hub's `org_subscription_requests` of `GET /v1/me/attention/summary` alone; the page compares no two counters.
  A number that is not known (its newest read failed, an older hub) warns of nothing: that hint is absent, and the plain links stay.
  The number of the organizations counts only for an active admin: once that role ended, the one read before warns of nothing.
  A read that answers after a later one has answered changes nothing, neither with its figures nor with its failure (`useRead`, for the number of the organizations `loadAcross`).
  After a later read that failed, a late answer still brings its figures; the number of the organizations takes none then.
  A first part of new figures that does not replace complete ones shown ends no failure; the figures taken over do.
  The overview reads the hub's summary and no list: neither `GET /v1/me/subscriptions` nor a record.
  It holds for every reader: no row needs a name from a record any more.
  Directly
  below the figures, open without a click or a parameter, the two charts described below with their range switch
  (the visible label "Time range") and the switch "Preview" in one row above both, one below the other in the full
  width and on one time axis (ADR-796 §8 point 6), below 861 px as the drawing of every chart across the content width of its card, with its value and time range and the names and values below it (§12.1, ADR-1189 §11, ADR-3670).
  The owner,
  2026-12-11, on the page as it was (charts closed below the list): „Die Diagramme sind ja das Spannende.
  Die müssen nach oben.
  Die will ich
  sehen.
  Und irgendwelche Listen, die kannst du verstecken."
  While the switch `urgency_quota_pause` is on, one line in the card, below the figures (`SubscriptionsScreen`).
  It names how many tasks the urgency rule holds now in the workgroups the user reads, per organization that holds any there, and the thresholds ([ADR-1148](../adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) §7, `urgency_holds` of the summary; `ui/subscriptions/UrgencyHolds.tsx`).
  The count matches the tile "Paused" it links to: a task of a workgroup the user does not read is in neither.
  For example: "Tasks paused by their urgency now, in the workgroups you read: DFX: 3 · Labs: 1 – A task pauses while its organization's free subscription quota is below 10 % (urgency low), 6 % (normal) or 3 % (high); urgent tasks never pause." /
  "Jetzt wegen ihrer Dringlichkeit pausierte Aufgaben in den Arbeitsgruppen, die du liest: DFX: 3 · Labs: 1 – Eine Aufgabe pausiert, solange das freie Abo-Kontingent ihrer Organisation unter 10 % (Dringlichkeit niedrig), 6 % (normal) oder 3 % (hoch) liegt; dringende Aufgaben pausieren nie."
  Without an organization that holds a task the count reads "none" / "keine".
  The organizations stand in the hub's order, the most held first.
  The line names at most ten organizations (C3 of §12.3c); with more, one link "Show all {n}" / "Alle {n} anzeigen" below it leads to the list page of these organizations, in the same form (`/subscriptions/paused`, list `subscriptions.paused`, `part=urgency_holds` of the summary).
  The page reads no more than these ten: it asks the summary with `holds=10`, and the hub names the number of all in `orgs_total`.
  Each organization stands once on the page (§12.3b).
  Each count is a link to `/o/{org}?show=paused`, which leads to the situation "Paused" on that organization's sub-page of the situations, the one place of that list (E-61, `one-place.test.tsx`); that tile also holds the tasks that wait for model quota.
  The page shows no total over the organizations (the hub names none, and the client adds nothing up) and no figure of an organization; the counts and the thresholds are the hub's, and every number is formatted by locale.
  While the switch is off the line is not shown.
  The page may exceed C2 (ADR-796 §8 point 6); to keep it
  short (ADR-796 §8 point 5) the table "When free again – without further use" below the course is
  folded behind its line, and the switch "Fable" stands in the head of the page, on the row of "Who used how much".
  The list `/subscriptions/all` ("All subscriptions", `SubscriptionsAllScreen`) is the one place of the single subscriptions.
  It stands in the shell of every full list (`FullListPage` with a body of its own, §12.3c): way back, heading, search, filters and "Sort by"; above the rows "Fable only", "Add subscription" and the number of rows (none under a search or a filter, C4 of §12.3c).
  It holds nothing beside its one list: the totals of level 1 stand on the overview alone, and the organizations' waiting subscriptions with their notices on `/subscriptions/orgs`.
  An active admin finds the link to that page beside "Add subscription" (`subscriptions.orgs.link`), because an address from outside such as `/subscriptions?waiting=1` leads to this list also when an organization's subscription waits.
  The rows are ONE windowed list (`subscriptions.all`, §12.4), one row per subscription, own ones and those of other owners alike, that loads while the reader scrolls, without a control "show more" and without numbered pages.
  A row shows the name, "usable" or "not usable" (or "view only", "not verifiable", what it needs, "no data", "measurement failed" with the cause below it) with the time to its reset or until it is usable again, the share left as a bar with "net 23.5% free" and its (i), and its row menu; a click on the name opens its windows and facts (level 3 below).
  Behind the name stands its provider ("· Claude", "· ChatGPT"), the one the hub names for its figures, by which the list filters.
  Its facts are status, note, use, listed and changed.
  The row menu holds the one login or check the subscription asks for ("Log in now", "Check now") and, for one of another owner, "Copy ID" (C9); a row without either has no menu.
  A row of another owner's subscription says through which organization it is usable ("Shared with the organization <name>") or that it is of the operator's pool.
  The search looks through the names and stays in the state of the page, never in the address, because the names are e-mail addresses (`localSearch`, C4).
  "Sort by" (`?sort=`): "alphabetical" (the default, by name), "least free", "usable again" (the two orders of the hub), "most free", "next reset" and "state", and the other way round "alphabetical, Z to A", "latest reset" and "state, Z to A" (`name-desc`, `reset-desc`, `state-desc`).
  In every order the own ones come first, then those of other owners by organization, the operator's pool last, as the agent tool lists them ([ADR-703](../adr/703-subscriptions-my-tasks-may-use.md)).
  The filters: "Action needed" (`?waiting=1`), the category (`?category=`) and the provider (`?provider=`), the last two only while there is more than one to choose from or one is chosen.
  While the page lists nothing (no subscription, a read that runs or failed), the chosen filters alone stand, each with its chip, and "Reset".
  A search, a filter or an order changes no figure and no (i): they stay the hub's.
  The rows that need something are every row that asks its owner for a login or a check, also when it has a figure (one the provider refused, the own subscription only once it has a reading), and a row the platform logs in again by itself while it has no figure.
  A refused subscription has the figure 0 % until a new login or, for a further record whose block is not confirmed, until a reading or an answered request shows its current version works.
  Such a row says so in that word, by its status (the hub's `need`): "Login needed", "Check needed" or "Login being renewed".
  Beside it such a row shows since when, the cause of its need and what stops the platform, for example "the provider refused the subscription".
  A record that asks its owner for a login or a check has that one action in its row and in its row menu ("Log in now", "Check now"), and so has a further record that holds no token ("Log in now"); another owner's subscription, a record that does not verify and the own subscription without a token have none.
  A further record's login or check opens on the page, the own subscription's in its credentials on the page "Model access" (`/subscriptions/access#settings-credentials`).
  `/subscriptions/all?waiting=1` is the same list with exactly the subscriptions that ask for a login or a check, titled "Waiting for your login or check" (a chip "Action needed: Waiting for your login or check" with "Reset", which leads to the whole list): the rows whose key the hub names in `owner_requests` of `GET /v1/me/subscriptions/summary`, so the browser adds none of its own.
  Its number of rows is the hub's stored `owner_requests.count` of the newest answer, never the number of rows the browser holds.
  Without a choice it orders the rows as the hub's order "least free first".
  It says "No subscription is waiting for your login or check." when the hub's newest answer names none, and "No entry matches this selection." when a search or a filter finds none of them.
  While the newest read of the list or of the figures failed, and without a row to show also with an older hub or while the hub names one the list does not hold, it says "It is not known right now whether a subscription is waiting for your login or check." and no number of rows; the rows of an earlier read stay.
  That sentence and the number stand in one status region, so a screen reader hears when the one takes the place of the other.
  A search, a filter and an order are said by the live region of every full list (C4 of §12.3c), without a number.
  A subscription the hub names there that the browser cannot verify stands in that list as "not verifiable", without an action.
  With an older hub, which sends no `owner_requests`, they are the rows whose status asks their owner (`asksOwner`), and the page states no number of them.
  ADR-1892 (switch `org_subscriptions`): the organizations' subscriptions that wait for a login or check are a list of their own for an active admin, `/subscriptions/orgs` ("Organization subscriptions that need action", `OrgSubscriptionsScreen`, a `FullListPage` with the list `subscriptions.org-waiting`).
  It has the way back to the overview, a search over the addresses, the names the admins gave and the organizations (in the state of the page, as above), "Sort by" ("longest waiting", the default, and "alphabetical") and, with more than one organization or a chosen one, the filter of it (`?org=`).
  A chosen organization of which the reader is no admin any more stays chosen as "Not available" / "Nicht verfügbar", never as its ID; no row matches it, and "Reset" leads back to the others.
  Its rows are exactly the subscriptions the hub names in `owner_requests` of `GET /v1/orgs/{org}/subscriptions`, the cases the tile "Needs a decision" adds for the admin.
  A row is titled with the address its record names, else with the one stored for the organization, and shows its own name, its provider, its organization, what it needs, since when and its actions (`OrgEntryRow` of `ui/subscriptions/OrgSubscriptions.tsx`).
  What concerns the records of an organization as a whole stands above the list as a notice per organization that has something to say (`OrgNotices`): a failed read of its subscriptions with its reason, a rotation that is due and open signature checks.
  When a read fails in passing (no answer to trust, a failure of the hub, too many requests), the rows read before stay beside its notice with an open form, what is typed in it and its message, and the notice offers "Read again".
  Nothing stays after any other failure, once the reader is no admin of the organization any more, or once the identity changed.
  The page says that none waits only once every organization is read and none has an open signature check.
  Opening it, like every other page, stores no address: the write that stores a record stores its address ("The address of a subscription", §8.2).
  `/subscriptions/manage/all?org=<id>` stays another list: every subscription of one organization to manage it, without the hub's set of the waiting ones and without these notices.
  While the hub has not checked the signature of some records yet (`unchecked`), the notice says how many checks are open and offers "Read again", because one of them can wait as well (ADR-1882, "Built: a limit per program" point 7).
  Each waiting one has "Log in now" and "Own mailbox", whatever its provider: the login goes to a device the hub names for the organization's key and its verified log confirms (`orgLoginDevices`), names the organization (`owner`, `org_id`), and its check for humans is shown and clicked here with the admin's own identity like an own one.
  The own mailbox is set, removed and checked under the organization's key.
  The login is the one of "Manage subscriptions" for both providers (`SubscriptionLogin`), with the check for a second login of one account.
  A key whose rotation is due says so in words, with the command that rotates it only behind a copy control (C9); the logins go on meanwhile.
  A plain member and another organization show nothing of it, and with the switch off the address is the not-found page.
  The number "action needed: {n}" in the line of every category and provider of the overview is the hub's `asking` of that line (SUB-OVERVIEW-COUNTS): its subscriptions whose key `owner_requests` names; an older hub sends none, so the line then has no such number.
  "Fable" is on both pages and in the address (`?fable=1`); the links between them keep it.
  Both pages read the figures of the variant the switch shows first (`variant`, SUB-VARIANT) and the other variant right after it, with every read, so the switch shows it without waiting; both variants a page holds are of one read, and when the other one of the newest read is not there (on its way or failed) the switch waits for its own read instead of showing an older one.
  A change of the switch reads the variant it shows again, and while that answer is on its way the switch, the search, the order, the range and the preview of the charts and a login running on the page stay; the figures, the charts and the list of the variant show again with its answer, the rows of the list closed and the data tables of the charts hidden.
  A page with a chart asks for the chart's code when it opens on a wide screen, beside its data (section 12.2a); below 861 px the drawing across the card needs no chart library and never asks for it (section 12.1).
  The
  parameter `?charts=1` that opened the charts from 2026-12-08 to 2026-12-11 is no longer read: the charts are always
  open, so an older link with it shows the page as it is.
  An address of `/subscriptions` that named something of the list while it stood there keeps working: `?login=<id>`, `?waiting=1`, `?sort=` and `?list=` lead at once, before anything is read, to `/subscriptions/all` with every parameter that page reads, `?fable=1` included (`movedToList`; `list` and `charts` are dropped).
  `?login=<id>` opens that login on `/subscriptions/all` at once and is then removed from the address; the own subscription's, of either provider, opens on "Model access".
  Every percentage follows the locale
  ("23,5 %" in German).
  The pages show every subscription of the user, measured centrally, showing everywhere what is
  LEFT ("82% free": 100 % less the used share, at least 0 %, a window whose reset has passed free again – the hub's
  figures of `GET /v1/me/subscriptions/summary`, ADR-091 §3e
  – nothing is computed in the browser, owner rule 2026-12-10) – in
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
     the two largest units by locale, "in 3 days", "in 1 Std. 30 Min.", "now" once it is reached).
     A
     subscription only to look at (the hub's category `view`: no own sessions, no pool, no organization) counts in
     none of these: not in the net free, not in X or N, not among the unreadable ones, not in the next release; they
     stand in the category "View only", which shows no "usable now".
     A subscription whose record
     does not verify (`unverifiable`, ADR-082 §9.14) counts in none of these either – it has no hub state and no need
     in the browser – and the line names them apart ("1 not verifiable"); one the browser only cannot load now (the hub
     or the own keys do not answer, or a log is missing) keeps its reading and the hub's need but counts as usable nowhere (ADR-091 §1).
     This line is the ONE count of
     the subscriptions on the platform (ADR-091 §3b): the counter "Subscriptions: n available · m used up" that stood
     right above it counted only the own subscription and the operator's token files (`summary` of `GET /v1/orgs/{org}/quotas`)
     and is gone, with that `summary`;
  2. on `/subscriptions/all`, per subscription ONE row: its name (and address), "usable" or "not
     usable", when it is usable again (not usable: the hub's release) or its tightest counted window resets (usable),
     as time of day and the time to it ("in 1 hr 30 min"), a bar and "net x% free" – the product of the shares left of the counted windows
     (5 hours × week; a week per model does not count, ADR-081 §2; 50 % × 50 % = 25 %), 0 % while it is not usable.
     A
     subscription only to look at shows, in place of "usable" or "not usable", what is left and when it resets ("resets 14:05 (in 1 hr 30 min)"), and is never marked red.
     Each names its provider behind its name and address ("· Claude", "· ChatGPT"), as the hub names it in `provider`.
     One that does not verify is named
     "Subscription (not verifiable)" (never its sealed name), with "not verifiable (code)", that it is never usable and
     offered to no session, and the error catalog's text of the code (§2.5);
  3. a click on a subscription opens its details: the counted windows one by one (5 hours and week),
     each with share left, a thinner bar and its reset as time of day and the time to it, and the source
     and age of its reading.
     The clicks replace the former switch "detailed"; there are no totals per window.
     Whether an account is usable and
     the release of an exhausted one ("usable again 14:05 (in 1 hr 30 min)") are the hub's, by
     the rule of ADR-081 §6 (`state` of `GET /v1/me/subscriptions`); "usable
     now" and the next release count them as that summary does (ADR-091 §3), without the subscriptions only to look at.
     Amber at 30 % left or less, red at 10 % or
     less, a reading older than 60 minutes marked old.
     Data of the list: `GET /v1/me/subscriptions` and every record opened in the
     browser (name, note, address, logged in or not, use; ADR-090), and every figure from the hub's `GET
     /v1/me/subscriptions/summary` (ADR-091 §3e, 2026-12-04: the page computes none, and the query names no record and no key of a name),
     and the subscriptions of other owners the user's sessions may use
     (`shared`, ADR-703: the operator's pool, an organization's share), each titled with its address like every other row ("The
     address of a subscription", §8.2; the (i) texts and the accessible name of its bars name it alike), with its ID
     behind a copy control ("Copy ID" of the row menu, ADR-796 C9), counted once in
     the totals of "DFX Workspace" and listed as a row of the one list, which says through which organization they are
     usable ("Shared with the organization <name>", the first organization their use names, by organization ID) or that
     they are of the operator's pool, without any action that changes them, their details with a link to "Who used how
     much", the one place of the user's own use of them and the user's sessions with their tasks (rule E-61) (every one,
     never cut, ADR-788 §2 l); refreshed every minute.
     The page reads the one list of both providers and the figures with `list=one` (PR-3381, `core/subscriptions/onelist.ts`):
     an own subscription is a row of the source `record` whatever its provider, opened, titled by its address and shown
     with the same components; its login is on "Model access" (`/subscriptions/access`) for the one of the own sessions
     and on "Manage subscriptions" for every further one.
     A hub from before that form refuses the parameter; the page asks once more without it, and the same module maps the
     answer of before, the one place that knows it.
     Every account names the source of its
     reading (the device); a line of a total one of whose counted headline readings is older than 60
     minutes is marked old.
     "Add subscription" leads to the page "Manage subscriptions" (`/subscriptions/manage`), the one
     place of its forms (ADR-642).
     The page has the switch "Fable only (5h, week and week of Fable)" at the top (off by
     default; ADR-091 §3a: off, no Fable information anywhere – the week of Fable is left out – and everything counted on
     5 hours × week; on, every figure on all three levels computed only on what is left for Fable: per subscription
     5 hours × the fuller of the week and the week of Fable (Fable use counts in all three, the week of Fable is a cap
     inside the week; corrected 2026-12-02, so the Fable figure is never freer than the general one), usable or not and
     when by the hub's `fable_state` – a used-up 5 hours, week or week of Fable blocks Fable –, the third level showing the
     5 hours, the week and the week of Fable, the (i) naming which of the two weeks is multiplied) and the control "Sort by" ("Sortieren nach"; 2026-12-04 as "Sorted by", the shared control of a full list since ADR-796; sorting only: "alphabetical" – the default,
     the own subscription first, then by name –, "least free" – by the net free figure, none last – and "usable again" –
     usable now first, then the soonest usable again; the two orders by a figure are the hub's `orders` -; since 2026-12-26 also "most free", "next reset" and "state", and the names, the resets and the states the other way round, which the heads of the former table gave).
     The pages show every subscription once (§12.3b, 2026-12-02), counted in two categories by its use alone – "DFX Workspace"
     (own sessions, the pool or organizations) and "View only" (the hub's category `view`, "Nur Ansicht") –, each with
     its own first level: its count, its "net x% free" (a subscription only to look at never counts in that of DFX Workspace nor in
     "usable now"; that of "View only" is the mean of its own figures, without "usable now"), "action needed", the next
     release and the old mark; a category with one provider names it in its line,
     one with several has a line per provider below.
     The third level of the page adds what the former table showed and the
     levels did not: status (where the line does not say it), note, use, listed and changed
     (time of the record), and the way to the page "Manage subscriptions" where a subscription is renamed, noted, its use
     set, logged out and removed; "Log in now" for a further subscription that is not logged in stands in its line.
     The third level of an own subscription also leads to its page "Refusals and limits" (`/subscriptions/limits/:subscription`, SUB-LIMITS).
     The own login of the second provider of a hub before the one list has no such link, because that hub serves no limits by its ID.
     What that login needs such a hub names in its summary alone: the lists show it at once with its name, its address and its actions, without a verdict until the summary is there or when it fails.
     A list that is read again keeps the verdict it showed for the same version of the record until the new summary is there or fails.
     `/subscriptions/all` waits for no figure of such a hub: until its summary is there, or when it fails, every row stands by name with its provider, what the list says it needs and its actions, without a figure; the search works, the one order is "alphabetical", a chosen category lists nothing yet, and `?waiting=1` says that it is not known how many wait.
     A subscription that such a hub lists and the figures shown do not hold yet stands in the list the same way, in every order as one without a figure, until figures that hold it are there.
     A shared one whose provider such a hub does not name reads "Provider not reported" and passes no provider filter, and a person without any subscription reads "No subscription yet" as soon as the list is there.
     Its place in the order is the time the hub stored it, from `GET /v1/me/credentials`; only when that cannot be read, or for an organization's record listed without a time, the time it was signed.
     The table
     is gone.
     Every "net x% free" and every "x% free" of a window has an (i) (a button named "How … is computed", a
     sheet of §12.1/§12.3): a subscription's figure as the product of its counted windows with the numbers
     (`factors`), the windows that do not count, or the hub's used-up state with its release; a window's share as 100 %
     less the used share (free again after its reset); a total as the mean of the figures it counts, with each figure,
     the sum, the count and the subscriptions left out and why (the hub's `factors` and the `subscriptions` of each
     total, with their parts and why one is left out); on the overview, which names no subscription, without the lines per
     subscription.
     A row opens and closes with a button
     (`aria-expanded`).
     A subscription whose record does not verify (`unverifiable`, ADR-082 §9.14) has no use, so
     it is listed in "DFX Workspace" as "Subscription (not verifiable)" with its code, why and the error catalog's text
     (§2.5), and counts in none of its figures (named apart, "1 not verifiable"; its (i) names it among the ones left
     out).
     The page and its texts load lazily.
     **"Net free" over time** (SUB-HISTORY, SUB-SUMMARY, ADR-091 §3c, 2026-12-02; open at the top of the landing page,
     directly below its figures, since the owner's decision of 2026-12-11 – from ADR-796 until then below the list and
     closed until asked for, at the very top of the page before), a line chart of the course of "net x% free" (`FreeChart`): one line per category and provider – the
     total its line in the category shows ("DFX Workspace · Claude", "View only · Claude") –, y the share left (0–100 %),
     x the time, the range switch (1 h, 5 h, 24 h, 7, 30, 90 days), legend and tooltip (uPlot), a
     drawing across the content width of the card below 861 px with its value and time range (§12.1, ADR-1189 §11, ADR-3670) and the accessible data table (§9.1); it follows "Fable".
     Every point is the hub's
     (`history` of `GET /v1/me/subscriptions/summary` with the range's span, ADR-091 §3e), at the step's end – now for
     the step that holds now, so its point is the total the categories show; a record used up until a release that has
     passed by then is usable again –; a step in which no subscription of a line was measured in the step or at most 30
     minutes before its end (now for the current step) is a gap, and so is a step that starts after the hub's now.
     Read
     when shown, when
     the range changes and every minute; only the user reads it.
     **Token use per hour** (SUB-HOURS, 2026-12-07: "ein Diagramm mit dem Tokenverbrauch pro Stunde als Balken"): directly
     below the course of "net free" at every width of the page, each chart over the full width (ADR-1189 §11), on its time axis – both plots begin and end at the same x – and with its line "now", a bar chart (`HoursChart`): one bar per hour of the range of that chart's switch –
     from the start of the hour that holds now minus the range up to now, so 24 h has 25 bars –, its height the tokens of
     that hour as the hub sums them (`GET /v1/me/subscriptions/usage/hours`; the browser sums nothing), an hour without
     use an empty slot.
     Since 2026-12-10 ([ADR-896](../adr/896-workspace-members-see-the-use-of-the-workspace.md), the
     owner: "alle workspace mitglieder müssen alles aus diesem workspace sehen") the bar counts the total use of the
     subscriptions the page lists – every use of the user's own ones and every use of the workspace's (another owner's
     the user's sessions may use through the user's organizations) by the sessions of those organizations – and is split
     into one stacked part per line of the course (category and provider): "DFX Workspace · Claude", "DFX Workspace · ChatGPT", "View only · Claude", in the course's
     colours and order, named so in the legend, the tooltip and the data table (one column per line); the user's own use
     of subscriptions the page does not list follows as the last parts, one per provider: "Other subscriptions (your use) · Claude".
     Each part is named after the provider the hub sends with it, one the page has no name for by its ID, so a further provider needs no change of the chart (SUB-HOURS-PROVIDER).
     The chart names six series colours, whose first four are those of the course, so with up to six parts no two share one.
     The note behind
     the (i) beside the title (`subscriptions.hours.note`) says so.
     The
     hours are those of the viewer's clock (they begin at the minute of
     the zone's offset, read at now); a day on which the clock is set back has 25 bars, one on which it is set forward 23,
     and the hour of the change and the one after it name the zone's offset in their label.
     The chart of §9.1 in its bar
     form: short numbers on the value axis ("2B"), the tooltip with the hour (its start with the date, and its
     end) and the exact value of each line under the mouse (none beside the bars), and on the keyboard – the chart takes
     the focus, the arrow keys, Page Up and Page Down (a day), Home and End choose a bar on the time axis (a bar cut by an
     end of the shared axis counts, one beside it not), its tooltip shows and is read out (a live region) –, a
     drawing of stacked bars across the content width of the card on a phone and a tablet, with its value and time range (§12.1, ADR-1189 §11, ADR-3670) and the data table with the hours and the exact value of each line, newest
     first (at most 360 rows, §9.1: for 30 and
     90 days it shows the newest 360 hours and says so; the older ones are on the chart under the mouse and the
     keyboard).
     Loading, failure with reload and the empty state ("No data", for a range without any use) as the course
     shows them.
     The hub makes the figures after the request (SUB-HOURS-ORDER, ADR-2880 point 9): the chart shows its loading state until they are there and asks again with the order of the answer before (`web/src/core/subscriptions/orders.ts`, as the figures of the page), for about a minute at most, then the failure with reload.
     The rest of the page does not wait for it.
     When a read is still on its way at the next one, the newer one counts: a result or failure of the older one that comes after it changes nothing (`refreshed`).
     While the hub has still to sum past hours that hold use of the chart (`prepared` false, SUB-HOURS-PREPARED), a line above the bars says that older hours may be missing (`subscriptions.hours.unprepared`), also in the chart of the whole workspace below.
     Nothing else causes it: late use and the hours of a late job are in the figures, however many wait.
     Read when shown, when the range changes and every minute; only the user
     reads it.
     A person whose page lists no subscription (none of their own, none of another owner their sessions may
     use) has no course: the chart is shown alone, with the range switch of its own, and counts that
     person's use of other people's subscriptions (`subscriptions.hours.note.own`).
     **The whole workspace** (WS-HOURS, ADR-896 §8; the owner, 2026-12-12: "Ich will hier beim Tokenverbrauch den
     Gesamtverbrauch sehen, nicht nur meinen."): while the hub has the feature `workspace_usage` on (`GET /v1/config`;
     `TokenUseChart`) and an organization is active, the chart counts every session of that organization on any access –
     the DFX pool, a member's shared or own subscription, a member's API key, the DFX model access – and reads `GET
     /v1/orgs/{org}/usage/hours` instead (`WorkspaceHoursChart`, `data-scope="workspace"`).
     Above the bars the hub's total
     of the range ("Tokens of the workspace in this range") and the first five people of the hub's order with their
     tokens, each named from the organization's member list (oneself "You"), and the link "Who used how much" to its list
     of every person (`/subscriptions/usage/people`; the link names no count: that page counts subscriptions only).
     Below them a
     switch "Split the bars by": "Person" (the default: one stacked part per person, the largest first, named so in the
     legend, the tooltip and the data table) or "Access" (one part per access kind: "DFX pool", "Shared subscription of a
     member", "A member's own subscription", "A member's API key", "DFX model access", "Access not reported").
     A bar has at
     most four parts, one per series colour of the theme: a split with more than four lines shows its first three and the
     hub's sum of the others (`people_rest` / `categories_rest`) as one part, "n further people" / "n further kinds of
     access" (`subscriptions.hours.rest.*`), so no two parts of a bar share a colour; the browser picks, it adds nothing up.
     The tooltip and the data table
     also name the hub's total of the hour ("Total", a column of its own); the browser sums nothing.
     The note behind the
     (i) (`subscriptions.hours.workspace.note`) says that a member's use for tasks of other workspaces is not counted and
     that use without a subscription is counted since the hub records it (hub migration `20261212095519_token_usage`),
     and that "Who used how much" counts subscriptions only, in every workspace: API keys, the DFX model access and token
     files appear only in this chart, and a person active in several workspaces shows more on that page (ADR-896 §8d).
     The bars keep the time axis and the range switch of the chart they replace; the parts are no lines of the course,
     so they take the colours of their positions (at most four, above).
     Off, or without an active organization, the chart is the one above,
     unchanged.
     **Never "not readable"** (SUB-NEED, 2026-12-01: ""nicht lesbar" darf es nicht geben"): a subscription that cannot
     be measured, or soon will not be, shows on the page what is to be done, with its button
     and since when (`NeedLine`) – "Login needed – log in now · for 13 h", "Check needed – pass the check now", or "Login
     being renewed" while the platform logs it in by itself (no button) – and below why (the cause and what stops the
     platform; the hub's `need` of `GET /v1/me/subscriptions`; an unreadable reading without one, from an older hub, asks
     for a login); the provider line names how many of them ask their owner ("action needed: 2", the hub's `asking`
     of that line, by the rule of this section above) instead of "n not readable", and such a line is never marked old.
     The button opens the login on the page of the list (`/subscriptions/all`): automatic for a subscription with an own mailbox that has a password, so the
     provider's check for humans is shown right there (`HumanCheck`), else link and code; both hold for either provider.
     The login of the own sessions' subscription, of either provider, is in its credentials on the page "Model access"
     (§8.2, `/subscriptions/access#settings-credentials`).
     `/subscriptions/all?login=<id>` opens a login at once (one click from "Needs a decision" or from the
     notification `subscription.attention`, §6.2), also of a subscription that no list names ("The address of a
     subscription" below); every login starts a new check when the provider's one ran out.
     The
     subscriptions that ask for a login or a check are counted in the number of the tile "Needs a decision" of the
     sub-page of the situations (§4.0; not in the sum of the open tasks, they are no task), where above the list of tasks
     the link "Show all {n} subscriptions that need you" leads to
     exactly them (`/subscriptions/all?waiting=1`) with the hub's `count` of `owner_requests`, `home.situation.subscriptions`, beside it for an
     admin the link to the organizations' ones, `home.situation.subscriptions.orgs`, as long as the hub names the need; a `subscription.attention`
     notification arriving live (the stream is opened with `account=1`) loads them again at once.
     `/subscriptions/all?waiting=1` holds the rows whose key the hub names in `owner_requests` of its summary (`ownerAsks`); only while the hub names none (an older hub, or its summary not read) the rows whose status asks.
     The tile's number beside it is the hub's `subscription_requests`, counted by the hub's same rule without the names.
     The page is the
     overview of the category "AI subscriptions" ("KI-Abos", ADR-642) with its pages "Who used how much", "Manage
     subscriptions" and "Model access" (`screens/subscriptions/nav.ts`): for every signed-in user one item of the main
     navigation right below Orchestrator, on phones under "More", current on each of its pages, which are its
     sub-navigation (§12.1).
     **Preview** (ADR-091 §3d, 2026-12-02, "now" in the middle since 2026-12-04): the chart "Net free over time" at the
     top of the page (ADR-091 §3c) has beside the range switch, in the one row above both charts, the switch "Preview" ("Vorschau", until 2026-12-07
     "Preview as long as the range"), on by default.
     On, the time axis is exactly `[now − R, now + R]` for the chosen range
     R – the course of the last R left of a line "now" in the middle, reaching the left end (the page reads one step
     more, the one that holds `now − R`), the preview over the next R right of it (also beyond 7 days for 30 and 90
     days), "now" the hub's time of each read and ticks that never overlap –, on a light background with the caption
     "Preview · without further use": each line dashed and as steps (one step at each reset of a counted window and each
     release of an exhausted subscription), a dot where it reaches 100 % – the page's own total at each later
     time if nothing more is used, following "Fable" and the categories as the list does; its value at "now" is the
     figure the list shows.
     After "now" every subscription counts with what it will have then (2026-12-12, owner: "Die
     Berechnung der Vorschau, blaue Linie, ist fehlerhaft." – the line stopped at about 92 %): every window free again at
     its reset (one without a reset at the latest one period after its reading: 5 hours, a week), a used-up one 0 % until
     its release (a release that has passed, a deferral that ends, or – without a known release – the latest reset of its
     used-up windows), so without further use the line reaches 100 % within at most 7 days.
     A subscription that does not
     recover without an action – refused by the provider (a new login), or not usable without any known end – counts at
     "now" as in the list and is left out of the line after it; one sentence below the chart, never folded, names per line
     how many and why ("… – not recovering without an action, so not in the preview after “now”: 3 refused by the
     provider (log in again), 1 not usable without a known end." – German "nicht nutzbar ohne bekanntes Ende", the page's
     word for a state that is not usable), so the line never ends below 100 % unexplained.
     One
     sentence behind the (i) beside its title explains it; below the chart, per line, when it reaches 50 %,
     75 % and 100 % free within the next 7 days, whatever the range ("from 14:05 (in 1 hr 30 min)" as a release is
     written, "already now", "not within 7 days").
     The legend names every line once, without values; the tooltip and the data table mark the foreseen values
     ("· preview", now "· now"); the drawing below 861 px draws the preview the same way, labelled with each line's value at
     "now" (the figure the list shows) and the caption.
     Off, the chart is the course alone, "now" at its right end.
     Computed by the hub (`ahead` – the chart's preview, asked for with `ahead=R` – and `preview` – the milestones' 7 days
     – of `GET /v1/me/subscriptions/summary` with each line's `held`, ADR-091 §3e); the agent tool's `subscriptions
     history --preview` and `subscriptions summary` give the same rule over the 7 days of the milestones, with the
     subscriptions that do not recover.
- **Who used how much** (KOR-75, [ADR-103](../adr/103-subscription-usage-per-person.md); a calm page since
  [ADR-796](../adr/796-calm-pages.md), §12.3c): the page `/subscriptions/usage` of the category "AI subscriptions"
  (2026-12-02: the section below the categories made the page `/subscriptions` too long), one name everywhere – the
  navigation entry, the heading and the links say "Who used how much" ("Wer hat wie viel genutzt") –, linked below
  the heading of "My subscriptions" and from level 3 of each subscription of another owner (ADR-703, rule E-61); a
  link "Back to My subscriptions" leads back.
  The same rule as the page: the unlocked user, the overview once the
  user's subscriptions are read.
  Only these pages read the overview (`GET /v1/me/subscriptions/usage`, refreshed every
  minute), and only while one is open; "My subscriptions" itself reads only the hourly sums of its bar chart
  (SUB-HOURS, `GET /v1/me/subscriptions/usage/hours`).
  They load lazily.
  A chosen span is ordered and its answer fetched (ADR-103 §9, SUB-USAGE-ORDER); the page says "Loading" until the figures are there.
  The period is the running 5-hour window, the
  running week or a span of days the user chooses (at most 92; an invalid span is refused before any request); it
  stands in the address (`?period=week`, a chosen span as `&from=&to=`, nothing for the 5-hour window) and the links
  between the pages keep it.
  - **The landing page: one row per person** (the owner's decision of 2026-12-11, verbatim: "diese darstellung macht
    überhaupt keinen sinn, ich will wissen welcher mitarbeiter wieviel kontigent verbraucht hat, von welchem abo er es
    verbraucht hat ist absolutes detail"; before, it listed one row per subscription).
    It opens with the period switch
    and three figures of the hub's `people_total` and `people` (rule E-58): people with use, consumed in total (in
    percent of one subscription's quota; for a chosen span the tokens in total) and who consumed most (the first
    person of the hub's order).
    The i symbol of the heading (`subusage.figures.info`) says what the page shows and explains the unit (C15): the consumption in **percent of one
    subscription's quota** – 100 % is one subscription's full window –, estimated by the hub as the sum over the
    subscriptions of the person's share of the tokens times the measured use of that subscription's window
    (`quota_percent`, ADR-103 §7); the bar is the person's share of everything consumed (`quota_share`).
    For a chosen
    span the provider measures no quota, which stands visibly below the period (`subusage.range.unmeasured`); the i symbol then says the people are ordered by tokens and the bar is the share of
    all tokens.
    Then the eight people who consumed most, in the hub's order, one row each (`subusage.people.person`;
    `PEOPLE_SHOWN` of `UsageOverview.tsx`: with ten rows of long display names the volume gate measured the page
    1 390 px high on the desktop, over C2 of §12.3c): the
    name (oneself "you", a colleague by the member names of the user's organizations, an agent as its own row "Agent
    of …"), the bar with its value as text (`role="meter"`, its percentage beside it), "≈ 60 % of one subscription"
    (a dash without a measured window), and quieter the tokens and sessions.
    Which subscriptions the person used is
    the detail: closed until asked for (an inline disclosure "Subscriptions n"), then each subscription by its address as
    every page names it (§8.2, "The address of a subscription"; never by its owner – ADR-703 §6, ADR-754 §9) with the person's estimated
    share of its quota and of its tokens, leading to its page.
    "Show all {n}" leads to the full list of the people; the
    view per subscription is one secondary link ("Show by subscription", `/subscriptions/usage/all`), and so are the
    unused subscriptions (that list filtered by them).
    Every figure is the hub's; the page computes none (owner rule of
    2026-12-10).
  - **The full list of the people** `/subscriptions/usage/people` (`FullListPage`, list `subscriptions.usage.persons`):
    every person as the same row, the hub's order (most consumed) first, with a search by name and the orders most
    consumed, most tokens and name.
  - **The view per subscription** `/subscriptions/usage/all` (`FullListPage`, list `subscriptions.usage`), reached only
    through the secondary link: every subscription of the answer, one row each – the name with the provider beside it (one of another owner
    outside the user's workspace marked "your use only"; one of the workspace, `workspace` of the hub, shows everybody
    of its organizations, ADR-896), the used share of the measured window as a bar ("no measurement of this window"
    without a reading; coloured as the share left is on "My subscriptions", no level of its own, rule E-58), the time
    to its reset and the three people who used most of it with their share of the tokens, the others as "+n" –, the
    fullest first, with a search (names of subscriptions, providers and people), the orders fullest, most tokens and name, and
    the filters use (in use, unused) and owner (my subscriptions, other people's: the hub's `own`); a row leads to the
    page of its subscription.
  - **One subscription** `/subscriptions/usage/:subscription` (list `subscriptions.usage.people`): the span, the
    measured use as a bar with the time of the reading and of the reset, that another person's subscription outside
    the workspace shows the user's own use only and that one of the workspace shows the use of every member of the
    user's organizations (`subusage.workspace`, ADR-896), the total of an own or a workspace subscription used by
    several people (tokens, the measured use as its
    share of the quota), and the people who used it, the largest share of the tokens first (search by name, order by
    share or name): person, tokens in total, the share of the tokens as a bar and "share of the quota (estimated)"
    (`≈ 30 %`, a dash without a measurement).
    Only on request, each behind its disclosure: the tokens by kind (input,
    output, cache read, cache write, total) with the number of sessions, of a person and of the total; and the
    person's sessions on the subscription (`subusage.session`, ADR-103 §5; list `subscriptions.usage.sessions`, the first
    ten with "Show all {n}" to their list page `/subscriptions/usage/:subscription/people/:person`, §12.3c C3, where a line says when the hub listed only the latest 500): the task's title
    where the user reads its workgroup (the titles selected and loaded once for the opened list; "a task you do not
    read", "task no longer known" otherwise) with the session's ID behind the copy control, the last use (relative,
    the exact time on demand) and the first, the four token counts, the total and the requests.
  - On all four, behind the i symbol of the heading (`subusage.figures.info`, C15), which the address `?explain=1` opens, also while the page loads, after a failed read and while nobody used anything: that the share is an estimate (the provider measures per
    subscription only), not for a chosen span; that "tokens in total" is
    the sum of the four kinds and mostly "cache read"; why a subscription has no measurement; and the command of the
    agent tool that lists the same figures.
    No ID is visible anywhere, nothing scrolls sideways, percentages follow
    the locale.
  - Below the landing page's list, the usage through DFX access as the link to the page "Credit and usage"
    of the active organization (`/o/:org/billing`), its one place, where it is shown per person (ADR-083 §2, ADR-642).
    What the usage through DFX access is stands behind the i symbol of its heading (`subusage.dfx.info`, C15).
- **The list of a tile**: "Needs a decision" longest waiting first, the others newest first.
  The sub-page of the situations shows every entry of it (the subscriptions counted in "Needs a
  decision" are no entries of the list; the link above it leads to them on `/subscriptions/all`) in the shared windowed list of §12.4 (`attention.list`), paged by
  the hub (50 per page, the next one while scrolling; at most 50 entries in the DOM, moved by 25);
  an empty list shows one short line.
  It carries no number of its own: the tile does.
  The tile counts every
  organization, the list only the shown one; where the two differ, the line right below the list's heading names the
  split (`tileSplit`, the shown organization's count and the hub's `total` of `GET /v1/me/attention/summary`: "55
  here, 2 in other organizations – 57 together" / "55 hier, 2 in anderen
  Organizations – zusammen 57"); where they are equal there is no such line (2026-12-01: tile 57,
  list 55, two tasks in the private organization).
- **Entry** (the row building block `TaskItem` of the task lists, §5.1/§5.1a, extended by an attention line):
  title (opened in the browser), workgroup, responsible person (the signed owner), the card's one state (below), last
  activity and running time; "Running" also shows the number of active subagents.
  Expanding an entry loads its session
  tree (`GET /v1/tasks/{task}`): main agent, subagents indented below the agent they report to, each with its state (at
  most 100 shown, the rest counted).
- **One state per card** (2026-12-01: „es steht "niemand arbeitet daran" und gleichzeitig "in Arbeit" ???“): an
  entry, and a main agent of "By person" (§4.0a), shows exactly one state of its agent, in one vocabulary.
  The hub
  derives the word from the task's attention record (`agent_state` of the `attention_row`,
  `agent_hub.attention.derive.AGENT_STATES`; 03-api.md §4.6.0, contracts/changes/ATTENTION-STATE.md) – never from the
  ticket status of ADR-107 – and the client shows it in its words (`core/attention/agent-state.ts`) and derives none.
  The entry shows neither the ticket status, nor the task's state badge, nor "Main agent: …".

  - State: `working`
    - English: Agent is working
    - Deutsch: Agent arbeitet
    - When (the hub's record): `working/working`, `working/operation`, `working/subagents`
  - State: `waits`
    - English: Waits and goes on by itself
    - Deutsch: Wartet und läuft von selbst weiter
    - When (the hub's record): every `pending` record except those of `starting` and `paused` below (ADR-4759); the reason beside the word names the cause
    - When (the hub's record): so also `pending/device` of a resting task whose prompt its computer has not handed to the agent yet (ADR-4783 section 2)
    - When (the hub's record): and `pending/repair_place` of a task that repairs an ignored row and gets its agent once one of the few places for such repairs is free (ADR-5456)
  - State: `unknown`
    - English: Unknown
    - Deutsch: Unbekannt
    - When (the hub's record): `unknown/device_silent`, `unknown/test_unreported`, and `blocked/pulls_unheard`: the computer of the agent takes no notice of the hub, so nobody knows whether the agent still works (ADR-1517 section 10)
    - When (the hub's record): also `blocked/end_unchecked`, `blocked/result_unread`, `blocked/pull_missing`, `blocked/terminal_open`, `blocked/files_unsaved` and `blocked/files_unknown`: the hub cannot prove that the work is finished or that closing the task loses nothing; the reason beside the word names the cause (ADR-4681 section 8)
  - State: `result`
    - English: Result ready – waiting for you
    - Deutsch: Ergebnis liegt vor – wartet auf dich
    - When (the hub's record): `done/idle`, never while a prompt of the task waits for its computer
  - State: `question`
    - English: Question for you
    - Deutsch: Frage an dich
    - When (the hub's record): every `needs_decision` record except `assigned` and `merge`
  - State: `merge`
    - English: Waiting for the merge
    - Deutsch: Wartet auf Merge
    - When (the hub's record): `needs_decision/merge`: every open pull request of the task is finished and lacks only a person's merge (ADR-076 section 2, rule 6a)
  - State: `pull`
    - English: Pull request open
    - Deutsch: Pull Request offen
    - When (the hub's record): `done/pull_*`: an open pull request of the resting task lacks something else; the reason beside the word names it, for example "Review missing" / "Review fehlt" or "Pull request is a draft" / "Pull Request ist ein Entwurf"
  - State: `assigned`
    - English: Waiting for the assigned person
    - Deutsch: Wartet auf die zugewiesene Person
    - When (the hub's record): `needs_decision/assigned`; with the person's name where the directory knows it: "Waiting for Ada" / "Wartet auf Ada" (HOT-53)
  - State: `starting`
    - English: Starting
    - Deutsch: Startet
    - When (the hub's record): `pending/queued`, `pending/starting`
  - State: `failed`
    - English: Failed
    - Deutsch: Fehlgeschlagen
    - When (the hub's record): every `blocked` record except `quota_wait`, `urgency_hold`, `model_retry`, `wake_pending`, `wake_unknown` and those of `unknown`
  - State: `paused`
    - English: Paused
    - Deutsch: Pausiert
    - When (the hub's record): `blocked/quota_wait` (waiting for model quota, continues by itself; a stored `working/quota_wait` of before 2026-12-01 as well)
    - When (the hub's record): also `blocked/urgency_hold`, held by the urgency rule, which continues by itself (ADR-1148).
    - When (the hub's record): also `blocked/wake_pending` and `blocked/wake_unknown`, whose agent the hub is waking for the end of a step (ADR-4685).
    - When (the hub's record): also `pending/quota_wait` and `pending/urgency_hold`, the same waits of a part of the task other than its main session (ADR-4759).
    - When (the hub's record): also `blocked/model_retry`, a turn a model refusal ended that the platform continues by itself at its time; nothing runs until then (P1 of 2026-12-22, ADR-4686).
  - State: `closed`
    - English: Closed
    - Deutsch: Abgeschlossen
    - When (the hub's record): `done/closed`
  - State: `none`
    - English: No agent started
    - Deutsch: Kein Agent gestartet
    - When (the hub's record): `done/unstarted`: a task without a main session (E-41, HOT-53)

  Without a record (the hub derives one for every task; until its backfill reached a task) no state word is shown.
  Beside the word, after " · ", the reason in plain words (ADR-076 §1 table, `quota_wait` / `quota_choice` with
  their time; the words of the states themselves are this table's) only where it says more than the word ("Failed ·
  The computer is not reachable", "Question for you · The agent asks for your approval"); `question`, `assigned`,
  `idle`, `closed`, `working`, `starting` and an unknown reason add nothing.
  The line after it follows the state word
  (the hub's `since_kind`), never the tile the card stands in: "Running for 5 min" (`working`), "Starting for …", "Waiting for …" (`question`,
  `assigned`), "Failed for …" (`failed`), "Unknown for …" (`unknown`), "Paused for …", "Waiting for …" (`pull`), "Finished 14:05" (`result`, `closed`), "Captured 14:05"
  (`none`); the subagents only while the agent works.
  Each tile of the sub-page of the situations holds the tasks of one situation
  (HOT-53, the table above), and its words are those of its cards: "Stuck" holds the cards "Failed" and the "Unknown" ones of `blocked` (`pulls_unheard` and an end the hub cannot prove), "Paused" the cards
  "Paused", "No agent started" the cards "No agent started", "Waiting for the merge" the cards "Waiting for the merge",
  "Result ready" the cards "Result ready – waiting for you"; "Running" holds "Agent is working", "Goes on by itself" the cards "Waits and goes on by itself", "Starting" and
  the "Paused" ones of `pending`, "Not known" the cards "Unknown" of the category `unknown`,
  "Waiting for an answer" and "Needs a decision" the cards "Question for you" (with the reason beside it), "With a
  person" the cards "Waiting for …".
  A card belongs to a tile's list by the `situation` the hub names on its record, to
  "No agent" by its `overview`, and to "Waiting for me" by the person it `waits_for`; the client derives none of them.
- **The same word everywhere**: the head of a task and its tab "Details" (§5.2b) show the same line as the card
  ("Result ready – waiting for you", never "Ready").
  The rows of the task lists (§5.1, §5.1a) show the hub's situation
  word with its status mark instead (§5.1a "Status mark"): every row of `GET /v1/workgroups/{wg}/tasks` carries its
  record (`attention`), which live `attention` frames keep current.
  The ticket status of ADR-107 is a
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
  ausgefallen", `blocked`, ADR-087) offers nothing: the task moves by itself, also one pinned to the failed computer (rule E-78
  point 6); only a failed computer interrupts a task - a device whose runner is below the minimum version (KONZEPT E-89)
  interrupts nothing, it ends resting sessions with the same code `device_failed`, whose session and operation texts name both triggers; `quota_choice` ("Your subscription is used up until 14:05 – continue with DFX access?") offers
  "Continue with DFX access" (`POST /v1/tasks/{task}/model-consent`) and, to the task's owner only, "Always" (the
  setting `fallback.own_to_dfx` of §8.2), with the note that DFX access is charged and that the task otherwise
  continues by itself; `quota_wait` (category `blocked`: counted under "No agent", never "Running") names the time ("Waiting for model
  quota – continues at 14:05") and needs nobody (ADR-081 §5); `github_wait` (category `pending`, HOT-52: an operation
  waits for the GitHub account's quota) names the time of its next check ("Waiting for GitHub quota – checks again at
  00:34"; ADR-1051 addendum of 2026-12-21: the operation may be held again then) and needs nobody; `model_retry` (category `blocked` since ADR-4686, FIX-02 amendment 2026-12-11: the platform continues by itself
  a turn a model rate limit, an overload or a server error ended) names its time the same way ("Model provider busy –
  continues by itself at 00:34") and needs nobody; the title of every entry is the link to its task (`attention.open`; there is no control "Open task").
  `model_refused` (category `needs_decision` since ADR-4686, ADR-4581) says that the model provider refused the request that ended the agent's last turn and that no continuation is known; its "since" is the time of the stop, and it offers nothing but the link to its task.
  `confirmation` (category `needs_decision`, ADR-4759) says that a mail or a Telegram message of the task waits until the person whose account sends it confirms it; its "since" is the beginning of that wait, and it offers nothing but the link to its task.
  `ended_early` (category `blocked`, ADR-4681 section 7) says that the agent's last turn or an earlier one ended with a question in plain text, an announced step or open work, that nothing settled it since and that the task rested for 15 minutes; its "since" is the end of the last turn, and it offers nothing but the link to its task.
  `end_unchecked` (category `blocked`, the same section) says that nobody knows whether the work is finished, because the end of the agent's last turn was not checked.
  `result_unread`, `pull_missing`, `terminal_open`, `files_unsaved` and `files_unknown` (category `blocked`, sections 2 and 8) say why the hub leaves a task open whose close may lose something, and what ends that.
  `pulls_unheard` (category `blocked`, ADR-1517 section 10) says that the computer of the agent takes no notice of the hub, so nobody knows whether the agent still works; the page shows it as "Unknown" with the beginning of the silence, never as failed, and it offers nothing but the link to its task.
  A failed task whose record carries `pulls_unfinished` (ADR-1517 section 10) shows after its reason, as a second one, that the platform's reminders for its open pull request are used up.
  `wake_undelivered` (category `blocked`, ADR-4685) says that a step the task waited for ended and that the platform could not wake its agent for it; it too offers nothing but the link to its task.
  `wake_pending` and `wake_unknown` (category `blocked`, ADR-4685) say that such a step ended and the platform is still waking the agent; `wake_unknown` that the agent's computer is not reachable, so whether the agent works is unknown.
  Both have the state word "Paused", count as `open_paused`, continue by themselves and send no notification.
  `urgency_hold` (category `blocked`, ADR-1148; only while the switch `urgency_quota_pause` of `src/agent_hub/features.json` is on) names no time, because the task continues when its organization's free subscription quota is back at the threshold of its urgency and the pause has lasted at least 15 minutes.
  Its reason in plain words: "Paused by its urgency – the organization's free subscription quota is low" / "Pausiert wegen ihrer Dringlichkeit – das freie Abo-Kontingent der Organisation ist knapp" (`attention.reason.urgency_hold`).
  Its next step (the hub's `next_action` `urgency`) is no control but one sentence (`attention.urgency.hint`, `ui/screens/home/Actions.tsx`): "Continues by itself once the free subscription quota is enough for its urgency, after a pause of at least 15 minutes." /
  "Geht von selbst weiter, sobald das freie Abo-Kontingent für die Dringlichkeit reicht, frühestens nach 15 Minuten Pause."
  Its second sentence, as conditional as the task's line (§5.1c): "A higher urgency on the task lifts the pause at once if the quota is enough for it, and “Urgent” always does." / "Eine höhere Dringlichkeit in der Aufgabe hebt die Pause sofort auf, wenn das Kontingent für sie reicht, „Dringend“ immer."
  The urgency is raised in the task's fields (§5.2b), which the entry's title opens; a raise whose new threshold the figure reaches at that moment, and always a raise to `urgent`, releases the task at once; a figure that reaches the threshold only later releases it after the minimum hold (ADR-1148 §3).
  Users without write access see the entry without controls.
- **New task**: "New task with agent" in the head of Home (`home.new.toggle`) is the one control of the composer
  of §4.1 (`home.new`, `?new=1`), right below the head (context line with the workgroup selector and the prompt field); it stands open
  while the organization has no task yet, so a new task is always one step away.
  Its suggestion chips are shown while the
  organization's counters count no open task and none finished today, otherwise behind "Suggestions".
  Users without
  write access see a short note instead.
- Live: stream frames `attention` update the entry and the tiles (batched, counters refetched at most once per
  second); works fully on a phone (single column, controls
  ≥ 44 px).
- **Start page of net free** ([ADR-1189](../adr/1189-start-page-net-free.md); the owner, 2026-12-14: „Netto frei (DFX Workspace) 8,1 % diese zahl gehört auf die startseite.“).
  While the feature `start_net_free` is on, `/o/:org` shows the page `home.netfree` (`NetFreeScreen.tsx`) instead of Home above: the same Home in the form of the DFX Work prototype, without the composer.
  The page shows, in this order, and nothing else:
  1. the head `home.head`: the heading "Home", "Capture task" (`home.capture`) and "New task with agent" (`home.new.toggle`), a link to `/o/:org?new=1`, both while the user may write a workgroup;
  2. the first tile, the deploys that wait for the reader's approval (`home.deploys`), as on Home;
  3. the organization card (`home.org-card`) with the task states, as on Home;
  4. the reader's own numbers (`home.work`): "Tasks assigned to you", "Waiting for you" and "My open tasks", as on Home;
  5. the card "Model availability" (`home.availability`), as on Home:
     - the figure of net free of "DFX Workspace" in the percentage of the locale, the usable subscriptions and the next release;
     - the two charts of "My subscriptions" one below the other in the full width (`home.availability.charts`, ADR-1189 §11): "Net free over time" and "Token use per hour";
     - the link "AI subscriptions" to "My subscriptions" (`home.availability.subscriptions`);
  6. one quiet line (`home.links`) with the link "Situations" (`home.situations`) to the sub-page `/o/:org/situation`;
  7. the part `home.devices`, while the feature `start_device_capacity` is on as well (below).

  The one period of the page (`home.filters`, `?range=`) stands in the header after the organization switcher, as on Home.
  The page opens with six figures (C14): the first tile and the five tiles of the organization card; "Model availability" is a card of its own, not part of the summary.
  The situations of the open tasks stand only on their sub-page, which "Situations" opens.

  While the feature `start_device_capacity` is on as well (and `device_capacity_charts`, [ADR-1291](../adr/1291-device-capacity-on-the-start-page.md); the owner, 2026-12-15: „das sind die 2 wichtigsten Kernmarken“), the part `home.devices` stands last.
  It holds the heading "Devices: net free" (`home.devices.heading`, level 2) with the link "Open monitoring" to `/o/:org/monitoring` (`home.devices.link`), the chart "Net free over time" of the devices and below it the two hourly charts of the used device capacity.
  Each is the component of the monitoring page (§9.1) with its read, open, in the one period of the page: here it has no range switch, and the parameters `capacity_range` and `hours_range` of the monitoring page have no effect.
  The part belongs to the lazily loaded chunk of the screens like the start page (§12.2), and its chart code loads on first use; it reads `GET /v1/monitoring/capacity` and `GET /v1/monitoring/runner-hours` with the rights of the monitoring page, and shows nothing while the organization's log is not verified for the user.

  "Model availability" reads what the list of the subscriptions (`/subscriptions/all`) reads, with the same rights (`GET /v1/me/subscriptions`, `GET /v1/me/subscriptions/summary` with the course of the page's period, `useSubscriptionsRead`; the token use per hour, `useTokenUse`), and nothing is computed in the browser.
  Below its two charts a platform admin also sees the section "GitHub quota" (`GitHubQuotaChart.tsx`, the owner's orders of 2026-12-27 and 2026-12-28), from `GET /v1/platform/github-quota`; every figure in it is a free share, never a used one.
  At its top left stands the large figure of "Model availability" (`FreeShare`): "36.4% free", the product of the free shares of all identities with a live window (`free.percent`, ADR-1914 section 2), with its bar.
  So one identity that is used up makes it 0 %, and the figure follows from the rows below it.
  Beside it stand how many of the identities with a live window are usable, when the scarcest one is full again and how many requests were held back in the period; the (i) of the heading says what counts.
  While no identity has a live window (`kept.state` `none`) the sentence `subscriptions.github.none` stands in place of the figure, never 0 %.
  Where the kept figure is not the current one, a sentence of its own says so in that place: `subscriptions.github.renewing` while the hub works it out again (`renewing`; the section then reads again after ten seconds) and `subscriptions.github.behind` with the time of the last pass when its job stands still (`behind`).
  At the moment the hub names as the end of its figures (`kept.valid_until`, counted from its clock `kept.read_at`) the figure gives way at once to the sentence of the state the hub names as the next one (`kept.then`) and the section reads again; five seconds before it, it reads ahead, so a figure the hub renewed in time stays in its place.
  These reads and the one of every minute may overlap: an answer or a failure of a read that began before the one shown is left out, so an older one takes no newer figure away.
  The full list says the same above its rows.
  Below it stands one row per identity with its name, its free share as a bar and a number and the time until its reset (the exact time on demand, C7), the scarcest first; an identity without a live window says so in words and stands last.
  Ten rows stand here; while there are more, "Show all" leads to `/o/:org/github-quota` with the chosen period (C3), without a number, because the hub names none.
  Below the rows stands the chart "Free GitHub quota over time": the free share over the chosen period, one line per App installation and account with its name.
  It follows the period of the page and its time axis and writes 0 % as a line on the ground of the axis, never as a gap.
  More than four lines take the eight colours of `QUOTA_PALETTE`; from the ninth on they are dashed, dotted, then in dashes and dots, with the same look beside the name, with one dot more for each further round of the colours, so no two lines look alike.
  The hub answers in pages (`next_after`), all of one window (`to`) and one kept order, and the section shows the lines of all of them; the full list is read the same way.
  A read begins once more when the hub no longer keeps that order (`conflict`), never for a mere new pass of its job.
  The free share, the usable identities, the scarcest one and the held requests are the hub's figures of all identities; the rows come in the hub's order (`overview`), the lines in the order of its pages, and the browser adds, sorts and compares nothing (E-101).
  A failed read takes the figures away and shows its reason with "Reload", so no old figure stands as the current one.
  Nobody else sees it or asks for it, because the route's right is `platform:admin`; it has no feature switch.
  The one period of the page and one switch "Preview" hold for both charts; the milestones "When free again" stay on "My subscriptions", and the controls "Data table" are out of sight until they have the keyboard focus.
  The hours are asked for beside the figures, the code of the charts beside both: no part of the page waits for them, and a failed read of the hours is one line with "Reload" in place of that chart.
  Until its figures are there the card says "Loading the subscriptions…"; a failed read shows its reason and "Reload"; a user without a subscription sees the empty text of "My subscriptions" (`home.availability.empty`) and the token use per hour alone, in the period of the page as well; a locked session signs in again.
  The tiles of the organization card, "Waiting for you" and "My open tasks" read only the counters of the task list (`GET /v1/orgs/{org}/tasks/counts`, with the hub's filters `mine`, `open` and `overview`); the page reads no task.
  An address of the situation view leads to the sub-page of its list: `/o/:org?show=<tile>` to `/o/:org/situation?show=<tile>`, `/o/:org?by=person` to `/o/:org/people`.
  An address with both, `/o/:org?show=<tile>&by=person`, leads to `/o/:org/people`, as "By person" won on the situation view.
  `/o/:org?new=1` leads to "New task" of the workgroup the composer of Home preselects, `/o/:org/w/<wg>?new=1` (§5.1): the default workgroup, else the first one the user may write; a user who may write none stays on the page.
  What the situation view offered stays reachable (ADR-1189 §5):
  - the situations with their numbers on their sub-page `/o/:org/situation?show=<tile>`, their one place, linked by "Situations", whose way back "Home" leads to `/o/:org`;
  - "By person" on "Tasks" (§5.1a), its sub-page with the way back "All tasks" to `/o/:org/tasks`;
  - the link to "My subscriptions": its navigation entry;
  - what each situation means (`attention.overview.hint.<tile>`), behind the i symbol beside "More situations" of the sub-page (`overview.more.info`, one paragraph per situation) and behind the one of the heading of the sub-page `/o/:org/situation?show=<tile>` (`home.situation.info`), both through `tileHint`;
  - the link to the task dashboard (`home.dashboard`): the navigation entry "Tasks" (`shell.nav.work`, `shell.bottom.tasks`), which opens the same page `/o/:org/tasks`;
  - the link to the open tasks by responsible person (`home.dashboard.people`, `/o/:org/tasks/all?group=person`): the full list `/o/:org/tasks/all` from the figure of all tasks on "Tasks" (`tasks.summary.link.total`), with the grouping by responsible person of its control "Group by" (`tasks.group.by`) while work management is on;
  - the name of the organization of the composer's context line (`home.org`): the organization switcher of the header (`org-switcher.current`);
  - "In other organizations" above the list of the sub-page `/o/:org/situation?show=<tile>`: the link with the number of the other organizations with tasks of that situation to their page, where each stands with the hub's number of it, as a link to the same sub-page there;
  - "New task" with the suggestions on each workgroup page (§5.1), and "Optimize processes" of the organization on "Tasks" (§4.0b);
  - the subscriptions that wait for a login: "Action needed: {n}" on "My subscriptions", and the milestones on their navigation entry "Milestones".
    The badge of `needs_decision_mine` stands on the navigation entry "Tasks" (§12.1).

### 4.0a Main agents, their people and their names (KOR-52, [ADR-095](../adr/095-main-agents-with-names.md))

- **Name and handle.**
  A main agent is shown as `<name> #<number>` (`task_row.number`); the name is the newest
  verified `task.agent_name` of the task, else the automatic name derived from the title
  (`contracts/tasks/agent-name.json`, `web/src/core/agents/name.ts`); an unverifiable newest name is shown as such.
  A subagent is `Subagent #<number>.<agent_path>` "of `<name> #<number>`" with its purpose where the browser can
  open the sealed `operation.params` of its `subagent.request`.
- **Where.**
  Every situation-view entry and task-list row shows the name and handle next to the title; the task page
  header shows them with "Rename" for writers of the workgroup (a field with the current name, "Save", "Automatic
  name"; sends a sealed `task.agent_name`, `{name: null}` for the automatic name); the agent tree (§4.0, task tab
  "Sessions" §5.3) shows handles, purposes, states, the GitHub identity of a child that acts with another one and
  "triggered by".
- **By person.**
  The one overview of §4.0, on the sub-page of the situations, has the switch "By situation | By person" (one control, no
  new navigation entry); "By person" leads to the sub-page `/o/:org/people`.
  The start page shows no person's row (ADR-3861).
  The sub-page shows one row per person (`GET /v1/orgs/{org}/people/agents`,
  paged by 50): the person's name (the signed directory; unknown → "Unknown person"), main agents, waiting
  for a decision, stuck, running, active subagents – the user's own row first ("You"), the others sorted by name.
  It lists every person in the
  sub-page shell (`FullListPage`, C4): the way back "Situations" to `/o/:org/situation`, a search over the names (sealed, so
  the browser searches the loaded rows; `#q=`), the order (the user first and the others by name, or the people with
  the most open main agents first, `?sort=agents`) and the shared windowed list (`home.people`, §12.4).
  Both orders are the browser's and hold for every person, so the page reads the hub's pages one after the other by itself; until the last one is read, also after a failed one, the rows stand in the hub's order and the page says so (`home.people.reading`, §12.3c C4).
  Opened again, the page reads every page it holds again and replaces them at once, so a whole list keeps its order meanwhile.
  Opening a row lists the person's first ten open main agents (`GET /v1/orgs/{org}/main-agents?owner=&limit=10`), and
  with more "Show all {n}" (`agents.overview.show-all`, the hub's number of the row) leads to their list page
  `/o/:org/people/:person` (§12.3c C3; list `home.people.agents`, paged by 50 while scrolling, with a search over the titles and the order by title, `?sort=title`, which reads the whole list); each agent shows: name and handle, title, workgroup, the card's one state (§4.0), the GitHub identity
  (`IdentityName`: the account, a company account, "another person's account" or "Automatic"), the role (the task's
  rights profile, KOR-51), active/total subagents, "Rename" for writers and the agent tree on demand; the title is the link to the task (`agents.item.open`).
  After a reconnect the opened row reads its ten agents again and no more; the list page reads every page it holds again.
  Works on a phone (single column,
  controls ≥ 44 px).
  While the feature `start_net_free` is on, the link "By person" (`tasks.people`) on "Tasks" (§5.1a) leads to the sub-page `/o/:org/people`, whose way back leads to `/o/:org/tasks`, and `/o/:org?by=person` leads to the sub-page (ADR-1189 §5).
- **Audit** (§9.2): an actor `main_agent` / `subagent` reads "Main agent `<name> #42` on behalf of `<person>`" /
  "Subagent `#42.1` of `<name> #42` on behalf of `<person>`" (`actors` of the response with the handles the hub
  computed, `handle` and `main_handle`, rule E-58; the name when the task's name is in the store, else the handle);
  the filter "On behalf of" (`on_behalf_of`).

### 4.0b "Prozesse optimieren" (KOR-53, [ADR-097](../adr/097-process-analysis.md))

The situation view and the workgroup view (§5.1) show the button "Prozesse optimieren" to a person who may write a
workgroup (there: this workgroup).
While the feature `start_net_free` is on, the button of scope `org` stands on "Tasks" (§5.1a) instead of the start page, behind the closed control "Process analysis" (`tasks.org-analysis`), for a person who may write a workgroup (ADR-1189 §5).
It opens a dialog with the workgroup (default: the default workgroup in the
situation view – scope `org` –, the current one in the workgroup view – scope `wg`), the period (1, 7, 30 or 90 days,
preset 7) and, for scope `org`, the sentence "Der Bericht ist für alle Mitglieder der Workgroup <name> sichtbar." (the
analysis reads only that workgroup and the organization level, ADR-636) "Starten" sends the task through the ordinary send
sequence (§4.3) with the fixed title and prompt of `contracts/tasks/analysis.json` in the UI language and
`analysis {scope, since, until}`, then opens it.
`peer_outdated` names the devices to update.
A task whose row names
`no_pr_at` (ten minutes after its first change of a repository without a pull request, while it has none linked that
is open or merged; contracts/changes/DRAFT-PR.md) carries the red badge "kein PR" / "No PR" in the task lists and the
situation view once the list's clock reaches that time.
In a task list the badge is a small control below the row's
link (`tasks.row.no_pr`; a control never stands inside the link) that shows "Changes a repository without a pull
request (marked since <time>)" on a press, by keyboard and by touch (C7: no tooltip); in the detail of an entry of the
situation view the mark and that sentence are plain text.
Analysis tasks carry the
badge "Analyse" in lists and on the task page; the task's profile (`analysis`) is shown without the change button
(with the sentence that an analysis only reads and a way to start an ordinary task).
On every output of an analysis
task the chat offers "Übernehmen": the person chooses the workgroup's or the organization's whiteboard (only where
the person may write; the organization choice repeats the visibility sentence) and the text becomes a whiteboard
entry signed by the person (§6.1).
The agent tool offers the same (`agent-platform optimize`, `optimize adopt`).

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
- **No device choice** (rules E-78 and E-79, ADR-075 §6 as changed): a customer orders compute, never a device.
  The
  composer shows no device or VM and sends no `placement`; the platform chooses.
  Only a platform operator places a
  single task by hand, with the agent tool.
- **Model** ([ADR-641](../adr/641-choose-the-model-of-every-task.md) §7, `ui/composer/ModelChoice.tsx`): a select from
  the one list of the hub, `GET /v1/orgs/{org}/models` (`core/tasks/models.ts`; the client holds no list of models of
  its own).
  The first entry sends no `model_id`: while the feature `task_handling` is off it is "Default (settings)" /
  "Standard (Einstellungen)", the person's default of §8.2; while it is on it is "Default" / "Standard", and the (i)
  beside the select names what the hub applies to what is sent without a chosen model: no agent combination sent - the
  model of the workgroup's default agent (only while `multi_agent` is on, ADR-1027), else the organization's model of
  the task's handling (§8.6, ADR-1012 §4 and §7), else the person's default of §8.2; an orchestrator task whose
  workgroup default is the third program, or a combination sent of the first program's families - the organization's
  model, else the person's default (the hub takes no default's model for a named combination); a combination of
  another program - "the default model of the agent program".
  "Orchestrator session" runs the first and the second agent program
  (ADR-1012 §7): while it is chosen the field "Agent" offers only the rows of these two (`fullProgram`), and a workgroup default or a pick
  of the third program sends no combination ("your current access"), so the hub chooses
  the first or the second one (ADR-1027 §5).
  Then every model in the hub's order that belongs to the family of the chosen agent combination (ADR-1027 §4; when
  the workgroup default is "your current access" or an orchestrator task's workgroup default is the third program, and
  the hub says that it chooses the program (`agent_program_choice`), the models of both programs, of which a chosen one
  decides the program; when no family is known - an older hub, an agent setup not read yet, the feature `multi_agent` off - only
  the first program's families `claude` and `openrouter`; the model picker of the task details
  filters the same way by the task's pinned family).
  Where the access kind of the combination is known - the agent chosen here, the workgroup default being set, the pin of a task - the picker offers of that family only the models that access kind runs (`familyModels` of `core/tasks/combination.ts`, ADR-1027, amendment of 2026-12-31).
  These are for DFX access the models the hub lists an access `platform` for, without the withheld ones, and for a Claude access never a model of DFX access only, because the hub refuses every other one.
  A task without a pinned combination walks its owner's settings, so its picker shows a model of DFX access only with the result the hub names for such a task (`unpinned` of the model: `state`, `until` and `selectable`; `unpinnedModels`), and the reason beside the chosen model of a closed task is read from the same list.
  The form "New task" never drops a model the person chose without a word.
  The hub stores the list before it is asked for (ADR-5092, 03-api.md §4): while it has stored none for the person (`computed_at` null), a line below the select says that the list is being prepared.
  When a later read of such a list fails, the line gives way to the failure with "Reload", which reads the list again without a further frame: the hub sends none for a list that says the same.
  Every view that reads the list - this form, the model on "Details" (§5.2b), "Task handling" (§8.6) and the default agent of a workgroup - reads it again on the live frame `org_models` of its organization (03-api.md §5) and after a reconnect of the live channel; no timer reads it ([KONZEPT E-105](../KONZEPT.md#e-105)).
  Such a later read that fails leaves the list that is shown.
  While the list is not there, no stored model is replaced: a select keeps showing the stored or preset model by its ID, and the form sends the model of the workgroup's default agent as it is, which the hub judges from the data itself.
  A chosen model can leave the models offered for choice: the agent setup arrived after the choice and its agent does not run the model, or the list no longer offers it.
  The form then names the model, says that it cannot be used here, and holds the start until the person chooses a model again or takes the default (`composer.model.lost`).
  A change of the agent by the person still starts on that agent's default.
  Each model is shown with its label, its retirement day ("retires 2027-02-15") and, when no
  access offers it now, its reason as the hub names it (`state`, `until` and `selectable` of the model; KONZEPT E-58): "quota used up until 14:05" (every access that serves it has used up a window that
  counts for it) stays selectable and a line below the select says that the task waits until then; "not with your setting
  “Model access”" (only an access the person's access preference does not use would offer it), "not with
  your settings for DFX access" (only a DFX access the person's fallback settings bar would offer it), "no access" (an
  access would offer it, the person has none) and "not offered" (no access offers it) are listed but cannot be chosen,
  because no access of the person could run it (the start would fail `model_access_unavailable`).
  Below them, as a
  group "Not offered by the provider" that cannot be chosen, the models the provider withholds with their reason ("only
  for organizations the provider verified", "retired").
  A chosen model goes into `POST /v1/tasks` as `model_id`; a
  failed send repeats the same request only while the model is unchanged.
  While the list is not read (or a hub of an
  older release has none) the field is not shown and the task takes the default.
- **To-dos** (`ui/composer/OrderTodos.tsx`, `core/tasks/orderTodos.ts`, [pull request records](../pull-request-records.md) "How the to-do list is built"; only while `features.task_todos` of `GET /v1/config` is true, off the composer shows nothing of it and sends no `todos`): the field "To-dos" below the prompt, for "To-do only" (§8.6) and for a start alike.
  A text is added with "Add" or with Enter in its field (Enter there never sends the task) and removed with "Remove"; an empty text is not added, and a text has at most 300 characters ("A to-do has at most 300 characters.").
  At 20 to-dos the field gives way to the sentence "A new task takes at most 20 to-dos.
  Add more on the task's page once it is created." / "Ein neuer Task nimmt höchstens 20 To-dos mit.
  Weitere fügst du auf der Seite des Tasks hinzu, sobald er angelegt ist.".
  On send each text is sealed in the browser as the event `task.todo` of the new task under a new UUIDv7 `ref`, the to-do's ID, and the events go as `todos` in the same `POST /v1/tasks`; the answer's `todos` give their positions, with which they enter the event reader.
  A request repeated after a lost answer keeps its list; another list makes a new request.

While the feature `start_net_free` is on, the start page has no composer (§4.0, ADR-1189 §5): the composer of each workgroup page (§5.1, "New task") shows the suggestion chips, and the empty state of "Tasks" (§5.1a) and `/o/:org?new=1` lead to "New task" of a workgroup page (`/o/:org/w/<wg>?new=1`, §4.0 "Start page of net free").

Every send creates a task (KONZEPT §2), even for a short knowledge question.

### 4.2 Title derivation (deterministic)

`title = first non-empty line of the prompt`, with all runs of Unicode whitespace collapsed to one space and trimmed;
if longer than 80 characters (counted in Unicode code points) it is cut to 79 code points + `…`.
Implemented in
`core/tasks/title.ts`, vector-tested.
The title is the body of the `task.meta` event; a session may later refine it
with `task.set_title` (shown as "renamed by session").

### 4.3 Send sequence

1. Ensure device (`03-api.md` §4.6.1 step 1): if the workgroup has no assigned device, the user is admin (in a private
   org the single member always is) and the org has platform access (ADR-026), assign the first platform candidate automatically (verify platform log, build
   `device_assign` + wraps of `WK`, `OK`, own `CK` batch).
   Shown as the first countdown step "Assigning execution
   device".
   If not allowed or no candidate the task is still created and waits (step 2; §4.4 shows the follow-up).
2. Encrypt `task.meta` and `prompt` (scope wg, `lh` = verified head), `POST /v1/tasks`.
3. Navigate to `/o/:org/t/:task?tab=terminal` immediately: the person started an agent, so the tab "Claude Code"
   (§5.2a) shows the prompt and the start (ADR-105 addendum "The plain link opens the task"; the plain link of the task
   opens "Details").

Files and images (ATT-01, ADR-109): the composer of the home screen, of the task list and of the chat takes files
by the button "Attach file" (several at once), by dropping them onto the composer and by pasting an image into the
prompt field.
They are listed with name and size, can be removed and are checked at once (at most 10 per prompt,
1 byte to 32 MB each; a file that cannot be read says so).
Sending first seals and uploads each file
(`04-crypto.md` §4.14: `PUT …/attachments/{object}/chunks/{index}`, then `POST …/commit`) and then seals the
prompt with their references in `attachments`; a failed send keeps the uploaded references, so a retry to the same
workgroup uploads nothing again and re-sends the identical prompt.

### 4.4 Countdown panel

- Starts at `min(estimate_ms, 10000)`, counting down in whole seconds (tenths below 3 s), rendered as large digits
  with a progress ring.
  The `POST /v1/tasks` response names the main session waiting without an estimate, because the scheduler's worker
  places it right after the answer (`03-api.md` §4.6.1, ADR-2431 decision 9 as amended): the countdown starts from
  the moment the session's `estimate_ms` arrives (SSE `session` frame, `GET /v1/sessions/{id}`; `estimatedAt` in
  the store), or from the response when it already names one; until then the panel shows the waiting state below.
  **No spinner** anywhere in this panel.
- Below: **status step list** built from `session_transition` rows (SSE `session` frames, `GET /v1/sessions/{id}`):
  `requested`, `vm_assigning`, `vm_ready`, `sandbox_ready`, `agent_starting`, `prompt_delivering`, `working`, each
  with a check mark, the device-reported time and the elapsed time since task creation (hub clock offset from
  `hello.hub_time` is applied).
  The current step is highlighted.
- Countdown reaches 0 before `working`: the digits are replaced by **"Delayed"**, the current step and a live elapsed
  counter ("Starting the agent – 12.4 s").
  The panel stays until `working` or `failed`.
- `estimate_ms` is null (`scheduling`): instead of digits the panel shows the real reason, with elapsed time, in
  two kinds (ADR-075 §7): **waiting for room** – `capacity_exhausted` ("All execution devices are full – the task
  starts by itself as soon as there is room"), `wg_vm_limit` ("The workgroup uses as many VMs as allowed – the task
  starts when one of them has room"); **waiting for a device** – `device_offline` ("The execution device is offline
  – the task starts as soon as it is back"), `no_device` ("No execution device is assigned to this workgroup" with
  the button "Assign a device" for admins, which assigns the first candidate as in §4.3 step 1, else "An admin of the
  organization can assign one"), `platform_access_required` ("This organization has no execution device yet – DFX
  has been notified").
  A task that still waits for a device chosen before rule E-78 (`placement_full`, `placement_offline`, no longer given) says so with its name.
  **Interrupted**
  (category `interrupted`, ADR-087) – `device_failed` ("Interrupted: the device failed – the task continues once the
  device is back or another suitable device can take it over"); no action: it moves by itself, also when a
  device was chosen for it (rule E-78 point 6).
  Only a failed device interrupts; a device below the minimum runner version (KONZEPT E-89) interrupts no task, its successor waits with `device_outdated` (category `waiting_for_device`).
- The card "Agent" of the task page (§5.2b) and the sessions tab name device and VM of the running session ("on <device> · vm-…").
- `working` reached: panel collapses into a one-line summary "Ready in 4.2 s" (kept in the chat timeline).
- `failed`: error from the catalog (`state_reason`) and "Retry" (sends the same prompt as a follow-up, §5.2).

## 5. Tasks, chat, sessions, terminal

### 5.1 Task list (`/o/:org/w/:wg`)

Newest activity first (`GET /v1/workgroups/{wg}/tasks?order=activity`, KOR-32), with decrypted title, status mark
(the hub situation and mark of §5.1a; the ticket status beside it reads "Ticket: …"), owner display name, last activity; filter by
state.
Composer (same as §4.1) for users with `wg:write`.
Task creation is possible in any workgroup with
write access.

**Monitor chip (ADR-940 §8).**
A task with a monitor carries the chip "Monitor: <state word>" ("Monitor: Running",
"… Degraded", "… Silent", "… Paused", "… Off") with the tone of its state, next to the chips of its working modes.
The state is the hub's task-row field `monitor_state` (`rowMonitorState`), never derived by the client: the record's
state while the mode is on and the task open (`running` while no record exists yet), `off` once the mode is off or the
task is closed; a task that never had the mode has no field and no chip.
A monitor's state change reaches the row as the `task` frame with the new `monitor_state`.
The chip sits inside the row's link and links nowhere itself; the monitor's values have their one place in the task's
monitor block (§5.2b).

**A calm page** (rule [E-70](../KONZEPT.md#e-70), [ADR-796](../adr/796-calm-pages.md), §12.3c; WP-1).
The landing page
`/o/:org/w/:wg` has the heading "Tasks of <workgroup>" and the links to the workgroup's pull requests, whiteboard and
settings.
Its summary shows the hub's counters of the workgroup (`GET /v1/orgs/{org}/tasks/counts` with `wg`): all
tasks and one figure per ticket status.
For users with `wg:write`, "New task" (`tasks.new`, `?new=1`) is one control
that opens the composer and "Capture task", and "Process analysis" (`tasks.analysis`) a labelled disclosure with
"Optimize processes" (§4.0b), what it is behind the i symbol beside its label (C15).
While the feature `start_net_free` is on, the composer behind "New task" also shows the suggestion chips of §4.1, which the start page then no longer has (ADR-1189 §5).
Then the ten tasks with the newest activity and "Show all {n}"
(the hub's total) to the sub-page `/o/:org/w/:wg/all`: every task in the sub-page shell (`FullListPage`, heading "All
tasks of <workgroup>", the way back) and its one filter bar with three visible controls (C5) – the title search (the
bounded search of §5.1a, placeholder "Words from the title"), the state and "More filters" –, and the order of the list
("Sort by", the orders of §5.1a).
"More filters" (`calm.filter.more`; its sheet is named in the address as
`?filters=1`) holds every other filter and names the number of active ones: the ticket status and, with their own
controls, the situation of the open tasks, urgency, person, topic, GitHub organisation and repository.
Every active
filter is a chip of the bar that removes it (`calm.filter.chip`), in one line, and the bar's one "Reset" clears the
search and every filter of the list.
The
state of the list stands in its address (C4), so a reload or a link shows the same list: the filters with closed
values or IDs in the query, one parameter each (`state`, `status`, `urgency`, `overview` for the situation of the open
tasks, `assignee`, `topic`), the order as `sort`, and the search text in the fragment (`#q=`, which a browser never
sends: D-796-4).
The GitHub organisation and repository are sealed free texts and stay in the page's state.
A row
shows its title once: below it the agent's handle (its name only
when a person gave it one) with the working modes, the ticket fields and the badges in one line; the last activity is a
relative time whose button shows the exact local time on a press, by keyboard and by touch (C7).
It stands beside the
row's link, which covers the other cells: a control never stands inside a link.

**Volume (ADR-086 §1).**
The rows are a windowed list (`tasks.list`; the home screen's recent tasks use the same list
with 5 rows and no paging): newest first, 100 rows at first, 50 more per move, at most 100 rows rendered;
the next page (`next_before`, 50 per page) is read while scrolling, when the window reaches the loaded end (§12.4).
A task row is a heavy row, so the list and the board render two pages at most (`LIST_MAX_ROWS`, ADR-086 §1 "Weight, not only rows"): 200 rows measured 8 311 elements and 200 board cards 7 259, over the page budget of 6 000 (KOR-35); the grouped list of the dashboard keeps its window of 200 (§5.1a).
Titles and owners of the rows and the attention map each come from one store selector
per list; every row receives its own attention record and is memoized on that content; time formats are created once
per locale.

**Being unlocked (ADR-058 §2).**
When the user may read a workgroup but holds no key of its current epoch (typically an
admin reading it by inheritance before a key holder has delivered the key by catch-up), the task list keeps its
metadata and shows one calm line above it, and the task page and the workgroup whiteboard show that line instead of
their content: "Being unlocked – the content appears as soon as a member or device of this workgroup has been online."
No error, no code, nothing to do; it disappears with the key.
If the verified log shows that no active principal other
than admins reading by inheritance can hold the key (no explicit member, no assigned device, the author of the current
epoch gone), the line says instead: "Older content of this workgroup can no longer be opened: nobody who could still share it is
left.
New content becomes readable for you shortly." – the rotation job (§11, job 4) of an admin then rotates the
workgroup silently, so new content is readable for every reader again (`core/jobs/rotation.ts`, ADR-058 §2).
The
line appears only once the org's job queue has run and is idle (`core/org/unlock.ts`).

### 5.1a Task overview (`/o/:org/tasks`, KOR-32)

Navigation entry "Tasks" directly below Home (sidebar, icon rail, phone bottom bar).
All tasks of the workgroups
the user can read (from the verified log; others are never requested), newest activity first: the lists of §5.1 per
workgroup merged with per-workgroup cursors (a row is shown only when no unloaded row can precede it).

**A calm page with its full list** (rule [E-70](../KONZEPT.md#e-70), [ADR-796](../adr/796-calm-pages.md), §12.3c;
WP-1).
The landing page `/o/:org/tasks` has "Tasks", its introduction behind the i symbol beside it (C15) and "Capture task" (a link to the capture form
of the full list, `?capture=1`).
Its summary shows five figures, each the hub's counter over every organization of the
user (below): all tasks, the three ticket statuses and the urgent tasks; a figure is a link to the full list with that
filter set (`?status=`, `?urgency=`, the full list's own parameters of these filters).
One quiet control, "Situation"
(`?situation=`, below), then the ten tasks with the newest activity and "Show all {n}" with the hub's total.
With a situation chosen, the page shows the whole list of that situation in their place: the shared windowed list, without
first ten entries and without "Show all".
Its next page comes by itself while scrolling (§12.4).
An address of the landing page that names a saved
view, the grouping by responsible person or "My tasks" (`?view=`, `?group=person`, `?mine=`) opens the full list, so
older links keep working.

**While the feature `start_net_free` is on** ([ADR-1189](../adr/1189-start-page-net-free.md) §5 and §6), whose start page has no composer, the landing page also holds what only the situation view offered:

- the badge of the tasks that wait for a decision of the user (`needs_decision_mine`, `shell.badge.attention`) on the navigation entry "Tasks" in the sidebar, on the icon rail and in the phone's bottom bar; "Home" keeps the red count of its tile "Waiting for you";
- above the list, because it reads on while scrolling and nothing stands below it, `tasks.start-views`, which shows no situation: the numbers of the situations have their one place on their sub-page, which the start page links with "Situations" (§4.0, rule E-61);
- the link "By person" (`tasks.people`) to the sub-page `/o/:org/people`;
- for a user who may write a workgroup, the closed control "Process analysis" (`tasks.org-analysis`) with "Optimize processes" of scope `org` (§4.0b), what it is behind the i symbol beside its label (C15);
- for a user who may write no workgroup, in its place the note of the situation view (`home.read-only`);
- in the empty state of the list, instead of the way to the start page, the sentence that a task is created with "New task" on the page of a workgroup and the link "Create a task in <workgroup>" (`tasks.overview.create`) to `/o/:org/w/<wg>?new=1`, which opens "New task" there (§5.1);
- that workgroup is the one the composer of the situation view preselected (`newTaskTarget`): the default workgroup if the user may write it, else the first one the user may write;
- for a user who may write no workgroup, the empty state shows only "There are no tasks yet.", without that sentence and without the link.

While that feature is on, the pages around it also keep what the start page offered:

- the full list `/o/:org/tasks/all` shows the same empty state, through the same component (`FirstTask`);
- the link names the workgroup as the composer of the situation view did (`workgroupLabel`): its name, else "Default workgroup" (`home.wg.default`) for the default workgroup and "Workgroup" (`home.wg.unnamed`) for any other;
- the sub-page `/o/:org/situation?show=<tile>` names below the name of the situation the split line of the situation view's list (`tileScope`) where other organizations have tasks of the situation (`home.situation.scope`, `data-count`);
- that split line names no tile, which the sub-page has not: "{here} here, {other} in other organizations – {total} together" (`attention.overview.list.split`);
- where none has, it names there the hub's number of the situation's tasks in this organization, which "Show all {n}" named ("{n} in this organization", `mainagent.situation.here`), and nothing while the counters are unknown;
- on the sub-page of "Needs a decision", below its numbers, "Show all {n} subscriptions that need you" (`attention.subscriptions.all`, `home.situation.subscriptions`, `data-total`) leads to `/subscriptions/all?waiting=1` with the hub's `count` of `owner_requests`, the own ones, while there is one: the figure "Needs a decision" of that sub-page counts these subscriptions beside the tasks;
  while that number is not known (its newest read failed, or the read of the list it waits for; an older hub) and the tile counts one, the link is "Go to the list of subscriptions" to `/subscriptions/all`, without a number;
- for an admin beside it "Show the subscriptions of your organizations that need an admin" (`home.situation.subscriptions.orgs`) leads to `/subscriptions/orgs` while the hub's `org_subscription_requests` names one;
  while that number is not known (its newest read failed, or an older hub) the link is the plain "Subscriptions of your organizations" while the tile counts a subscription;
  a user who is no active admin (any more) sees neither, whatever number was read before;
- the sub-page `/o/:org/people` has above its list the link "In other organizations ({n})" (`overview.elsewhere`) to `/o/:org/situation/organizations?by=person`: there the other organizations with open tasks and the number of each (`of=open` of `GET /v1/me/attention/organizations`), each a link to `/o/<other>/people`, as the view "By person" of the situation view did;

The link of "Finished today" to the tasks of the default workgroup has no replacement on this page.
The task list of every workgroup the user may read and that is not archived is a link in the sidebar's list of workgroups (`shell.sidebar.workgroup`, from `lg`, §12.1), and on the page "Workgroups" (`/o/:org/workgroups`, every width, §7.2) the name of every workgroup the user has an access to is such a link (`workgroups.item.name`).

The sub-page of "By person" leads back to this page ("All tasks").
The sub-page of a situation leads back to the start page ("Home"), whose link "Situations" opens it (§4.0).

The full list is the sub-page `/o/:org/tasks/all` (`FullListPage`: heading "All tasks", the way back): everything the
rest of this section describes.
Its head has the introduction behind the i symbol beside the heading (C15) and "Capture task" (the form is collapsed until it is
opened; `?capture=1` is its open state in the address, removed when it closes).
Every filter is in the one filter bar of the sub-page shell, with three visible controls (C5): the title search
(placeholder "Words from the title"), "Situation" and "More filters" (`calm.filter.more`; its sheet is named in the
address as `?filters=1`), which names the number of active filters it holds: "My tasks" first (below; a choice of the
bar) and, with their own controls, organization where applicable, workgroup, "Only open tasks", the
counters, task state, labels, status, urgency, person, topic, GitHub organization and repository.
While the table
shows the title column, its header is the search and "My tasks" stands beside "Situation".
Every active filter is a
chip of the bar that removes it (`calm.filter.chip`), in one line – the bar's own, the ones with their own controls
and the ones of the table's columns that are not shown – and the bar's one "Reset" (`calm.filter.reset`), offered
while any filter is active, clears the search and every filter of the list.
The shell also holds
the order of the list ("Sort by"; the table orders by its columns).
The one view switch of ADR-455 offers List, Table
and Board, beside it "Group by" and the saved views; `?view=<id>` names an applied saved view, never a presentation
mode.

**My tasks.**
The filter "Whose tasks" of the bar with its one choice "My tasks" (`calm.filter.select` with the key
`mine`; it replaced the checkbox "Only my tasks") narrows the dashboard to the tasks the reader created or is assigned
to, in the list, the table and the board alike and on every screen size.
The hub applies it: every list is asked with
`mine=1` (03-api.md §4.6) and the counters with the same, so the result is complete without a scan and the counters
count the same set.
The hub resolves the reader from the signed request – the request names no person – and counts as
the reader's own also what an agent account of the reader created or is assigned to.
A row does not say whose task it
is, so such a list takes no new row from a live frame and loads again when a row of its workgroups appears or changes
its state, status, urgency or person (as a list by situation does).
The counters per status ("To do", "Begun",
"Completed"; a click filters, a second click clears) that count the reader's tasks are the status counters of "More
filters", where the filter stands: there is no second row of figures on the page, and the order is the shell's "Sort
by".
The choice is kept in the address (`?mine=1`; any other value filters nothing and leaves the address – but
`mine=0` beside a saved view the address names without `kept`, which switches "My tasks" off against that view,
below), so a reload and a shared link show it, each reader with their own tasks, and it is a chip of the bar ("Whose
tasks: My tasks"); a saved view keeps it as its filter `mine` (below) and sets it in the address when it is applied,
and a view that kept "only mine" of an earlier version applies as "My tasks".

The state of the full list stands in its address (C4, C5), so a reload or a link shows the same list.
In the query,
one parameter each: `situation`, `mine=1` ("My tasks"), `org` and `wg` (the chosen organizations and workgroups, IDs
separated by commas), `state`, `status`, `urgency`, `overview` (the situation of the open tasks), `assignee` and
`topic` (an ID or `none`), `open` ("Only open tasks": `1`, and `0` where `?group=person` opened the list with it and it
was switched off), `labels` (the chosen labels, IDs separated by commas), `not_unique=1` ("Only not unique"), the
order as `sort`, `capture=1` and `view`.
The table's column filters with closed values stand there as well, one
parameter per column, `f.<column>` (a built-in column by its name, a custom field as `field:<field ID>`): the chosen
options of a choice field by their IDs, separated by commas; a range of the number, of creation or of last activity –
the columns the hub knows itself – as `<min>..<max>` (whole numbers or days `YYYY-MM-DD`, an open side empty), only
while its bounds are valid; and `yes`, `no` or `empty` of a yes/no field.
A value that is no choice of its filter
filters nothing.
The search text stands in the fragment (`#q=`), which a browser never sends (D-796-4).
What a person
types about sealed content stays in the page's state and never reaches the address, because the query reaches the
hub on a reload: the GitHub organisation and repository, the text filters of the table's columns and the range of a
custom field (its bounds are free input about the sealed values of `task.fields`; such a range in a link filters
nothing), as does a range while a bound of it is not valid yet (text a person is still typing); the mode, the columns
with their order and widths, and the grouping are page state as well.

**A saved view in the address.**
A saved view applied sets its filters and its order in the address beside `view`
(choosing it is a step of the history), together with `kept=1`: the address then keeps the filters and the order of
the list itself, completely – a filter it does not name is not set, also one the view sets.
Every address the page
writes under a view carries `kept=1`, so a reload, "back" and "forward" restore exactly the list that was shown: a
filter of the view the reader removed stays removed, and "Reset" under a view (`?view=<id>&kept=1`) stays a list
without filters.
An address that names a view without `kept` – a link, a bookmark, an address of before – is the view
as it is stored, changed by what the address names itself: a filter or an order it carries wins over the view's, and
`mine=0` switches "My tasks" off against a view that keeps it while the view's other filters apply; the page then
writes that state into the address with `kept=1` (it replaces the entry).
So `?view=<id>` alone is the stored view.
"No saved view" and a view just saved from what the dashboard shows keep the filters of the address as they are.
The mode, the columns, the grouping and the sealed free texts of a view are page state and come from the stored view
whenever the address names it.
In a list ordered by a consumption figure a row names that one figure, and "All figures"
opens the six of them (C6).

**List.**
From `md` it is one table-like white card with a gray 1 px border, shared header and row separators: Title,
Workgroup, Status, Owner and Last activity.
The title cell keeps every secondary fact of §5.1; Status is the mark
below.
Below `md`, the shared table frame, header and separators are absent; each row is its own white card link with
a gray 1 px border, 12 px corners, a gap to the next card and those four facts as label/value lines.
It is the same
windowed `tasks.overview` list and loads further pages while scrolling as §5.1 does.

**Board.**
Except that Board suspends a chosen situation and reloads the hub list without it, the same loaded rows,
through a bounded window with the same controls as the List (a switch between List and Board starts it at the newest
rows) and without a second request or list state, appear in four columns: "Needs a decision"
(`attention.overview = waiting`), "Running" (`working`), "No agent" (`no_agent`) and "Completed" (`overview =
null`).
A row without an attention record appears in no column until its record arrives.
The client never derives a
column from task or session state.
Each card is a link with title, workgroup, the status mark and owner, and below
it the last activity as a relative time whose button shows the exact local time (C7; a control never stands inside
the link); there is no preview.
From `md` all columns are side by side; below `md`, a four-part chooser initially shows the first
non-empty column in the order Needs a decision, Running, No agent, Completed (Needs a decision when all are empty),
then keeps the column the person chooses.
An empty column says "No tasks in this column"; with no tasks at all only
the page's empty state appears.
Scrolling moves and extends the one bounded board window just as it does for the List, and "Jump to the newest" leads
back to its start.

**Status mark.**
The word is the existing hub situation text (closed uses "Closed"); its decorative 16 px SVG is
amber half-ring and dot for answer/person/merge/decision, blue quarter-ring for working, dashed gray for paused/todo,
green outlined check for result, red filled cross for stuck, and dark filled check for closed.
A missing attention
record says "Loading…" without a mark.
The empty state says that there is no task yet; how to create one stands behind the i symbol (§12.3c, C15).
Details: `decisions/KOR-32.md`.

**Situation filter.**
On the landing page and in the filter bar of the full list, "Situation" offers four lists of the attention records
("Waiting for me", "Stuck", "Running", "Finished today"); it is kept in the address
(`?situation=mine|blocked|working|done`; an unknown value is ignored).
The start page has no counters for them and lists no task (§4.0, ADR-3861).
The tiles of its organization card count the seven task states and lead to the full list: `/o/:org/tasks/all?org=<org>&work_state=<state>`, for "Finished today" `/o/:org/tasks/all?org=<org>&done_today=1`.
The lists of the situations are the sub-pages `/o/:org/situation?show=<tile>`, which the start page opens with its one link "Situations".
Chosen, the list shows exactly the tasks of that situation: the
hub's attention list of its category (`GET /v1/orgs/{org}/attention`, "Waiting for me" with `mine=1`, "Finished
today" with `since` = local midnight) with the entries, actions and paging of §4.0, and the other filters give way to
it.
"All" of the choice, the chip of the situation or "Reset" returns to the full list.
This situation view keeps its row entries and has no view switch.

**Bounded search.**
Titles are encrypted, so the title search filters the loaded rows ("My tasks" does not: the hub
applies it, above).
One step of the search
(a new search text or filter starts the first) loads at most 10 further pages, one page of the binding list at a time, and stops earlier
once 50 rows match or no list has a further page; a load already running is awaited, a replaced request stops.
Then the
list says "Searched the N most recent tasks."
("Searched X of N tasks." once the hub reports a total).
The next step of at most 10 pages starts by itself when the end of the results comes into view while scrolling, so results
that do not fill the view are searched further at once; there is no button for it.
Once no list has a further page, the list says that every task was searched.

**Captured tasks (KOR-77, [ADR-107](../adr/107-captured-tasks.md), E-41).**
Beside the composer of §5.1 and in §5.1a,
"Capture task" opens a form: title (required), description, person (members of the organization, agent accounts
included), topic (choose, or create a sealed `topic.profile`), GitHub organisation and repository (suggestions, free
input allowed), urgency (preset normal); it sends `POST /v1/tasks` with the sealed `task.meta` alone, so no agent
starts.
Rows show status, urgency, person and topic.
The status is the person's bookkeeping, not the agent's state,
and never reads like a working agent in English: `todo` "To do", `inProgress` "Begun" (not "In progress": a begun task
may have no agent working on it), `completed` "Completed"; in German the words of the owner's lists (ADR-455 §5):
"Offen", "In Arbeit", "Erledigt".
The entries of the situation view do not show it (§4.0).
Both lists filter by person, topic, urgency and status at the hub
(`assignee`, `topic`, `urgency`, `status`) and by GitHub organisation and repository in the browser with the bounded
search above.
The task page shows the fields with "Edit" (`PUT /v1/tasks/{task}/fields`; title, description,
organisation and repository as a new sealed `task.meta` over the task's own newest one, read first; a field left as
the form showed it keeps its current value), the status as a choice (completed closes the task), and for a
task without a main session "Start agent" (its first prompt: title, blank line, description; editable).

**Task dashboard (KOR-77, [ADR-108](../adr/108-task-dashboard.md)).** §5.1a is the dashboard of every task the
user reads: every organization of `GET /v1/me` with a verified log and every readable workgroup there, captured tasks
and agent tasks in one loaded set; with several organizations each row names "organization · workgroup", and the filters
offer the organization and the workgroups of all of them.
"More filters" of the filter bar contains the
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
counter sets that filter, a second click clears it (the tiles are also a filter of both task lists).
They load
again when a filter changes, when a row of the shown workgroups appears or changes its state, status, urgency or
person, and after a reconnect; a list filtered by group loads again then too (a row frame does not carry the group).
Until the answer for another organization, filter or workgroup is there, and after a failed request, which says so, they show dashes, never the numbers of an earlier read; a read again of the same question keeps its numbers until the new ones are there.
While the hub answers `counting` instead of figures (KEPT-COUNTS), every place that shows its figures shows dashes or nothing, never an earlier figure and no error, says that the tasks are being counted, and asks again after five seconds (`COUNTING_RETRY_MS`).
The note is one element (`CountingNote` of `ui/screens/tasks/TaskCounters.tsx`, the text `tasks.dashboard.counting`), quiet and in place, so a figure that arrives replaces it without a jump.
It stands under the counters of the task overview (`dashboard.counts.counting`), under the summary of the task list of a workgroup (`tasks.summary.counting`), once under Home's tiles "Waiting for you" and "My open tasks" (`home.work.counting`) and under the tiles of an organization's card (`home.org-card.counting`).
The badge of the entry Home, which shows nothing at zero, shows a grey dash instead of the red count, with the note as its title and as the text of a screen reader (`shell.badge.attention.counting`).
The counters per person of the task overview (`tasks.group.person.counting`) and the member list (`PeopleStatus`) say the same of their figures.
The hub counts the seven task states of the design DFX Work in the same answers: `by_work_state` (Waiting for merge `merge`, Waiting `waiting`, Running `working`, Goes on by itself `pending`, Not known `unknown`, No agent `noagent`, Finished `done`) and `done_today`, the tasks closed since the start of the reader's day ("Finished today"; contracts/changes/DFX-WORK-STATES.md).
Every row's attention record names its state as `work_state`; the client shows these values and derives and adds up none of them (E-58).
A row in the state `noagent` whose record is `done/pull_*` shows the words of that reason instead of "No agent" (`workStateKey`), for example "Review missing" / "Review fehlt": what the task's pull request lacks.
A filter by one of the five states (the Home tiles, the status select of the filter bar) is the hub's query parameter `work_state` of the list and of the counters (filter key `work_state`); the hub decides which rows such a list holds, so a changed row does not move into it from a frame and the list loads again instead.
Each entry of the hub's `people` names the person's open tasks per state (`by_work_state`); "Members" shows Open, Waiting and Running per person from it and adds up nothing.
The tile "Finished today" opens the list with the hub's query parameter `done_today`, the zone of the reader's day the counters counted in (`UTC` for counters read without `tz`; filter key `done_today`, `withDoneToday`), so the list holds exactly the tasks `done_today` counts; the hub decides its rows, as for `work_state`.
The address `/o/:org/tasks/all?done_today=1` holds that list on the Tasks page, for the hub's UTC day as Home counts it: the page names the filter as "Status: Finished today" with its "Remove", and "Reset" clears it; the page's counters do not narrow by it.
"More filters" of the filter bar contains those counters and the remaining
filters.
Sort: latest activity (default), newest, most urgent (`order=urgency`), and by consumption
(ADR-477 §4, §7): most tokens, highest comparison value, most CPU core time, highest memory peak, longest runtime,
highest USD equivalent (`order=tokens|value|core_time|memory_peak|runtime|equivalent`, the hub orders and the merge
keeps it); in those orders every row shows the six figures (`tasks.row.consumption`; "not measured" for a CPU or
memory never measured, never 0, which comes last).
The sub-page of the situations links the
dashboard ("All tasks", `home.dashboard`), so it is one click from there and from the menu.
"Capture task" captures in the
route's organization; once a topic is chosen it shows the topic's custom fields and the organization's labels, which
follow the capture as the task's first `task.fields` (a unique text another task of the topic holds is refused first).
The form keeps every value until that `task.fields` is written: when it fails the form stays open with the reason, the
submit button reads "Save fields and labels" and writes the values again without capturing the task a second time;
"Cancel" then leaves the task captured and empties the form.
A unique text is never captured unchecked: while the
workgroups to check are unknown (no usable log of the organization) the capture is refused ("could not be checked for
uniqueness").

**Labels, table view and saved views ([ADR-455](../adr/455-jira-like-tickets.md) §3, §5, §6).**
A filter "Label" (the
organization's labels, sealed `label.profile`; `LabelFilter`, the label picker of the task page – `LabelPicker`, the
shared searchable picker – in a popup: every label not archived and every chosen one – an archived one as "…
(archived)", so it can be cleared –, "Every label of the organization is archived" when none is left to offer, the
button reads "All" or "N chosen", and a task matches when it carries every chosen label) filters the opened
`task.fields` of the loaded rows with the bounded search above; "Manage labels" creates, renames, colors and archives
them.
A view switch "List | Table | Board" (`tasks.mode`; the list is the default, and its rows show each task's hub
status mark (ADR-108); the same segmented control, `ToggleGroup`, as "By situation | By person" of the situations) shows the
table (`TableView`) or the board as further modes of the same view:

- Rows are the dashboard's rows with its hub filters and paging – every loaded row, never cut, counted once ("Tasks
  loaded: N", `table.count`; while a browser filter searches, the search status names it), said above the table: at
  most 200 of them are rendered at a time, in the window of the shared `WindowedList` (`table.rows`, §12.4), which moves
  while scrolling without a control; columns are chosen and ordered by the user
  ("Columns", the shared searchable picker, ten at a time: show or hide, move left or right, narrower or wider, a display name of its own – `table.columns.title`,
  empty gives the column its own name back; a column's edge can be dragged): number, title, status, urgency, person,
  topic, GitHub organisation, repository, labels, workgroup, created, last activity, and the custom fields of the topic
  filter once one is set.
  A row whose `task.fields` are not read yet shows its labels and custom values as "Loading …";
  a row whose newest `task.fields` is locked (no key, or not readable completely; `selectFieldsLocked`) shows them as
  "locked" (the panel's sentence `ticketing.custom.locked` as its title) – never "Loading …" for good; either offers no
  edit of them and matches no filter of them (an unknown value is no empty one); a task without any `task.fields`
  counts as empty once its workgroup's `task.fields` or its own (`task=`) were read to the start (`knownTaskFields`:
  the one rule of the table, the grouping and the bounded pull).
  A row still unknown after the bounded pages (10 per
  workgroup) is read on its own (`task=`, newest first until its newest set or the start; 8 at a time), so it never
  stays "Loading …".
- In the table the filters of status, urgency, person, topic and labels sit in the header of their column; while that
  column is shown, the same control above the table (the ticket filters, "Label") is left out – a filter is never
  offered twice.
  The list shows them all.
- Sort by every column (a click on the header: ascending, descending, none).
  Activity, creation and urgency descending
  are hub orders; every other order sorts the loaded rows: the table then reads the further pages by itself, one
  request at a time, and says how many tasks it has read.
  While grouped it does the same to count the groups, also in a hub order.
  The hub's order of a query part over the number, urgency, creation or last activity, which ADR-906 invariant 7 makes
  the table's (WM-25), is not sent yet, and the table keeps these sorts; the hub repaired the order's cost with #4177
  (hub-call-inventory `V16`).
  Texts sort as the agent tool
  sorts them: numbers before texts, texts in the one rule of case by code point (`compareKeys`).
- Filter per column in the header: status, urgency, person and topic are the hub filters; organisation and repository
  the dashboard's GitHub filters; the title column the dashboard's search (a view's `search`; the search field above is
  hidden while the column is shown, one control per job); text fields a text, labels, choice fields and the
  workgroup one or more options (the shared searchable picker: at most ten at a time, a search narrows them, ADR-086),
  the number and integer fields a numeric range, creation, last activity and date fields a range of days, yes/no
  fields yes, no or empty – in the browser over the opened values with the bounded search.
  While the hub has work management on (WM-25a), the ranges of the number, the creation and the last activity are
  clauses of the query's hub part instead (`hubRangeClauses`: `>=` and `<=` of integers or days), which the hub
  evaluates for the reader's zone the request names and counts as well; a range with a problem narrows nothing there
  either.
  The day ranges go only while the request names the browser's own zone (a region's zone the hub takes and has not
  refused, `ownZone`); a browser that reports another form (`CET`, for which UTC is named) or a refused zone keeps them
  in the browser by the day of its own clock, as with the switch off, and the counters then do not narrow by them.
  The days of a range the hub evaluates are the hub's, of the years 1900 to 2999: a day outside them (also a partly
  typed year) is a problem of its bound, marked and sent as no clause, and a view with it is refused (`range_invalid`);
  a range the browser applies - every one while the switch is off - takes any calendar day, as before.
  Ranges that would push a query field at the bounds of a hub tree (8192 characters, 8 levels, 50 clauses) past them
  stay the browser's over the loaded rows, and the query is sent alone; the bounds count the tree as it is sent, with
  the clause of "only open tasks".
  A range compares only a
  value of its bounds' type (a number with integer bounds, a day with day bounds); a text filter compares in the one
  rule of the agent tool (NFKC, lower case, stripped: `searchText`).
- Inline edit where the user may write the task: status, urgency, person, topic (`PUT /v1/tasks/{task}/fields`), title
  and repository (a new `task.meta` with the full set, over the task's own newest sealed fields), labels and custom
  fields (a new `task.fields` written over the task's own newest one); both are read first with `task=` (newest first,
  until every field is named or the start is reached), and nothing is written while the read fails or the newest event
  is locked (`meta_locked`, `fields_locked`); a unique text is checked first.
  A task moved to another topic (here and
  in the task page's form) keeps its values, so each unique text field of the target topic it holds a text of is
  checked against that topic's tasks before anything is written (`checkMove`: "already taken", or "could not be
  checked" while its own values are locked and the target topic has a unique field), as by the agent tool.
  The edits of one task run one at a time,
  each on a fresh read after the one before was written; a label edit applies only the labels the user added and
  removed, so a label set meanwhile stays.
  The person editor offers only the people of the row's organization.
- "Not unique" (two writers at the same moment): a unique text column marks the loaded rows whose value another loaded
  row holds too.
  Only while "Only not unique" (`table.filter.duplicates`, in the header of the column) is on or a
  unique field is being edited, every task of the topic in the readable workgroups is scanned (hub filter `topic`,
  every page, and their `task.fields`) and the marks and "Only not unique" follow the agent tool's count over all of
  them; otherwise nothing is scanned.
  A load of the same list that runs already (the table's, another scan's next
  page) is waited for, never counted as a list that could not be read.
- The list of the owner – ID, Repo, Name, Dringlichkeit, Zuständig, Status, Aktiv – is this table with a topic whose
  fields are "ID" (unique text), "Dringlichkeit" (integer 1–10) and "Aktiv" (yes/no), and the display names "Repo",
  "Name" and "Zuständig" given to repository, title and person – in every language; German column words of the
  built-ins are "Name" (title), "Repo", "Zuständig" (person), "Status", "Prio" (urgency).
- Phone: the table scrolls sideways inside its frame (`table.frame`); the page never does.

**Grouping ([ADR-455](../adr/455-jira-like-tickets.md) §5a).**
Beside the view switch, "Group by" (`tasks.group.by`)
groups the list and the table by topic, label, status, urgency, person or a single-choice custom field of the topic
filter, and the one-click "Group by topic" (`tasks.group.topic`, a second click ends the grouping) puts the tasks of
each topic – for example the security holes of the organization – into a group of their own.
Each group has a header
with its name and count (`tasks.group.header`, `aria-expanded`); a click collapses or expands it.
Tasks without a value
form "No topic", "No label", "No person" or "No value", shown last, followed only by "Locked" (key `locked`) for tasks
whose labels or custom values are locked and then "Loading …" (key `unknown`) for those not read yet – neither key is
ever stored in a view's `collapsed`; status and urgency groups follow their code order (to do, begun, completed; urgent,
high, normal, low), every other grouping is sorted by name; a task with several labels stands in the group of each of
them.
The groups are formed in the browser over every loaded row and count all of them (the names are sealed; the
further pages the list reads by itself, one request at a time, complete them); at most 200 rows are rendered at a time, in
the window of the shared `WindowedList` (`tasks.groups.rows` and `table.rows`, §12.4), which moves while scrolling, with
the headers of the groups its rows stand in (a task in two groups is two rows of the window, a collapsed group has none); inside a group the rows keep the list's order or the table's sort; the list renders one section per
group (`core/tasks/grouping.ts`, `Grouping.tsx`), the table one `<tbody>` per group.
A field grouping applies only by a
single-choice field of the topic filter that is not archived; a view's grouping by another field groups nothing.

**By responsible person (owner order of 2026-12-12; only while the hub has `work_management` on).**
"Group by" also
offers "Responsible person" (`tasks.group.by` value `person`), and "More filters" holds "Only open tasks"
(`tasks.filter.open`: status to do or begun, the hub's query `status in [todo, inProgress]`, so list, counters and
figures take it alike).
The sub-page of the situations links "Open tasks by responsible person" (`home.dashboard.people`,
`/o/:org/tasks/all?group=person`), which opens the full list grouped so with only the open tasks - one click; "Only
open tasks" stays set there until it is switched off (`open=0`).
The start page has no such link: the full list is also reached from "Tasks" through the figure of all tasks (`tasks.summary.link.total`), and "Group by" there offers "Responsible person" (§5.1a, ADR-1189 §5).
The responsible person of a task is its person when
it has one, else the person who opened it: the signed author of its first `task.meta`, an agent read as its user
through the verified org log; a captured task nobody started has its opener too.
There is no group "without a person": a
row whose opener is not read yet stands in "Loading …" (key `unknown`) until it is.
A row whose opener can never be
known is a defect and stands in no group: verified `task.meta` events of it are read but their first author that is
no device is no user or agent of the verified log, or only devices wrote them (a task a person request captured) and
the row's `owner_id` is no user or agent of the log either - otherwise that owner, an agent read as its user, is the
opener, the person the hub counts it for -, or none is verified although its title
event is unverifiable, or the row names no title event and every title page of the workgroup was read; an alert above
the groups names these tasks by number (`tasks.group.person.unresolved`).
A row that names a title event the browser
does not hold yet (its `task.meta` arrives after the row, or a dropped live channel lost it) stays in "Loading …": once
every title page is read, the dashboard reads that task's `task.meta` itself (`task=`), when the row appears and again
after every reconnect, so a knowable opener is never reported.
Each header names the person, the number of open tasks and how many of them
are active now (agent state starting or working) - `people` of the hub's counters (`people=1`,
`agent_hub.tasks.people`: the person else the owner, an agent ID as its user, over the same organizations, workgroups
and hub filters as the counters, so only readable workgroups count and never a page-capped list) - and, when not all
of them are shown, how many of the open tasks are shown: the group's open rows (status to do or begun), never its
completed ones (`tasks.group.header.shown`).
The groups follow the hub: most open tasks first, also a person none of
whose rows is loaded yet; then the people of loaded rows the hub names no open task for, by name; then "Loading …".
While a filter of the browser narrows the rows (the search, GitHub organisation or repository,
labels, the table's filters, "Only not unique"), the hub's figures stay those of the hub filters ("My tasks" is one of
them: the figures per person count under it): a person without a
row that passes is no group then, and a line says that the figures are not narrowed by those filters
(`tasks.group.person.narrowed`).
An answer without `people` or with an entry without a person is no
figure: the dashboard says "The figures per person could not be read."
(`tasks.group.person.failed`) and forms no
group of it; more than 200 people say that the figures name the 200 with the most open tasks.
List and table group so;
the board keeps its five task-state columns and does not group by person, like every other grouping, and reads no figures
per person.
A saved view keeps
neither (no `view_group_by` value names it).
This is not the view
"By person" of §4.0a: that one counts the open main agents per owner (only tasks with a started agent, by the owner),
this one every open task by its responsible person.
While the feature `start_net_free` is on, that "By person" is the sub-page `/o/:org/people`, linked from "By person" on the landing page of the tasks (§5.1a, ADR-1189 §5).

"Views" beside the switch: the saved views the user sees (own ones and those shared in the organization; sealed
`view.profile` on the hub, so the same in every browser, E-50) – choosing one applies its filters (every organization
and workgroup it names; with several the choices read "N chosen"), mode, columns, column names, order and widths; for
the user's own view "Save view" (the dashboard as it is now), "Rename", "Share" / "Make private"
and "Delete" (confirmed); "Save as …" saves the dashboard as a new view, private or shared (also a copy of a view of
someone else).
A view of another member is never changed: an event of another author on its `ref` is ignored (an
agent of the owner writes for the owner).
The views are the shared searchable picker (`views.option`, "No saved view" first; at
most ten at a time, a search narrows them, ADR-086).
Whenever a view is applied, one line above the picker names it
("Applied view:" and its name with its shared mark, `views.applied`, `aria-current`) and the picker leaves it out, so
its name is shown once and it is always clear which view "Save view", "Rename", "Share" and "Delete" act on; a form
opened for one view ("Rename", "Save as …") closes when another view or none is applied.
The
applied view stands in the address (`?view=<id>`): going back, forward or reloading applies it again once the views
are read – the view the address names is read by its ref to the start (`&ref=<id>`), also beyond the bounded pull of
the views; an address that names no view read applies nothing ("No saved view" is pressed).
"No saved view" and "Save
as …" change the address in the router's transition: until the address shows the new choice the old one applies
nothing again, so the dashboard stays as it is (the view just saved is the applied one at once).
While an own view is
applied, its newest `view.profile` is read from the hub
(`GET /v1/scopes/{org}/events?kinds=view.profile`, newest first until its `ref` is met or the start is reached; "Reading
the newest version …", `views.loading`), and every change reads it again and is built on that newest version – never
on the bounded pull; nothing is written while it is unknown (a failed read says "The newest version could not be
read: …", `views.load-error`).
Its owner is the author of the first event of its `ref`, so a change first reads every
event of that `ref` to the start (`&ref=<id>`); "Rename" and "Share" change only the name or the flag of the stored
body and a new version starts from the stored body as well, so keys a newer client wrote stay.
Before a name is
checked against the user's other own views (`view_name_taken`), saving, renaming and changing a view read the views of
the organization to the start; when that read stops early a new name is refused unchecked (`names_unchecked`) – a
change that keeps the name, or changes only its case, checks none.
An order by consumption
(tokens, value, core time, memory, runtime, equivalent) is no column of the hub: a view keeps no such order – it is
saved with the latest activity first, and a line under "Save view" says so (`views.order-not-kept`).
The body is `body_view_profile` of
`contracts/events/objects.json`: only the set filters (organization and workgroup – the table's filter of the
workgroup column is kept as `workgroups` –, state, open-task group, status, urgency, person, topic, GitHub organisation
and repository, labels – every one of them –, the filters of custom fields, "My tasks" (`mine`, the tasks the reader created or is assigned to, applied by the hub; the key of the former "only mine"), the search `search` (the field
above the list, or the table's title column; no client writes `title` any more, and the web reads a view's `title` – of
an earlier version – as the search when the view has no `search` and ignores it beside one), the table's ranges `number` (`min`/`max`), `created` and `activity` (`from`/`to`, days) and "Only not
unique" `not_unique: true`), the column keys of `view_column`, their display names
(`titles`, 1–60 characters each), an order always (the list's order, or the table's sort; the latest activity first
when none is chosen), and the grouping with its collapsed groups when one is chosen (`group_by` of `view_group_by`;
`collapsed`: at most 200 keys of `view_group_key` – a status or urgency code, a UUID or `none` –, each once, others
left out).
The list applies every
browser filter of a view as the table does (custom fields, number, created and activity) and names each active one
above the rows as a chip of the filter bar that clears it (`calm.filter.chip`); the table names there the browser filters of the
columns it does not show (hidden, or a field of another topic), which apply all the same – a filter in the header of a
shown column is named only there.
In the table the GitHub organisation and repository filters stand in their column
headers and are the view's `github_org` and `github_repo` (the inputs above the table are hidden while those columns
are shown, so each filter has one control); the title column's header is the search, the view's `search`, and the search
field above is hidden meanwhile.
A view's grouping is saved again as it is stored, also while it does not
apply (a field grouping before the topic's field definitions are read).

The board uses the same loaded, filtered rows as the list except for the situation filter.
Its seven columns are the seven task states of the DFX Work design in their order (`BOARD_COLUMNS` = `WORK_STATES`: "Waiting for merge", "Waiting", "Running", "Goes on by itself", "Not known", "No agent", "Finished"), each the hub's `work_state` of a row's attention record.
A row without a `work_state`, or without an attention record, stands in no column: the browser derives no state.
A column names the hub's number of its tasks (`by_work_state` of the counters the page already reads for the same list key) only while those counters count exactly the board's list: the same organizations, no filter of the browser, no chosen task state and no "Finished today".
Otherwise the columns name no number, never the number of the loaded rows (rule E-58).
The stored situation choice and grouping remain unchanged while board mode suppresses
them, and apply again after another mode is chosen.
The board and list cards share the bounded `WindowedList`.

**The query field** (work package WM-11a, [ADR-906](../adr/906-work-management.md) §6) stands under the filter card while the hub has work management on, and nowhere while it is off.
Its text is a query of the query language and stays in the address's fragment (`#query=`), as the search text does (D-796-4): it names sealed names and title words, and a browser never sends the fragment; "Reset" of the filter card clears it with every other filter, and a saved view keeps none.
While the field or one of its controls has the focus, it offers what may stand at the caret (`query.suggestion`): a field, an operator the field takes, a code, a name of the organization's sealed profiles or a function of the field's kind, at most 20 at once.
After `IN` it offers only the list's `(` and the functions that give a list, inside the list the values of the field; at rest the page shows no options (ADR-796, C3 and C8).
Applying the query (Enter or "Apply query") and Escape close the options, so nothing covers a refusal; the next input or move of the caret opens them again.
"Apply query" sends the hub part as the list key's filter `query`, with the reader's zone, to the list and to the counters, and the browser evaluates the rest over the loaded rows in the bounded scan of the title search; an order of the query orders the loaded rows.
The browser evaluates its part for the day the hub answered for: the reader's zone, or UTC once the hub refused that zone and the page read again without it.
A text that is no query applies nothing, and the field says why, with the character or the field it concerns (`query.problem`); on a phone the field has a row of its own above its buttons.
Rows a lock passed over - a field the query reads that the browser cannot open - are counted above the list and the table (`query.locked`), because they may belong to the result.
Below the field stand the saved filters of the organization (`filter.profile`): the reader's own ones and those other members share, by name, in the shared `Picker`.
Choosing one applies its query; "Save query as filter" saves the applied query under a name, private or shared with the organization.
It is offered only for a query without a refusal whose keys the hub has resolved (anything else is refused `query_invalid`, as by the agent tool); the reader's own applied filter can be renamed, shared or made private and deleted after a confirmation, a named alert dialog.
A name is 1-100 characters on one line, and one person's filters never share a name in the rule of case of the query language.
The header search takes a query as well and leads it here, with the text in the fragment (WM-11b, §12.1a).

### 5.1b Resume notice (task page, KOR-33, ADR-072 §7)

Below the task header, `ContextNotice` reads `context_restore`/`context_reason` of the task's current main session
(`core/sessions/context.ts`; an older hub sends neither field and nothing is shown):

- `context_restore` / `context_reason`: `restored` / null
  - Shown (en / de): muted line "Continued with the full context of the original session" / "Fortgesetzt mit vollem Kontext der ursprünglichen Session"
- `context_restore` / `context_reason`: `restored` / `workspace_partial`
  - Shown (en / de): amber line "Continued with the full conversation; the workspace was only partly restored." / "Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Arbeitsstand wurde nur teilweise wiederhergestellt."
- `context_restore` / `context_reason`: `restored` / `workspace_omitted`
  - Shown (en / de): amber line "Continued with the full conversation; the workspace was too large and was not restored." / "Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Arbeitsstand war zu gross und wurde nicht wiederhergestellt."
- `context_restore` / `context_reason`: `restored` / `workspace_from_git`
  - Shown (en / de): muted line "Continued with the full conversation; git held all of the work – the session checks out its branches again, if it had any." / "Fortgesetzt mit dem vollständigen Gesprächsverlauf;
    Git hielt die ganze Arbeit – die Session checkt ihre Branches wieder aus, falls sie welche hatte." (a checkpoint holds no workspace, the hub stores no copies of code: ADR-072 addendum 2026-12-12)
- `context_restore` / `context_reason`: `restored` / `workspace_unsaved`
  - Shown (en / de): amber line "Continued with the full conversation; the code comes back from git, but changes that were not committed and pushed are lost." / "Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Code kommt aus Git zurück, aber nicht committete und gepushte Änderungen sind verloren."
- `context_restore` / `context_reason`: `fallback` / reason
  - Shown (en / de): warning box (`role="status"`) "This task was continued by a new AI because {reason}." / "Diese Aufgabe wurde mit einer neuen KI fortgesetzt, weil {reason}." with the reason texts of `catalog/resume.*.json` (`context_missing`, `context_invalid`, `context_unavailable`, `version_incompatible`, `restore_failed`, `model_family_changed` (ADR-791),
    `context_overflow` (ADR-064 section 1a); an unknown code gets the generic text)

A restored row with a reason the client does not know counts as a full restore (the conversation is complete).
The
error catalog has texts for `quota_exceeded` (a checkpoint over its quota; shown only where a device error reaches a
user).

**Device failure** (KOR-58, ADR-087 §6).
`DeviceFailureNotice` reads `interrupted_at` and `failover_of` of the current
main session (`core/sessions/failover.ts`; missing or malformed: nothing is shown):

- Field: `interrupted_at` (the hub sends it null once the session ended)
  - Shown (en / de): warning box (`role="status"`) "Interrupted – the device has been unreachable since {time}.
    The task continues once the device is back or another suitable device can take it over." / "Unterbrochen – das Gerät ist seit {time} nicht erreichbar. …", without an action (rule E-78 point 6: it moves by itself, also when pinned to the failed device)
- Field: `failover_of` without `cut: true`, without `model_outdated: true` and without `runner_not_updated: true`
  - Shown (en / de): muted line "Continued after a device failure or a runner below the minimum version (from the last saved checkpoint)" / "Nach einem Geräteausfall oder einem Runner unter der Mindestversion fortgesetzt (Stand des letzten gesicherten Checkpoints)": the device failed
  - A runner below the minimum version is named only for a session moved before contracts/changes/RUNNER-NOT-UPDATED.md; a later move shows its own line (below)
- Field: `failover_of` with `cut: true` (ADR-631 §6 step 4)
  - Shown (en / de): no device failure line: the session repeats a turn cut on a device short of room, and the move note below shows it
- Field: `failover_of` with `runner_not_updated: true` (contracts/changes/RUNNER-NOT-UPDATED.md)
  - Shown (en / de): no device failure line: muted line (`task.runner-not-updated`) "Continued after a release on an updated device – the previous device was not updated in time; no device failed" / "Nach einem Release auf einem aktualisierten Gerät fortgesetzt – das vorige Gerät wurde nicht rechtzeitig aktualisiert; kein Gerät ist ausgefallen"
  - Sessions tab: the ended session `stopped` with `runner_not_updated` gets its own line (`sessions.runner-not-updated`)
- Field: `failover_of` with `model_outdated: true` (ADR-641 §2 as amended 2026-12-12)
  - Shown (en / de): no device failure line: muted line (`task.model-outdated`) "Continued on a device that runs the chosen model – the previous device could not run it, so its start there was ended" / "Auf einem Gerät fortgesetzt, das das gewählte Modell ausführt – das vorige Gerät konnte es nicht ausführen, darum wurde der Start dort beendet"

The Sessions tab marks a session `stopped` with `device_failed` "Cancelled because the device failed or runs a runner
below the minimum version" / "Abgebrochen, weil das Gerät ausgefallen ist oder mit einem Runner unter der
Mindestversion läuft"; the error catalog has `device_failed` (session end reason, scheduling reason, operation error
code).
As a session end reason `device_failed` names a failed device; a runner below the minimum version is named by it only for sessions moved before contracts/changes/RUNNER-NOT-UPDATED.md and by the operation error code.
A later move off such a device ends the session with its own reason `runner_not_updated` and its own line.

**A move off a device short of room** (ADR-631 §9, and for a task whose work VM start is stuck ADR-953 decision 4; always, no gate since ADR-1284; the hub writes the row at the move's end).
No step before a move: the person is not asked.
Afterwards `TaskMoveNote`, below the device failure notice, shows the
newest audit row `task.moved {from_device, to_device, reason, cut}` of the task (`core/sessions/moves.ts`, read from
`GET /v1/orgs/{org}/audit?action=task.moved&task=`: when the page opens, when the
task or its main session changes state and after a reconnect; a row outside the contract is left out).
The row names
the released session; the note is shown while that session is the task's current main session (right after its end,
also when the end created no next session), or the session the current one continues after a cut (`failover_of`), or
the main session right before the current one - then only while the current one runs on the row's `to_device`
(`movedHere`) -, as a muted line (`role="status"`, `data-reason`, `data-cut`) with
both devices named as the page names devices (`useDeviceNames`, the header's placement):

- Row: `cut: false`
  - Shown (en / de): "Moved to {to} because {from} had no room" / "Auf {to} verschoben, weil {from} keinen Platz hatte"
- Row: `cut: true`
  - Shown (en / de): the same, followed by " – the turn that waited for a work VM is repeated there" / " – der Arbeitsschritt, der auf eine Arbeits-VM wartete, wird dort wiederholt"
- Row: none readable, current main session with `failover_of` and `cut: true`
  - Shown (en / de): "Moved to a device with room because the previous device had no room – the turn that waited for a work VM is repeated there" / "Auf ein Gerät mit Platz verschoben, weil das vorige Gerät keinen Platz hatte – …"
- Row: none readable, current main session with `failover_of` and `cut: true` on the device the session named by `failover_of` ran on
  - Shown (en / de): no move (`data-testid="task.cut-here"`): a cut turn may be repeated on the short device again (ADR-631 §6 step 4) and the hub writes no `task.moved` for the source device - "The turn that waited for a work VM was ended to move the task to a device with room – it is repeated on this device, the task did not move" / "Der Arbeitsschritt, der auf eine Arbeits-VM wartete,
    wurde für einen Umzug auf ein Gerät mit Platz beendet – er wird auf diesem Gerät wiederholt, die Aufgabe ist nicht umgezogen" (as the runner's restore note, 05-runner.md §6.6)

Nothing is shown without a move or a cut.
The hub writes `task.moved` at the end of every released session (03-api.md §4.6.3):
when the end creates the next session, with the device it was placed on; when no prompt waited and the end creates
none, with the stored target (none without one) - so the note shows right after that end, while the ended session is
still the task's main session.
A follow-up within `MOVE_COOLDOWN` (30 min) of that end (`ended_at > now -
MOVE_COOLDOWN`) still belongs to the move: it is placed on the stored target first, else on the next device with room,
else by the scheduler, and writes `task.moved` with the device it chose unless that is the source or the end already
wrote that row (without a stored target its row is the first) - the newest row then names the follow-up's device and
the note shows with it.
A follow-up 30 minutes or more after the end is placed by the scheduler as before and writes
no `task.moved`; the end's row to the stored target stays.
The note therefore stays with the new main session only
while it runs on the newest row's `to_device`; on another device, also back on the source, it is not shown, since the
task did not move there.
The error catalog has `device_short` ("Ended for a move to a device with room"; session end reason, operation
error code); it does not claim that a move happened, since a release may end without one.

### 5.1c Model switch line (task page, KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §5)

Below the resume notice the task page shows the newest switch of the model access of one of its sessions (audit row
`session.model_switched`, served by the hub as `model_switch` of `GET /v1/tasks/{task}`): "Model switched:
own subscription → DFX access over OpenRouter (model) · used up until 14:05" (cause `exhausted` with or without
the time, `unusable`, `released`; the owner's own subscription is named "own subscription" / "eigenes Abo", the operator's pool "organization's subscription" / "Abo der Organisation"; no customer text says "operator" / "Betreiber").
A session the platform continued after its access was renewed (cause `renewed`, HOT-26, ADR-092 §5) shows the quiet line "Access renewed – continuing (own subscription)" / "Zugang erneuert – weiter (eigenes Abo)" instead;
a session that waits because no subscription covers its model (cause `model_unavailable`, ADR-081 §4 point 8) shows "Waiting: no subscription with access to <model> free" / "Wartet: kein Abo mit Zugang zu <Modell> frei".
It is read when the page opens, when the task or its main session changes state and
after a reconnect; without a switch, or when the task cannot be read, nothing is shown.

Beside it the task page shows the hold of the urgency rule ([ADR-1148](../adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) §7; `urgency_hold` of `GET /v1/tasks/{task}`, read at the same moments, on a change of the task's urgency or record and on a `session` frame of its main session) in one line (`ui/screens/task/UrgencyHoldLine.tsx`, catalog `model`, keys `urgency.hold*`):
"Paused by its urgency “Normal”: the organization's free Claude subscription quota is 4.5% (as of 14:05); the threshold of this urgency is 6%." /
"Pausiert wegen der Dringlichkeit „Normal“: Das freie Claude-Abo-Kontingent der Organisation liegt bei 4,5 % (Stand 14:05); die Schwelle dieser Dringlichkeit ist 6 %."
A second sentence follows on the same line: "It continues by itself." / "Die Aufgabe geht von selbst weiter."
Behind the (i) beside the line stands the rule: "The task continues once the figure is at 6% or above and the pause has lasted at least 15 minutes.
A higher urgency lifts the pause at once when the figure reaches its threshold; “Urgent” always does." /
"Die Aufgabe geht weiter, sobald der Wert bei 6 % oder darüber liegt und die Pause mindestens 15 Minuten gedauert hat.
Eine höhere Dringlichkeit hebt die Pause sofort auf, wenn der Wert ihre Schwelle erreicht; „Dringend“ immer."
The hub sends that `session` frame with every hold that begins or ends: it is the moment for a hold the attention record does not show, under an open question (shown above the hold before and after) or for a session held while idle (it stays `suspended`); as the frame's row and newest transition stay the same, the store counts the frames per session (`sessionFrames`).
The urgency is the word of the ticket field, the figure is the hub's `figure.free_percent` with the time of `figure.measured_at`, and the threshold is the hub's, each formatted by locale.
The hub's urgency and threshold are the task's current ones, the threshold that decides the release, also after the urgency was lowered or raised during the hold; the line never says that the figure is below the threshold, because a hold stands for its minimum time also at the threshold or above.
"At once" is the raise itself: the hub ends the hold when the person raises the urgency to one whose threshold the figure reaches at that moment (ADR-1148 §3 point 3); a figure that reaches the threshold only later ends the hold after its minimum time, and a lowering never ends it.
The words of the quota follow the variant of the hold and name the provider of the subscriptions it counts: "free Claude subscription quota" / "freie Claude-Abo-Kontingent" for `general`, "free ChatGPT subscription quota" / "freie ChatGPT-Abo-Kontingent" for `openai`, and "free Fable quota" / "freie Fable-Kontingent" for `fable` (`urgency.quota.<variant>`).
Without a figure the first sentence reads "Paused by its urgency “Normal”: the organization's free Claude subscription quota is not measured right now; the threshold of this urgency is 6%." / "Pausiert wegen der Dringlichkeit „Normal“: Das freie Claude-Abo-Kontingent der Organisation ist gerade nicht gemessen; die Schwelle dieser Dringlichkeit ist 6 %."
Without a hold, and while the switch `urgency_quota_pause` (`src/agent_hub/features.json`) is off and the field is absent, nothing is shown.
Besides the moments of the model switch's line, the line reads the task again when the task's urgency changes (the live `task` frame: a raise that leaves the hold standing changes its threshold, not a state) and when its attention record changes (the live `attention` frame: a hold that ends, also of a session held while idle).
There is no timer, and a failed read keeps what is shown.

### 5.1d Monitors (`/monitors`, `/monitors/all`, [ADR-940](../adr/940-monitor-mode.md) §8)

The page "Monitors" shows the monitors of the tasks the user reads (`ui/screens/monitors/`, a calm page of §12.3c,
ADR-796), all from `GET /v1/monitors`: at most 100 monitors, newest change first, with the hub's `total`, its number
per state (`by_state`) and `truncated`, figures and items from one snapshot of the hub.
The hub also answers page by page (`before`, `limit`) and for one state (`state`, 03-api.md §4.15); this page does not
use that yet.
The client computes no figure
of its own (rule E-58): it shows the hub's figures, and the open hits as the number of digests the hub answers (the
complete set of the last report, at most 50); an answer without the figures is read as `unavailable`.
A failed read is
"The monitor could not be loaded: <reason>" with "Try again".

- **Landing** (`/monitors`): six figures, "All" and one per state (Running, Degraded, Silent, Paused, Off), each the
  hub's number; the ten most recently changed monitors as rows (`MonitorRow`: the task's number and title as the link
  to the task, the state word with its reason, the interval, the last run, the open hits); "Show all {total}" with the
  hub's total leads to the full list.
  Without a monitor: "No task you can read has a monitor."
- **Full list** (`/monitors/all`, `FullListPage`): the hub's items with the search (task title or number, state word),
  the order (the hub's "Newest change first", or "By state") and the filter by state; when the hub says `truncated`
  the cut-note line "Showing the {shown} most recently changed of {total} monitors."
  The way back leads to `/monitors`.
- **Place.**
  The page is outside the navigation tree of §12.1: no category and no menu entry lead to it.
  It is reached
  from the link "All monitors" of a task's monitor block (§5.2b), the one place a monitor is shown with its values;
  the chip of the task list (§5.1) sits inside its row's link and links nowhere.
  A monitor belongs to its task, so the
  page is an overview below the tasks, not a top-level item; `one-place.test.tsx` lists both routes among the pages
  outside the main navigation, each with how it is reached.
- The page reads the list when it opens, on "Try again" and after every reconnect or resync of the live channel
  (`useLiveReload`); nothing is kept across loads.

### 5.1e Task at a glance (`/o/:org/t/:task/pulls`, TASK-GLANCE)

While the hub answers `GET /v1/tasks/{task}/glance` (feature switch `task_glance`, contracts/changes/TASK-GLANCE.md), the task page shows the task at a glance on every tab but "Claude Code" (`ui/screens/task/glance/`), each part in its place of the DFX Work design (§12.3a; the prototype's task page, the owner's order of 2026-12-18):

- **What the task is:** the design's head (§5.2b): the title, below it the task's number, its workgroup and the glance's pull requests as links to the tab "Pull requests" ("no pull request" when it has none), on the right the state ring and the task menu; who started it and when are the card "Activity".
- **Whether it needs a decision:** a waiting question or approval stands right below the head, before the tabs, with the controls of the situation view (§4.0, `Actions`) for writers; readers see the question and whom it waits for.
- **What it does now:** the hub's state line of §4.0 in the card "Agent", the last step as a link to its operation in the card "Activity" of the tab "Details".
- **Its figures:** the runtime and the cost so far (the total of its charges as a link to the tab Costs) in the card "Activity", the model in the card "Agent" (§5.2b), and the subagents at work beside the main session in the card "Agent".
- **Its pull requests:** the tab "Pull requests" is the one table of the task's pull requests (§5.6, the prototype's single table, state as ring and word); while the task has some, "Where each change is" below the table leads to their cards on the full list `/o/:org/t/:task/pulls` (§12.3c C4).

A card shows the identity of the pull request as its row on the tab "Pull requests" renders it (`PullName`: `owner/name#n` as the link to GitHub, and its title).
Beside it the card shows the state of the pull request (draft, open, merged, closed), below it its author and branches, Review 1 and Review 2 on the current head, the CI and, for an open pull request, whether it merges without a conflict and whether the hub counts it ready to merge.
Where the hub's stored decision holds a pull request that is clean otherwise, the card says "Not ready to merge" with the condition and what the hub found instead (`merge_hold`, `ui/merges/MergeHoldLine.tsx`, `glance.pull.hold`).
A merged pull request shows the branches of its repository's release flow as a stepper: whether each contains the change, since when and how the hub knows it, the release pull request, the hub's reason in words for an unknown stage, and when the hub last checked a stage not reached.
A reverted pull request names the pull request that took it back.
The cards stand on their own page, so the rows of the tab keep their state word and conflict state; the tab stays the one place of the task's review verdict, the actions, the migration check and the responsible person.
The task's agent, its placement, the agent combination, the GitHub identity, the profile and the working modes are the card "Agent" (§5.2b); "Analysis" is a word of the head's sub-line; the task menu stays in the head.
What each working mode does that a person can switch on there stands behind the i symbol beside the choice (§12.3c, C15).
Every value is the hub's answer; the client derives no state of its own.
The page reads the glance when it opens, shortly after every task or attention frame of the task, after every reconnect and every 60 seconds while the page is visible.
A later read that fails keeps the last answer and says so below the head with "Try again".
Without a glance (the switch off, an older hub, a first read that failed) the page is the one of §2.4 and §5: the head's sub-line names the pull requests the page holds.

The full list `/o/:org/t/:task/pulls` (`GlancePullsScreen.tsx`) shows every pull request the hub answered as the same cards, newest first and at most 100, with "The newest 100 of n are shown" when the task has more.
It is a sub-page in the shared shell of §12.3c: the way back to the task, a search over repository, number, title and branches, and the order newest or oldest first, each in the address.
It reads the task first when a link opens it directly, and the glance as the task page reads it.
While the hub has no glance it says that the overview is not available.

### 5.2a Claude Code (`/o/:org/t/:task?tab=terminal`, [E-43](../KONZEPT.md#e-43), [ADR-105](../adr/105-claude-code-view-as-task-default.md))

The second tab of the task page since the owner's decision of 2026-12-02 ("wenn ich sage gib mir den link zum task dann
will ich den task, nicht claude code"; ADR-105 addendum): a person chooses it, and the client opens it after the home
composer (WEB-04), an analysis or the hosted orchestrator started an agent.
The plain link of a task opens Details
(§5.2b).
The tab exists for every agent program that runs in a terminal, so for the first and the second alike (`terminalTab` of
`core/tasks/combination.ts`), and bears the name of the program the task runs; so do its header, its start line and the
link of the orchestrator's page.
Only a task of the third program has no such tab and opens the chat.
The client reads the program from the task row (`agent_program`, which the hub sends for every task, 03-api.md §4.6.8; `programOf`) and assumes none: for a row of an older hub without it the program of the task's `combination` counts, and a task with neither has the tab under the neutral name "Agent program" and no program's logo.

The full Claude Code session as text ([E-46](../KONZEPT.md#e-46); ADR-105 addendum of 2026-12-01, the owner's words
"ich will das volle claude code, aber in text").
There is no terminal, no recorded screen and no terminal emulator: the
tab renders the task's text log, the same timeline as the chat (§5.2, `core/chat/timeline.ts` `selectTimeline`), in
the look of Claude Code started locally.

- **In the page frame, full screen on request** (changed 2026-12-12, pull request #1014, a fix of the owner's report:
  before, the page was always fixed over the whole window): the page (`data-layout="terminal"`, `data-frame="framed"`)
  stands in the app's frame like every other tab – the app's header and navigation stay – and fills the height left
  below its top and above the bottom navigation or on-screen keyboard (`useFillHeight`, at least 320 px), so the
  protocol scrolls in its own box and the input stays docked at its bottom; the page never grows with the protocol.
  One
  slim dark bar ("← Tasks", the title, the tabs, "Full screen" / "Vollbild"), below it the text protocol
  (`task.terminal.protocol`, class `claude-protocol`), real selectable and searchable text, newest at the bottom,
  earlier pages on demand.
  Only the page is dark: it carries `theme-base`, and the frame around it keeps the person's
  theme.
  "Full screen" lays the page over the whole window (`fixed inset-0`, `data-frame="full"`); while it is there no
  theme is applied to the document (`OwnLook`, §12.3a).
  "Exit full screen" / "Vollbild verlassen" or Esc brings it back
  into the frame; in full screen Esc only leaves full screen (it is caught before the input's Esc), and a second Esc in
  the frame interrupts the turn.
  The page "Orchestrator" shows the orchestrator's task on this tab at its own address `/orchestrator`, so the same holds
  there.
  Only "← Tasks" differs there: it leads to the start page of the selected organization, never into the private one.
- **At the newest line** (pull request #1014): the protocol opens at its newest line and stays there while lines
  arrive (new events, a folded run opened, a size change; `useFollowEnd`).
  Scrolled away from the end (more than 24 px)
  it stays where the person left it and shows "↓ Jump to the latest item" / "↓ Zum neuesten Eintrag springen" over its
  lower edge (`task.terminal.newest`): it shows the rows the list window holds back, scrolls to the end and follows
  again, and the newest line takes the focus (the control goes away; without scrolling, as the list's own jump does).
  While it is away, the first line that begins in view stays in its place: a further page and lines that begin above the
  view and that the browser draws only later at their real height move none of the lines from there on.
  Where no line begins in view, the line that fills it stays.
  When the line that begins above the view and reaches into it changes itself (the person opens a part of it, or its
  text grows), that line stays instead until the next scroll, so what is opened comes in below the control.
  The browser's own scroll anchoring is off there (`overflow-anchor: none`; Safari before 27 has none), so
  the client alone holds the lines, the same way in every browser: the windowed list's `ScrollKeeper` holds the first line in view
  when the rows change (not the session's header above it, below which the older lines come in; KOR-35 point 3,
  changed by the same pull request), and `useFollowEnd` notes the first line that begins in view and its place on every
  scroll and scrolls it back when the content changes or changes its size.
  While a row above the loaded lines is still in view (the header of a main session, a stop or a failure of a session),
  older lines can come in between two lines in view: then both hold the first line below the older ones.
  The same holds below a focused row that the list's window left, and when older calls join the first run of tool calls
  or file changes: the run is then a new row in the place of the old one, and the first line below it stays.
  A new row has an estimated height until the browser draws it: the list goes on holding that line until the new rows
  have their real height, unless the person scrolls or opens something meanwhile.
  What comes in below a loaded line that stays (an answer above a prompt written during its turn, the line of a finished
  turn) is no older line: the loaded line above it stays, also when a line below it was just being held.
  In full screen the status line says "esc to exit full screen" /
  "esc beendet Vollbild" instead of "esc to interrupt".
  It follows a new main session after a resume or failover and
  grows live with the events of the stream.
- **Drawn as Claude Code draws a conversation** (ADR-105 addendum of 2026-12-02; reference: Claude Code 2.1.330, the
  version of `images/versions.json` when the look was taken; not compared again with a later pin): the colours of its dark theme, its symbols and a terminal font
  (`ui/task-tabs/terminal/theme.ts`), columns in `ch`, one blank line between items; no bubbles, boxes, badges or panels.
  The timeline's items have renderers of their own (`ui/claude-items/<kind>.tsx`, registry `claudeItems`,
  `Timeline look="claude"`):
  - each main session's start: Claude Code's header – its logo, "Claude Code v<agent_version>", the model and its access,
    the working directory (`countdown`);
    a session of another agent program has the same rows with that program's name and its own logo (`parts/Logo.tsx`, one for every program of the registry of the subscriptions);
  - a prompt: `❯ text` on the prompt bar (`prompt`, `session.input`); a waiting prompt is drawn below the conversation
    as Claude Code's queued message (`❯ text` dimmed, `⎿ Queued · <sender> · <state>` with "Withdraw", and the hub's
    `undelivered` mark of section 5.2 as a line below in the warning colour), and in the conversation once it was
    delivered;
  - an answer: `●` and its Markdown in Claude Code's manner;
  - a run of reading, searching, shell and MCP calls and hook decisions of one session: one dim line "Read 1 file,
    searched for 2 patterns, called platform 2 times · 1 failed" (`tool-group`, `core/chat/claude.ts` `groupTools`), the
    denials below it (`⎿ 1 action not run · permission denied`, `│ Reason: PreToolUse:Grep hook error: …`) and
    "Interrupted · What should Claude do instead?" for a call without result; a click opens the calls, each
    `● Name(args)` (green, red when it failed) with `⎿` and its result ("Read 2 lines", "12 lines of output" - an event
    keeps a result's line count, not its text, since the owner's decision of 2026-12-12 -, "Error: …" in red; an event
    stored before shows its stored text, as the database holds it: "Found 1 file" or the output folded after three
    lines into "… +N lines (ctrl+o to expand)");
    every other tool call (`Agent`/`Task`, `TodoWrite`, `WebFetch`, …) is such a `● Name(args)` of its own;
  - a file change: `● Update(path)` with `⎿ Updated path`, a written file `● Write(path)` with `⎿ Wrote path`, a
    deleted one `● Delete(path)` with `⎿ Deleted path`; a new event carries no patch (ADR-025 addendum of 2026-12-12),
    so it gets no diff rows.
    The frontend shows what the database holds: an event stored before that holds a patch is
    drawn as Claude Code draws it, `⎿ Added 1 line, removed 1 line` and the numbered diff on Claude Code's red and
    green, a new file `⎿ Wrote 3 lines to path`, folded after 50 rows (10 for a new file); runs of file changes
    `● Update(N files)`.
    The
    successful edit tool call of a file change is not drawn as well (`withoutFileCalls`; the guest journals it as
    `session.tool` and as `session.file`); one without a file item of the same session (a path outside the workspace)
    stays a `● Update(path)` without result lines;
  - the end of a turn: `✻ Worked for 12s · done 21:22` (`turn`, `core/chat/claude.ts` `turns`), after the session's last
    own work in the turn (answers, tool calls, hook decisions, file changes) and measured from the prompt to its end;
    platform events that come later and a platform subagent's work, which runs on as a session of its own, do not count.
    A prompt that stands between two answers of the same turn of
    Claude Code (`session.output` `turn`) was written during that turn and is drawn, once delivered, right after the
    turn's last answer (`deliveredOrder`); its turn counts from the end of the one it waited for.
    Every other prompt
    stays where it was written (one written before a turn's first answer splits that turn's line); a withdrawn prompt
    starts no turn; a tool call after a turn's last answer counts to the next turn;
  - a subagent's items indented by two columns per level of the session tree;
  - the platform's own items in the forms Claude Code gives its own: an operation, a work VM job, a test run, a browser
    session, a dedicated Mac as a tool call (`● Type(subject)` and `⎿` lines, the bullet coloured by the outcome), the
    end of an operation as `● … finished: Done`, a session failure and a guest error as `●` and the text in Claude Code's
    red or warning colour (the cause of a failed start, as the chat's status row gives it, a red `⎿` line below), work VM states and session transitions as dim `✻` lines, the waiting card and the model access
    card as a `●` notice in the warning colour with their controls.
    Controls and boxes reused from the chat (the
    connect controls, the log of a job or test run) are drawn as lines inside the tab (`CLAUDE_LINES`): no frame, no
    fill, no rounding, a control in Claude Code's permission blue.
- **Detailed transcript:** Ctrl+O switches it on and off, as in Claude Code, and so does a click on "ctrl+o to
  expand" in the status line (`claude.status.expand`; a touch screen has no Ctrl+O): every tool call and hook
  decision expanded (`chat.hook` with `data-decision`; the chat shows only `deny`), and above each prompt, answer and platform item a
  right-aligned dim line with its time (with milliseconds) and who wrote it – the author of a prompt, the model of an
  answer, the subagent.
  The status line says so ("Showing detailed transcript · ctrl+o to toggle") and switches back on
  a click.
  The tab Chat keeps the times and authors on every item.
- **One input:** `ClaudeInput` docked at the bottom (`terminal.input`).
  Enter sends the same signed `prompt` as the
  chat; Shift+Enter and Alt+Enter start a line; Enter while an IME composes is the IME's; Esc anywhere interrupts the
  turn (`interrupt`).
  A refused send or control and "offline" are lines above the input (`⎿ …`, failures as alert).
  Below it the status line (`claude.status`): the permission mode the platform runs Claude Code in ("⏵⏵ don't ask on")
  and "esc to interrupt" while the session works, for writers; "ctrl+o to expand" for
  everyone.
  The spinner's time counts from the start of the running turn (`turnSince`: a waiting or withdrawn prompt
  does not restart it).
  The lines between the conversation and the input (start, spinner, model access, queued
  messages) take at most 40 % of the height and scroll on their own (`claude.above-input`), a labelled region a
  keyboard reaches, so it scrolls also without a control in it; as a focusable element it is at least 44 pixels high
  (section 12), so while it holds only the spinner line the input stands 4 pixels lower than on Claude Code's line
  grid (ADR-105 addendum, "Still different").
- **Start and work:** above the input, where Claude Code has its spinner: until the main session works, and after its
  start failed, the start as lines (`terminal.start`: ✻ countdown or current step with elapsed time, the waiting reason
  with its action, the steps; the catalog error and "Retry" for writers); while it works `✻ Working… (12s)`
  (`claude.spinner`).
- Readers see the protocol, no input, a quiet "You have read access" and the status line with "ctrl+o to expand".

**Local sessions ([E-47](../KONZEPT.md#e-47), removed by [ADR-484](../adr/484-cloud-task-window.md)).**
The web has no
input of its own for a local session any more: an ended local session shows its text protocol like every other
session (a stored `session.input` reads as a prompt, a stored `session.status` that was not taken over reads as its
failure reason), and writers have the prompt input, whose prompt starts the task on the platform.
The reasons
`local_session_removed`, `local_unreachable` and `access_order_missing` (ADR-818 §7: the device got no access order for
the session) are said in words from the error catalog.

### 5.2b Details (`/o/:org/t/:task`, default and first tab, also `?tab=details`)

The task itself as a ticket: everything the platform knows about the task as an object, not its terminal, chat or
sessions (`ui/task-tabs/details/`).
Since the owner's decision of 2026-12-02 ("nein, ich will dass es der default der
plattform so macht"; ADR-105 addendum, KONZEPT E-43) it is the first tab and opens for the plain link of a task – a
link without `tab` or with an unknown one, wherever it comes from: the app's own links and the push notification give
the plain link, a link pasted from outside resolves the same, and a commit status that is not one of a check - the
error of a CI definition that does not fit, or every status while the runner takes no CI reports - gives the link its
CI configuration names (its documented example is now the plain task link `/o/<org id>/t/{task_id}`, which opens
"Details"; the old example `/tasks/{task_id}` was no route of the client, ADR-105 addendum); the statuses of a head's
checks link to its CI page instead (§5.6a "One head");
the UI health report names it `task.details`.
"Claude Code" (§5.2a) and Chat follow it.
The task list links here
(a row of §5.1 and §5.1a opens `?tab=details`); every link with a `tab` keeps opening that tab.

- **Activity** (`task.details.summary`): created by (the signed author, KOR-04) and when, the last change (the hub's
  `last_change_at`: the later of the last activity and the last state change; "–" from an older hub), the runtime of
  the task (KOR-40), with the task at a glance (§5.1e) its last step as a link to its operation, and the total of the
  task's charges as a link to the tab Costs (`GET /v1/tasks/{task}/charges`, read again when the task changes its state
  and after a reconnect; left out when the hub refuses it with `forbidden` or `not_found`; any other failure is the
  Costs tab's alert with "Reload").
  The number, the title and the workgroup are the page's head, the agent's state is the card "Agent".
- **Consumption** (`task.details.consumption`, [ADR-477](../adr/477-what-every-task-has-consumed.md)): what the task
  has consumed at one glance, as the design's figure - its tokens ("174,312 tokens") as a link to the tab Consumption,
  below it quiet and monospace the CPU core time, the memory peak ("not measured" for what was never measured) and
  the number of its sessions; the USD equivalent and the comparison value are the tab's
  (§5.2c; `GET /v1/tasks/{task}/consumption`, read as the tab reads it; left out when the hub refuses it with
  `forbidden` or `not_found`, any other failure an alert with "Reload").
- **Fields**: the ticket fields panel of E-41 as the card "About this task" of the design: the description ("No
  description yet." while it has none), then the facts grid - Number, Workgroup, Person, GitHub organisation,
  repository, Topic, Urgency and Ticket status - with "Edit" and the status as a select for writers – the same form and
  requests (`TaskFields`); readers see the status as its word and no "Edit".
  On this tab the panel is not repeated below the page header.
- **Task menu** (the head's three dots, writers only): "Edit fields" and "Add label" open the form of the card "About this
  task" and the dialog "Labels" on this tab (`?open=fields`, `?open=labels`, which the tab forgets once it opened them),
  "Link a pull request" opens the tab "Pull requests" with its form, and "Close task" while the hub offers it.
- **To-dos** (`task.details.todos`, [pull request records](../pull-request-records.md) "The to-do list of a task"; only
  while the hub has the switch `task_todos` on, off nothing is rendered or read): the card "To-dos" in the side column
  with the task's list (`ui/records/TodoList.tsx`), read from `GET /v1/tasks/{task}/todos` at every visit, by position,
  each to-do with its text, its origin (a pull request the hub names without its repository by its number, without a
  link), its state in words, for a done one the pull request that did it, and when it changed.
  The answer is `{todos, next_after, open_todos, total}` ([03-api](03-api.md), the to-dos of a task); the summary shows the
  hub's `open_todos`, from the list and from every write's answer, never a count of the loaded rows.
  The text is read from the workgroup's events (`kinds=task.todo,operation.params&task=…`) into the event reader and
  opened there, only from the writer that created the to-do: a person's to-do the event `task.todo` whose `ref` is the
  to-do and whose author is its `created_by`, a to-do of a session the `operation.params` of the `task.todo_add` of its
  `session_id`, whose operation is the to-do; of that writer's events the earliest counts, and when they carry
  different words the to-do has none; one that is not found or does not open reads "This to-do cannot be opened
  here.".
  A to-do of origin `order` is read only from the event its creation stored, the `text_event_id` of its row (added to the answer by DFXswiss/agent#2412): a `task.todo` whose `ref` is the to-do and whose author is its `created_by` (the person, or the person's agent with its own identity).
  When that event does not open, or the row names no `text_event_id`, the to-do has no text; a later event of the same author never takes its place.
  A session's to-do is named by its operation and an order's by its event, so the event found is its text; a person's
  to-do names no event, so its text opens only after the walk over the task's events reached their start (bounded; at
  the bound or on a failure it stays unopened).
  The card is the compact overview of the list (calm pages C3): the first ten (`limit=10`), then "Show all {n}"
  (`todos.overview.show-all`) with the hub's `total` to the task's full list.
  The full list is the sub-page `/o/:org/t/:task/todos` (`ui/screens/task/todos/TodosScreen.tsx`, calm pages C4), a route
  of the switch `task_todos` (`TODOS_ROUTE`; off, the address is the not-found page): the shared sub-page shell with the
  list `task.todos`, the way back to the task, the search over the opened texts, origins and states (`#q=`), the orders
  "In the order of the list", "Open first" and "Newest change first" (`?sort=`), and the windowed list, which while scrolling
  hands the answer's `next_after` back as `after`.
  Above its list stand the hub's count of open to-dos, the add form of a writer and a further page whose read failed,
  with "Read again"; a failed first read is said instead of the list.
  Each row says the to-do with the cells of the card and the same actions.
  The task's list is the canonical view of the to-dos; the page of a pull request presents the same compact list of each
  task that links it with the to-dos that pull request left marked (§5.6b), and both lead to the one full list.
  There the list stands folded behind its count of open to-dos (`todos.folded`) and opens on request, because that page holds the lists of up to ten tasks and keeps the height of C2.
  The pages and the writes are held together (`ui/records/useTodoPages.ts`): every write counts up a generation, and a
  page read that a write ended during is read again before it is applied, so neither the count nor a to-do the write
  added is lost, whichever ends first.
  The volume gate measures the route and the list on the small task (`e2e/volume/task-watchers.spec.ts`), whose data set
  holds 120 to-dos with their sealed texts (`todos` of `scripts/hub_test_volume.py`), on the test hub, which runs with
  every feature on (`scripts/hub_test_server.py`).
  A writer of the task's workgroup adds a to-do: its text sealed here under the workgroup's key as the event
  `task.todo` with `ref` = a new ID and stored through the event route (`POST /v1/events`) first, then `POST
  /v1/tasks/{task}/todos {todo_id}` with that ID.
  It marks an open one done with a pull request it names, whose head is read from the hub (`POST
  …/todos/{todo}/done {repo, number, head_sha}`), and drops an open one behind the confirmation of destructive changes
  (`POST …/todos/{todo}/drop {}`), and opens a done or dropped one again with "Reopen" after a confirmation (`POST
  …/todos/{todo}/reopen {}`, #2411; the only action of such a row); every write answers `{todo, open_todos}`; a reader
  sees the list without controls, and the hub decides every right again.
  A refusal names its reason in words (`409 conflict` with `todo_state` or `todo_exists`, `413 quota_exceeded` with
  `open_todos_limit`).
  Test IDs: `task.details.todos` (`.info`), `todos` (`data-task`, `data-status`), `todos.loading`, `todos.failed`, `todos.retry`,
  `todos.summary` (`data-open`), `todos.list`, `todos.row` (`data-todo`, `data-state`, `data-left`), `todos.text`,
  `todos.sealed`, `todos.left`, `todos.origin`, `todos.origin.pull`, `todos.origin.number`, `todos.state`,
  `todos.done_by`, `todos.at`, `todos.actions`,
  `todos.done`, `todos.drop`, `todos.overview` (`.show-all`, `.remainder`), `todos.add` (`.text`, `.submit`, `.error`),
  `todos.no_write`, `todos.done.dialog`, `todos.done.text`, `todos.done.pull`, `todos.done.info`, `todos.drop.dialog`,
  `todos.drop.question`, `todos.reopen`, `todos.reopen.dialog`, `todos.reopen.question`; on the sub-page `task.todos.page` (`.back`, `.title`, `.intro`, `.count`, `.sort`, `.rows`,
  `.none`, `.empty`, `.failed`, `.more-failed`, `.loading`, `.error`).
- **People** (tab `people`, `ui/task-tabs/participants/`): the people of the task as the hub answers them (`GET /v1/tasks/{task}/people`) - who created it, its person and who started its sessions - one row each with Name and Role.
  No sessions are counted per person (rule E-58); the consumption per person is the tab "Costs".
  The tab reads and shows the first ten, and "Show all {n}" with the hub's number leads to `/o/:org/t/:task/people`, every one, read 100 at a time while scrolling (§12.3c C3).
- **Model** (`task.model`, [ADR-641](../adr/641-choose-the-model-of-every-task.md) §§1, 3, 7): the model chosen for the
  task (`task_row.model_id`; when none is chosen the default entry of §4.1 - with `task_handling` on "Default"; the
  (i) beside the select names what it runs on, never a sentence under the card's value: for a to-do the organization's model of its handling, which its first agent takes, for a task whose agent has
  started the person's default, since a role model is stored only with a new task, a to-do's first agent or a change
  of the role, ADR-1012 §4; for a task pinned to another program the default model of that agent program), for the
  task's owner with its reason when no
  access offers it now (the words of §4.1); the model the task's main session runs on has its one place in the head
  of the conversation (rule E-61, ADR-642), not here - for a bound session (`session_row.binding`, ADR-791) the model
  it is bound to with its provider family ("Claude Opus 5.5 (Claude subscriptions and API keys)", "… (DFX access over OpenRouter)", the
  words `session show` uses; "default model" for a
  binding without a model), else the model it runs on (`core/sessions/binding.ts`), each by the hub's name for it (`model_label`).
  Labels come from `GET /v1/orgs/{org}/models`; a
  model the list does not name shows Claude Code's name of its ID ("Opus 4.8").
  Only the task's owner
  (`task_row.owner_id`) chooses it, as a writer of the workgroup on an open task, in the select "Model" of §4.1 that
  stands in the card "Agent", saved at once with
  `PUT /v1/tasks/{task}/model` (the default entry sends `null`): the list describes the caller's own accesses and
  default, and the task runs on its owner's accesses (the hub answers anyone else `403 forbidden`).
  A change applies to the task's next session, a session keeps the model it was started on until it ends (ADR-791);
  the card says no sentence about it.
  The line of the agent program, its provider and its access stands on the task for every program alike, also while `multi_agent` is off; only an older hub that names none shows no line (`TaskCombination`).
  A list that cannot be read is
  an alert with "Reload"; a refused change is an alert in the words of the error catalog.
  Everyone but the owner sees
  the value read-only, without a picker.
  Nowhere else on the page shows the task's model.
- **Custom fields and labels** ([ADR-455](../adr/455-jira-like-tickets.md) §2, §3; `TaskCustomFields`, inside the
  fields panel): the fields of the task's topic (sealed `topic.fields`), each with its value and "Edit" for writers – a
  new sealed `task.fields` with the full set of values and labels (`POST /v1/events`); integer (range), single and
  multiple choice, text, date, yes/no.
  An archived field shows only where the task holds a value; a value whose field
  or option is archived or that no longer fits the definition shows with a hint ("archived field", "archived option",
  "does not match the field's definition") and is kept; an option the definition does not name is shown as "Unknown
  option" in the editor, where it can be removed and is never chosen anew.
  The panel, its editors and dialogs belong
  to one task and topic: another task (a link followed) or a new topic starts them afresh.
  An archived field takes no new value; "Clear"
  (`task.custom.clear`) removes the one it holds.
  Every edit reads the task's own newest `task.fields` first
  (`GET /v1/scopes/{wg}/events?kinds=task.fields&task=`, newest first until one is found) and writes the full set over
  it, never over values it does not know.
  The panel itself shows that same read, never the bounded pull of the
  workgroup: "Loading …" (`task.custom.loading`) until it is done, the reason when it fails (`task.custom.failed`), and
  no edit of values or labels until the set is known ("Edit labels" starts from the labels read); when the newest one
  is locked (no key) the panel says "locked", shows no values, offers no edit and refuses a write.
  A unique text is
  checked before it is written: every task of
  the topic in the readable workgroups is listed (hub filter `topic`, every page to the end) and their `task.fields`
  opened; a value another task holds (trimmed, any case) is refused, and when the scan cannot read every task of the
  topic – a list or a `task.fields` page fails, or another task's newest set is locked – nothing is written ("could not
  be checked for uniqueness", also in "Capture task" and the table; a task "Capture task" captured already, whose values
  are saved again, is no holder of its own value).
  Opening the page scans nothing: a value two tasks
  hold already shows "not unique" from the tasks of the topic the browser holds (`selectNotUnique`); "Check
  uniqueness" (`task.custom.check`) scans the whole topic on request and says "not unique", "No other task of the topic
  holds this value." or that not every task could be read (`task.custom.checked`).
  Values of
  fields the current topic does not define stay under "Fields of another topic".
  The task page shows ten lines in all, those of the topic first; with more, "Show all custom fields" leads to the list page `/o/:org/t/:task/fields` (`CustomFieldsScreen.tsx`, the windowed list `task.custom-fields`) with a search over names and values, where a writer edits as on the task page.
  The link names no number: the values are sealed, so the hub cannot count them.
  "Fields of this topic" opens the
  definitions (any member): add a field (name, type), rename, set the range, mark a text unique, add, rename and
  archive options (two options of a field never share a label, in any case), archive or restore a field; the type of a
  stored field is fixed (only a new, unsaved field offers the
  choice), no stored field and no stored option is left out (an option is archived, never removed); "Save fields"
  writes the full set: the dialog's change from the definitions it started from, applied by field and option ID to the
  newest ones read on save (`mergeDefs`) – a field, option or property someone else saved meanwhile stays.
  Labels of
  the organization (sealed `label.profile`) as chips, "Edit labels" for writers (at most 20; only the labels added and
  removed are applied to the task's fresh set; a refusal names its cause: more than 20 labels, a stored text value of
  several lines or over 500 characters, or a set the hub refused), "Manage labels" (create, rename, color, archive;
  a change takes only the name, color or archive mark the user changed over the label's newest version; a name another
  label has already, in any case, is refused, and a new name is refused unchecked, never checked on part of the labels,
  when the read of every label of the organization stopped before the start: `names_unchecked`);
  the labels of both are a searchable list of at most ten at a time.
  The fields of a topic and the options of a field are such a list, new ones first while there are more; the search finds an entry by the name it had when the dialog opened, so nothing leaves the list while it is renamed.
  "Fields of this topic" and "Manage labels" are the
  modal dialog of the screens (the responsive sheet with its focus trap; Escape closes it, not while the fields are
  being saved).
  Newest definitions or a newest set of a task this client cannot read completely (a field of a type it
  does not know, a malformed option, value or label) are treated as locked and never written over.
  They first
  read the newest `topic.fields` / `label.profile` of what they change from the hub (newest first until each `ref` is
  met or the start is reached; "Reading the newest version …" and no change meanwhile; a failed read is "The newest version could not be
  read: …", never a failed save), and
  every write reads it again and builds on it.
  A change of a topic's fields, a label or a view whose newest event this
  browser cannot open is refused, as by the agent tool (`definitions_locked`, `label_locked`, `view_locked`: "Its
  newest version is sealed with a key this browser does not hold …").
  A hub that refuses one of the kinds
  `topic.fields`, `task.fields`, `label.profile`, `view.profile` with `kind_not_allowed` does not support it yet: the
  screens say "The hub does not support this yet."
  (`ticketing_unsupported`).
- **Links** (ADR-455 §4, `TaskLinks`): `GET /v1/tasks/{task}/links`, both directions ("blocks", "is blocked by",
  "relates to", "duplicates", "is duplicated by"), newest first: the first ten, and "Show all {n}" leads to
  their list page `/o/:org/t/:task/links` (`LinksScreen.tsx`, §12.3c C3; at most 1000, the hub's bound per task, read in pages of 100 with the hub's cursor in the windowed list `task.links`), with the other task's number and title (a
  linked task not loaded is read with `GET /v1/tasks/{task}` when its link is shown, at most 8 at a time; on the list page a search and the order by name read those of every loaded link,
  and a link whose task could not be read just now stays in the search, with the failure and "Read again" above the list;
  the title pages of the workgroups are read on for them, at most ten at a time, while a title is missing and the reads get further back, else that counts as such a failure); "Remove"
  for writers (`DELETE /v1/tasks/{task}/links/{link}`; "Removing …" while it runs, every "Remove" waits meanwhile; the
  links are read again after it, also after a refusal – the link may be gone already);
  "Add link": the kind and a
  task picked by number or by title among the task lists of the readable workgroups – also one not loaded yet: the
  bounded search of §5.1a reads further pages until the number's task or a page of title matches is found (at most
  `SCAN_PAGES` pages at once, then one page after each pause of a second, with "Searched the N most recent tasks.") –,
  `POST /v1/tasks/{task}/links` on this task (the inverse kinds "is blocked by" and "is duplicated by" with
  `direction: in`).
  A hub without the routes (404) shows "The hub does not support links between tasks yet."
  The hub's
  `409 conflict` (the pair is linked so already; a "relates to" link counts in both directions, so its reverse pair is
  the same link) is not retried: the links are read again so the existing one shows (the link's own text); `409
  id_conflict` (the link ID is another link's) makes the next attempt a new link with a new ID; `413 quota_exceeded`
  with `detail.quota.scope` `task` (at most 1000 links per task) reads as such.
- **Pull requests**: the head's sub-line names them by number as links to the tab "Pull requests" (§5.6), the one place
  of the task's linked pull requests on its page ([ADR-642](../adr/642-every-view-in-one-place.md)); this tab has no
  way of its own to them.
- **Monitor** (`TaskMonitor`, [ADR-940](../adr/940-monitor-mode.md) §8): the task's monitor from
  `GET /v1/tasks/{task}/monitor` - the state word with its reason ("paused by a person", "too many wake-ups within one
  hour", "daily cost cap reached", "the check failed", "the check ran out of time") and since when, the interval, the
  check version ("not published yet" before the first), the last run with its outcome (ordered, ok, failed, timed
  out), the last success, the last hit ("never" for each that did not happen), the open hits, the wakes of the last
  hour against their limit ("1 of at most 6") and the cost of the UTC day against its cap.
  "Pause" / "Resume"
  (`PUT /v1/tasks/{task}/monitor` with `paused`) for writers of the workgroup while the monitor is not `off` - never for
  a closed task, whose monitor the hub names `off`, nor once the mode is off; a refusal is shown in its words
  (`forbidden`: "You do not have the right to pause or resume this monitor.").
  The block reads the monitor again when
  the task changes its state or the task row names another `monitor_state` (the frame of a pause at a cap), so it never
  offers a stale "Pause"; a failed read is an alert with "Try again", never the older answer.
  The link "All monitors"
  leads to the page "Monitors" (§5.1d).
  The block is left out when the hub answers `404` (a task that never had the
  mode).
- While the workgroup's key is missing (ADR-058 §2) the "being unlocked" line stands above the tab instead of replacing
  it: the metadata stays visible; the title shows as loading and the panel's sealed fields (description, GitHub
  organisation, repository) as "–" (one status line, not two).
- Phone: one column, long values wrap; the tab never scrolls sideways at 375 px.
- From 1100 px of content the tab has the two columns of the DFX Work design (§12.3a), one column below, the cards right after the head and the tabs: on the left the card "About this task" (the fields panel) and the card "Activity" (the facts of the task); on the right the card "Agent", the card "Labels" and the milestones.
- The card "Agent" holds the task's main agent with "Rename" (§4.0a, without its handle: the number is the head's), the hub's state line of §4.0 (`task.state`), where its main session runs and the agent combination (ADR-1027) with the card of a session that waits for or failed with `combination_unavailable`;
  below the state line, for an open task no agent works on, the record's `since` (`task.details.agent.since`: the beginning of the reason it names), since when nothing of it has run where that is earlier (`task.details.agent.stands`, the record's `stands_since`) and what the hub does next (`task.details.agent.next`, `hub_next`, ADR-4783);
  while `hub_next` is `unknown` (a silent device) that second line says since when no work is known and that it is unknown whether anything runs, never "Nothing has run" and never "Running for";
  while it is `nothing`, the (i) beside the last line (`task.details.agent.next.info`) says when the hub closes the task;
  the model, the handling, the main session as a link with its short ID, its state and the subagents at work, the monitor, the GitHub account (ADR-078), the rights profile (ADR-094) and the working modes (ADR-098, quiet rows, no chips), each a part of the one card with its title and its own actions.
  What the GitHub account means (a company account, a private organization) stands behind the (i) of its title, never in a sentence below it; why an analysis task keeps its profile is a state and stands below it.
- The card "Labels" shows the first ten of the task's labels with their count ("No labels yet." without one); with more, "Show all", without a number since the labels are sealed, leads to the list page `/o/:org/t/:task/labels` (`LabelsScreen.tsx`, the windowed list `task.labels`) with a search over the names;
  "Add label" opens the dialog of the design: the task's labels, each with "Remove", the organization's other labels, each with "Add" (a search narrows them beyond 20), and "Save" and "Cancel";
  creating, renaming and archiving labels is the organization's own list, "Manage labels" in the foot of that dialog and on the task list, never the form of the dialog.
- The fields of the task stand on this tab only: the other tabs show their own content, as the design does (the owner's order of 2026-12-18), and every field is one click away, on this tab.
- The head is the title, below it one quiet line - the task's number, its workgroup, its pull requests (the first three as links to the tab "Pull requests", where the page holds them,
  the rest as one link "…" without a number, because the rest would be a number the client computes), "Analysis" for an analysis task and "Renamed by session" - and on the right the state of the task in the five words of the design with its ring and the task menu; nothing else.
  The notices of the task (§5.2) and a decision the task waits for (§5.1e) stand between the head and the tabs.
- While the hub has work management on, the tab is in two columns (§5.2e); this section describes it while the switch
  is off, as before.

**Search and order of the list pages of a task** (C4 of §12.3c; `useListSorts` of `ui/screens/task/work/sorts.ts`): each has a search over what its rows show and offers the hub's order first.

- Sessions, their charges and consumption, operations, history, links, the action record and the versions of a whiteboard entry: newest first or oldest first; the links by name as well.
- Linked pull requests and the runs of the platform's own checks: newest first or oldest first, both by the hub.
- The checks that wait for a device: the order of the queue alone, without a choice.
- Watchers, work logs and the runs of the rules: newest first or oldest first, both by the hub, or by name, of the person or of the rule, which only the client knows.
- The files of a run: newest first, oldest first or by path.
- The queue: the next one first or last.
- Custom fields, labels and people: the order of the task or by name.
- The charges per person: the highest amount first or by name.
- Another order than the hub's is one of the whole list: while it is chosen, the page reads the hub's further pages one after the other.
- The page of a whiteboard (`…/whiteboard`): newest first or oldest first, with a search over text and author.
  The notes stand in the oldest-first order only once every page of the board is read; until then they stay newest first and the page says that it reads them.
  An entry a person edits there stays in the page with its draft, whatever the search, the order and the scrolling show.

### 5.2e The tab Details in two columns (work management, WM-08; [ADR-906](../adr/906-work-management.md) §§1, 2, 10)

Only while the hub publishes the feature `work_management` (`useWorkOn`, ADR-906 §11).
Off, and for a hub from before
the switch, the task page is exactly §5.2 and §5.2b - compared as markup by `web/tests/ui/task-page/off-markup.test.tsx`
against its reference files - and the page requests nothing of this section.
The reference files were written on the base of WM-08 and re-recorded by the DFX Work design of §12.3a, first for its class attributes only.
The design's task page (pull request #1608) re-recorded them again with the test's own world, by a temporary copy of the test that wrote them and was removed:
its cards with their heads, the two columns of the tab and their order, and the head reduced to the title, its sub-line and the state with the parts of the agent moved into the card "Agent", changed the structure, while no request of work management was added.
Its second round re-recorded them once more the same way: "About this task" with the description and the facts grid (the ticket status a select for writers, its word for readers), the card "Agent" with the selects "Model" and "Task handling", the task menu with "Edit fields", "Add label" and "Link a pull request", the tab "People", and the tab "Sessions" as a table.
The test itself only reads them.
The parts are in
`web/src/ui/screens/task/work/`, their reads in `web/src/core/work/` (`transitions.ts`, `resolutions.ts`,
`children.ts`, `parents.ts`, `offer.ts`); they are built from the shared parts of WM-06 (§12.3a) and the calm building
blocks (§12.3c).

- **Layout.**
  The page takes the whole content column on every tab, the frame of the DFX Work design (§12.3a), and is the size container of its content.
  From 1100 px of content the content stands on the left (`task.details.content`, two thirds): the card "About this task", the fields panel
  (`TaskFields` with `content` and `facts`) - the description, then the task's fields as the facts grid of the design
  (`task.detail`, `DetailColumn`: no card "Details" of its own; the ticket status is the status button
  `task.details.status` after the urgency; the agent's state is the card "Agent"), then the children
  (`task.children`), the custom fields, the links, "Start agent" -, then the card "Activity", the facts of the task (`task.details.summary` without the agent's state and the
  creator, which the facts grid says).
  On the right (at least 280 px): the card "Agent", the card "Labels" and the milestones (§5.2b).
  On a phone one column; nothing scrolls sideways at 390 px.
  The other tabs show their own content only (§5.2b); the status button stands on this tab.
- **The status button** (`task.status`): the lozenge of the status (an own status by its sealed name, the category
  for a default status and for a reader without the organization key, ADR-906 §12 invariant 16).
  The moves are the shared drag and drop of WM-06 (§12.3a, `web/src/ui/work/DragDrop.tsx`): the button is its
  "Move to …" (`MoveMenu` with the lozenge as its face), a move is a move of `useDragDrop`, and no part of the page
  builds a second one.
  A writer opens its keyboard menu (`KeyboardMenu`, `role="menu"`; arrows, Home, End, Escape; it closes when the focus
  leaves it) of the moves the hub answers
  (`GET /v1/tasks/{task}/transitions`, read once the person reaches for the button - its focus, the pointer over it, a
  click - and again when the task's state, status, own status, person, topic or resolution changes; an answer for an
  earlier version of the task is dropped): each by its transition's sealed name, else by its target status; a move whose conditions still fail
  stands with what it needs ("Done – needs a person, all children completed", the blocked targets of `useDragDrop`)
  and cannot be chosen; a move that needs a resolution (`resolution_required`) asks for one of the organization's live
  resolutions first (the step `useDragDrop` asks before a move; `GET /v1/orgs/{org}/resolutions`, read when asked for;
  names from the sealed `resolution.profile`, "Resolution n" for a reader without them) and moves with it.
  No client judges a transition.
  A move is `PUT /v1/tasks/{task}/fields` with `status_id` (an own status) or `status` alone (the default status of a
  category) and `resolution_id` where one was chosen; it is pending until the hub answers (the pending mark of WM-06,
  the button stays focusable with `aria-disabled` and opens nothing), then the store holds the hub's row.
  A refusal (`409 conflict` with `transition`, `condition` and its codes, `hierarchy`, `moving`; `400`, `403`, `404`,
  `413`; a failure of the network) is said in words beside the button with "Dismiss" (the `Refusal` of WM-06).
- **The facts grid** (`DetailColumn`, sections in the order of `DETAIL_SECTIONS`; a later package appends its own -
  watchers and time WM-17, sprint and points WM-21, the dates WM-22, the offer of a rule WM-15): the key, the workgroup,
  the person with the avatar, the GitHub organization and repository, the topic, the urgency with its priority icon,
  the ticket status (the status button), the type, the parent, the epic (an epic's colour) and who created the task -
  the prototype's facts (Number, Workgroup, Person, Repository, Topic, Urgency, Ticket status) first.
  Changes of the person, the urgency and the topic stay in
  the one ticket form ("Edit").
- **Watchers** (`task.watchers`, WM-17, ADR-906 §§9 and 10 "Built by WM-17"):
  the toggle "Watch" / "Stop watching" with the hub's `watching` (`PUT` / `DELETE /v1/tasks/{task}/watch`);
  the hub's count and the first five watchers (`GET /v1/tasks/{task}/watchers?limit=5`), "Show all {n} watchers" to `/o/:org/t/:task/watchers`;
  for a writer "Add a watcher" among the people who read the workgroup (`POST /v1/tasks/{task}/watchers`).
- **Time** (`task.time`, WM-17):
  the hub's original and remaining estimate and the time spent of `task_row.time`, and the sums with the children of `time_total`;
  "Change the estimates" (`PUT /v1/tasks/{task}/fields`) and "Log time" (`POST /v1/tasks/{task}/worklogs`, the note sealed as `task.worklog`);
  the newest five work logs (`GET /v1/tasks/{task}/worklogs?limit=5`) - live, voided and replaced alike - with "Correct" and "Void" (`POST …/worklogs/{worklog}/void`);
  "Show all work logs" to `/o/:org/t/:task/worklogs`.
  Units are presentation: `2w 3d 4h 30m`, a day of 8 hours and a week of 5 days.
- **Type** (`task.type`): the type icon and name (an own type by its sealed name, by the built-in label of its level for
  a reader without the organization key).
  A writer who is a member changes it in the keyboard menu of WM-06 (`KeyboardMenu`, its choices radio items with
  the type the task holds checked; no native select, whose arrow keys would write on every step) of the types the
  task's topic offers
  (`GET /v1/orgs/{org}/topics/{topic}/types`; a topic without a list, a task without a topic and a list that offers
  only own types archived since offer the five built-in types and the live own types of
  `GET /v1/orgs/{org}/issue-types?archived=true`), the type the task holds always among them;
  `PUT …/fields` with `issue_type` (and `type_id` for an own type).
  `400` reads "its topic does not offer …", `409 hierarchy` "… would break the hierarchy of its parent and children".
- **Parent** (`task.parent`): the parent as the shared part that names a task, a link; "An epic has no parent."; a
  parent the store does not hold is read with `GET /v1/tasks/{task}` (`loadTask`), and a failed read is said with
  "Read the parent again".
  "Change the parent" opens the picker: the hub's tasks
  one level above (an epic above a standard task, a standard task above a sub-task, built-in and own types of that
  level) in the task's workgroup other than the task itself - the task list with the hub part of a query, 50 a page, at
  most 4 pages, each read by itself while fewer than eight tasks match or a search has found no task titled exactly so, which then stands first ("N tasks one level above searched.", "Every task one level above was searched.") -
  filtered by a word of the title (titles are sealed: D-906-11 case 1), a number (`12`, `#12`: the hub's query) or a
  key (resolved through the hub, §5.2e "Keys"); a key of another level or workgroup says so, a former key is named
  one.
  How far its search went is said by the shared status of a bounded search (`ScanWords` of the task lists), which offers "Try again" after a failed read.
  "Remove the parent" for a standard task; a sub-task always keeps one.
  `PUT …/fields` with `parent_id`; `409 hierarchy` reads "… is not one level above it in the same workgroup."
- **Epic** (`task.epic`, `task.color`): on an epic, a writer chooses its colour among the eight label colours (buttons
  with `aria-pressed`, each named in words, drawn with the theme's tokens); `PUT …/fields` with `color`.
  The choice is the switch of a closed list of values (`ToggleGroup`, `web/src/ui/responsive/ToggleGroup.tsx`), each
  colour with its swatch in a grid of two columns, busy while the hub has not answered.
  Any other task
  shows the badge of its epic (`epic_id`, derived by the hub).
- **Key** (`task.key.field`): the key `<prefix>-<number>` - for a task without a key and for a reader without the
  organization key the handle `#<number>`, labelled "Number" - with the copy control of the calm building blocks.
  The heading names the task by its key before its title (WM-06).
- **Children** (`task.children`): the progress of the per-reader object (`children`, the hub's count) and the first ten
  children by rank (`GET /v1/workgroups/{wg}/tasks?query={"where":{"field":"parent","op":"=","value":<task>}}&order=rank`,
  the rank never answered, its cursor opaque), each with the shared parts (type icon, key and title as the link, the
  lozenge, the person's avatar, its own progress); "Show all {n} children" leads to the full list
  `/o/:org/t/:task/children` (a route of the feature: the not-found page while it is off) in the sub-page shell of
  §12.3c - pages of 200 by the cursor while scrolling, search over key and title, the order by rank or by status, the
  windowed list `task.children`.
  The list is read again when the hub's count changes.
  A writer moves a child up or down by anchor (`POST /v1/tasks/rank` with `before_task_id` or `after_task_id`), a
  move of the shared drag and drop (`useDragDrop`, the arrows its controls `up` and `down`): the move is pending until
  the hub answers, the list is then read again, and by its focus rule the arrow it came from keeps the focus at the
  child's new place; a refusal is said in words (its `Refusal`), and its "Dismiss" gives the focus back to that arrow,
  to the first child's link where the child is no longer listed, and to the section where no child is.
  A sub-task shows no children.
  An empty list says what to do next.
- **Keys in the link form** (§5.2b "Links"): a key (`PAY-12`, any case) picks the task it names, resolved through the
  hub (`GET /v1/orgs/{org}/topics/{topic}/keys/{number}` through the topic that holds the prefix now, then one that held
  it before; `resolveKey` of WM-06), the task read with `GET /v1/tasks/{task}`; a key of no task and a key of a task the
  reader cannot read say the same words ("PAY-9 names no task you can read."), two topics that hold the prefix alike
  are ambiguous, a former key is named one; a key is not searched as a title.
  For a reader without the organization key and while the switch is off a key is searched as any text, as before.
- **Focus and announcements**: the control a write came from keeps the focus through the pending state, after the
  hub's answer and after "Dismiss" of a refusal; a picker or menu that closes gives it back to its button; the focus
  never falls to the body.
  A control that reads again keeps the focus while it reads or hands it on before it goes: "Read the parent again"
  stays (`aria-disabled`) until the parent arrives and then gives it to the parent's link; "Search again" of a number
  gives it to the picker's search field; a page the picker reads while scrolling never takes the focus; "Read the children again" stays until the children are
  read and then gives it to the section; "Try again" of the full list's first page gives it to the page's search field.
  A menu or step with more than ten choices (types, moves, resolutions, "Move to …") shows ten and a search field, which a menu gives the focus when it opens; the arrow down leads from it to the choices.
  The step that asks for a resolution takes the focus on its group while the resolutions are read, the retry when
  their read failed ("Read the resolutions again"), the first resolution once they arrive while the focus is still in
  the step; Escape cancels it from anywhere in it and gives the focus back to the status button.
  The focus of a move of the status and of a child follows the focus rule of the drag and drop (§12.3a, `useDragDrop`).
  Each event (pending, accepted, refused) is said once by the part's polite live region (for the status and the
  children the `Announcer` of the drag and drop), also an event that says the same as the one before (its text stands
  in a node of its own); a refusal is no alert.
  A field (type, colour, parent) says its events in the shared live region (`web/src/ui/a11y/LiveRegion.tsx`), as the drag and drop's `Announcer` does, and shows a refusal in the drag and drop's refusal box (`RefusalBox`, which its `Refusal` shows).
  A move is said in the words of the drag and drop ("… moved to …, waiting for confirmation.", "… is now in ….") by
  the status it leads to, as the lozenge shows it, never by the transition's name; a type, a colour and a parent are
  said in words of their own change.
  An open status menu keeps its items until it closes, also when the task changes meanwhile; a move chosen from it the
  hub judges again.
  The parent picker's live region says where a search stands once the typing rested, never "Searching" with every key.
  While the children are read their block keeps the space of the rows the hub counted (the per-reader object), so the
  page below does not jump.
  Motion follows `prefers-reduced-motion` (the pending mark of WM-06).
- **Reads**: the page waits for nothing new: the children and the types are read beside the page's reads, each part
  shows its own loading state, and the content stands as before.
  The moves of the status button are read once the person reaches for it (its focus, the pointer over it, a click), so
  they never run beside the reads the page shows its content with (section 12.2a); the menu says it reads them meanwhile.
  Caches: the organization's own types and
  names once per sign-in and organization (WM-06); the moves, the topic's offer and the children per mount of the task
  page, which is keyed by the task, so an answer of a previous task never lands on the next.

### 5.2c Consumption (`/o/:org/t/:task?tab=consumption`, tab Consumption, [ADR-477](../adr/477-what-every-task-has-consumed.md))

What the task has consumed, read from `GET /v1/tasks/{task}/consumption` when the tab opens, when the task changes its state, every minute while it works (the figures grow), after a reconnect and with "Reload".
A failed read is an alert, also a re-read: the figures of an earlier read are not shown as current (owner rule 2026-12-10).
The tab is the design's card "What this task has consumed" (the prototype's `pages/task.js`), with "Reload" in its head, and below it the card of the machines.

- **Figures** (`consumption.summary`): the design's facts list, each label beside its value from a small screen and a hairline between the facts.
  - The USD equivalent at market prices (`consumption.equivalent`, ADR-477 section 7): the total, the part of the AI tokens, per resource the reserved quantity (vCPU-hours, GiB-hours, GiB-months, Mac hours) and the network egress in GiB, each with its amount.
    A quantity without a price is named "without a price – not in the total"; the VM time held follows.
    What the egress leaves out ends the line (other traffic of the workgroup VMs, dedicated Macs and work VMs without a counter are not measured).
    That it is a comparison value and not money spent, and what the egress counts (the sessions' model requests and what their work VMs sent), stand behind the i symbol of the card (`consumption.info`).
  - AI tokens (input, output, cache read, cache write; thinking) and requests.
  - The comparison value with its bases ("provider price", "list price", "subscription equivalent"); that it is not charged stands behind the i symbol of the card.
  - The runtime of the sessions, of the work VMs and of the dedicated Macs.
    The runtime of the work VMs is the one the hub measured (`workvm_measured_ms` of the task's consumption, [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)).
    The one of the Macs comes from their sealed `mac.state` events, which the tab pulls for the task (`core/consumption/runtime.ts`): "loading" until they are read, never 0, ticking while one runs.
  - CPU (core time, mean and peak in cores) and memory (mean, peak, GiB-hours), each "not measured" when it never was.
    The measured CPU and memory are never shown in money (the equivalent prices the reservation).
  - Test runs (ADR-477 section 6, `core/consumption/machines.ts`, from the sealed `test.run` events the tab pulls with the others): their number by result (lost named "lost"), the summed waiting time for a VM apart from the summed run time (a running test run grows).
  - Stored work VM jobs (`consumption.jobs`, `storedJobs` of the same module, from the sealed `workvm.run` events): only for a task that has some, since none is written any more ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)).
    Their number by result ("end and run time not known" for one whose last state is `running`), the summed run time of the others, and that they go only up to the release that stopped recording them.
    They have no rows: the chat of their session shows each.
  - "Reserved capacity" (`consumption.reserved`): a note without numbers that it is part of the USD equivalent, with "not measured" for the use inside test VMs; that a reservation is not use stands behind the i symbol of the card.
    The USD equivalent is the one place of their vCPU-hours and GiB-hours, the hub's `vcpu` and `memory` quantities, never computed by the web.
    It reads "loading" or "could not be read" until the events are known, never 0.
  - The time of the last measurement, as the kit's relative time with the exact time on demand.
- **Per model** (`consumption.models`): tokens, requests and comparison value of each model, in the same facts list; "Model not reported" for what no model was reported for.
  Here, in the session table, on the costs pages and in the sessions of a pull request a model stands by the name the hub gives with it (`model_label`), of every provider alike, and by its ID without one (`rowModel`); the searches find it by both.
- **Sessions** (`consumption.sessions`, in the same card, newest first by creation): the design's card table with the columns Session (main session or subagent and its level, with its short ID), Model, State (ring and word), Tokens and Runtime.
  The tab reads and shows the ten newest (`limit=10`), and "Show all {n}" with the hub's number (`total.sessions`) leads to `/o/:org/t/:task/consumption/sessions` (§12.3c C3).
  That page reads `GET /v1/tasks/{task}/consumption/sessions` in pages while scrolling and shows every figure of a session in words (the windowed list `task.consumption.sessions`).
  The row menu's "Details" opens a sheet with every figure of the session in words (`consumption.session`): role, model, state, runtime, USD equivalent, tokens, comparison value, CPU and memory.
  The sheet also names the subscriptions that served the session, each with its provider (`consumption.session.subscriptions`, ADR-103 §5).
  Each is named by its e-mail address, for both providers alike, and never by its owner's name (ADR-703 §6, ADR-754 §9).
  An own record is named as "My subscriptions" names it; the records are opened once, only when an own record served a session.
  One of another owner, also another person's own one, is named by the address its entry carries, sealed for the members of the session's organization and opened in the browser (ADR-1892 §6c).
  One the reader held at the use and gave away since is named the same way.
  One without an address is left out, with no text in its place (ADR-1892 §6e).
  Each comes with its tokens and the four counts, requests, its share of the session's tokens, its first and last use and "(in use now)" for the current one.
  A session on an API key, the platform or not started reads "now on no subscription (<access>)"; the tokens no subscription holds are named; an older hub's answer reads "not reported by the hub".
  While the task row is not known yet, the sessions stand in a card of their own without the figures.
- **Per work VM and test run** (`consumption.breakdown`, one order newest first: a work VM by its newest measurement, a test run by its request, the key breaking a tie): measured runtime, CPU and memory per work VM; per test run requested at (the log time), waiting, run time, result and reserved size.
  A test run's size shows the cores and memory of the hub's `sizes` (the size's name alone when they do not name it).
  The tab shows the ten newest rows, and "Show all" leads to `/o/:org/t/:task/consumption/machines` (§12.3c C3), the windowed list `task.consumption`.
  The link names no number, because the test runs are sealed events the hub cannot count.
  That page reads the work VMs from `GET /v1/tasks/{task}/consumption/workvms` in pages while scrolling and merges the test runs into the same order; a test run older than the last work VM read waits for the next page, so a further page only adds rows below.

The tab reads at most ten pages of the machine events (`consumption.machines-cut`): when older ones remain, a line says that the figures of the test runs and the Mac runtime miss them.
The stored work VM jobs have a read of their own of at most five pages, so they never take a page from the test runs and Macs, and the event store drops them first.
Their figure shows once that read is done ("could not be read" when it failed), and a line says when older ones are missing (`consumption.jobs-cut`).
Another line counts their events this browser could not open, check or parse (`consumption.jobs-unread`); when no job is left to show, the figure says "could not be read".
While it is open the tab shows its task and these events as a paged list (section 2.3), so live test runs reach it and the event store keeps them before everything else.
When the store drops some all the same, a line says so (`consumption.machines-evicted`, "Reload" reads them again).
Each opening, "Reload" and a resync read anew.
A count whose noun changes with the number names it first ("requests: 4", "test VMs: 1", "error: 2"), so any number reads right.

The tab "Costs" is the one place of the charges (their total, per session the token and runtime charges, per person; [ADR-642](../adr/642-every-view-in-one-place.md)).
It reads and shows the ten newest sessions and the first ten people; "Show all {n}" with the hub's number leads to `/o/:org/t/:task/charges` (every session, `GET /v1/tasks/{task}/charges`) and to `/o/:org/t/:task/charges/people` (every person with a search by name, `GET /v1/tasks/{task}/charges/people`), each read in pages of 100 while scrolling.

### 5.2d History (`/o/:org/t/:task?tab=history`, tab History, ADR-455 §1)

Who changed which field of the task when, old → new, newest first (`ui/task-tabs/history/`, `core/tasks/history.ts`).
The tab is the design's card "History" with a card table of the ten newest entries (§12.3c C3); with more, "Show all {n}" leads to `/o/:org/t/:task/history`, every entry with a search over who and what.
The columns of both: When (the kit's relative time with the exact local time on demand), Who and Change, the change in bold as the table's title column.
On a phone the time and who stand on one line and the change below.
Not a store of its own: the hub joins the task's audit rows and its sealed `task.meta` and `task.fields` events and answers them in pages, newest first, with the number of all entries (`GET /v1/tasks/{task}/history`, `before` and `limit`).
An entry is one audit row or one event, with every field it changed as a line of its own; it comes with the values before it, an event with the event of its kind before it, so no page needs another one.
The tab reads ten entries, shows at most ten changes of each (more: "Show all changes" to the list page), and its link names the hub's number of entries; past the 10,000 the hub counts to, it says "Show all, more than 10,000".
On the list page the entries are a windowed list (list `task.history`, ADR-086) of pages of 100, read on while scrolling; its search looks at texts only the browser can open and reads the further pages by itself, one at a time.
A refused read (for example `403`) is the reason with "Try again"; a failed further page is said above the list.
Entries: created, captured or imported (`task.create`, with the initial status – to do when captured, else in progress – and the initial urgency, person and topic of a newer hub; an older task shows them as "not recorded").
Further entries: status, urgency, person and topic (`task.fields` rows: the new value and the one before it, "not recorded" where the audit never held it), closed (the status becomes completed unless it was already), reopened (a status leaving completed), links added and removed (`task.link`, `task.unlink`).
From the events come title, description, GitHub organisation and repository, every custom value (named by the topic's definitions) and the labels.
Each entry names who and when.
Who is a person from the member directory (for an agent account the person behind it, marked "by agent"), for an agent session the person whose instruction it followed when the hub names one (`on_behalf_of`, marked "by agent"), else "An agent", a device or the platform.
An event the browser holds no key for, or whose body does not fit the contract whole, shows as "locked", never as empty, and the next readable event of its kind names "locked" as the old value of what it holds.
An event that failed verification is an entry that says so and shows none of its content, and an entry that changed nothing reads "Saved without a change".
A live change of the task reads the loaded pages again and keeps what is shown meanwhile; one reading runs at a time, and changes that arrive while it runs ask for one more.
The hub's own status changes (a prompt that starts or reopens a task) arrive as `task.fields` rows and read like any change.
A link names the other task by its number.
The other task of a link row that the browser has not loaded is looked up once per page (`GET /v1/tasks/{task}`), and one the hub refuses (`not_found`, `forbidden`) reads "a task you cannot read".

### 5.2 Chat (`/o/:org/t/:task?tab=chat`, tab Chat)

- Order of the DFX Work design's conversation card (§12.3a, the owner's order of 2026-12-18): for writers the composer on top (readers see that they have read access), then the queue of waiting instructions, then the timeline with the newest item first; earlier items come while scrolling towards its end.
  The chat of the session page (§1, `/o/:org/s/:session`) reads newest first as well; the page "Claude Code" (§5.2a) keeps the order of a protocol, the newest last.
- The composer is one box (`chat.composer.box`): the field, below it a bar with "Ctrl+Enter to send" on the left and on the right "Attach file", the session menu, "Stop" while the session works and "Send" last as the primary action.
- The usage of the task (`chat.usage`), the queue of waiting instructions and the read-only notice are quiet lines of the conversation in its inset, no boxes of their own.
- When the main session failed with `model_access_unavailable`, or with `combination_unavailable` and the detail
  `credential` because its task is pinned to a combination of either agent program, the task's owner sees a card
  that says that the task needs access to an AI model and continues by itself once a subscription its agent can use is connected, with the button "Connect a subscription", which leads to the connection (§8.2).
  Others see that the owner was asked.
  A task pinned to an API key, and one without a pin whose owner prefers the API key (`settings.model_access`), asks for an API key instead, as no subscription continues it.
  For a hosted orchestrator that an organization serves (`serving_org_id` of the task row, 03-api.md) the card says instead that none of that organization's subscriptions gives it access now, and its button "Show the subscriptions" leads to `/subscriptions`, as no login of the owner continues it.
  An owner without a pin whose preference is `platform` is asked to choose another access and then to write to the task, as no login continues it.
  The situation view's button for `model_access_missing` (§4.0) names the same access as the card.
  The hub continues the task when a model credential that serves it is stored (ADR-079 §4, E-05).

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
  - `session.tool` – collapsed row "Read src/app.py", "Edit …" (expand: the input's facts, the result - the first
    line of an error, else its line count "12 lines" -, error flag).
    An event keeps no content of a file or output
    since the owner's decision of 2026-12-12 (ADR-025 addendum); an event stored before shows its text as before.
  - A placeholder of an event the hub's cleanup removed (`GET /v1/scopes/{wg}/removed-events?task=…`, newest first along
    `next_before` only down to the chat's floor, the oldest event seq it shows, read after the newest page when the chat opens and again with every refresh after the live channel's resync, and for the range "Earlier" adds below the old floor, never every page in a loop (ADR-086 §1); owner decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents) – a neutral
    row "Entry removed (cleanup 2026-12)" / „Eintrag entfernt (Aufräumen 2026-12)“ where the event stood, like an
    unverifiable item, never content; the tab "Claude Code" (§5.2a) draws it as a dim line.
  - `operation.params` / `operation.result` + `operation` rows – inline card with type, state badge (live), and
    result links (PR URL, commit SHA, comment URL, issue number and URL, connected login); duplicates show
    "duplicate of …" linking the original.
    Listed issues and pull requests (`github.list_issues`,
    `github.list_pull_requests`) show number (linked), title, state, draft and labels, with "more on page n" and
    the size-limit notice; a read issue (`github.get_issue`) shows title, author, state reason, its text and its page of
    comments; `github.update_issue` shows the new state and reason (KOR-25), `github.update_pull_request` the pull
    request (linked) and its state (HOT-30).
    Texts from GitHub are untrusted: they are
    rendered only as text (never as Markdown or HTML), and only `https:` URLs become links.
  - `session.file` – "Changed `path`" (or "Deleted") with its size and time.
    A new event carries no patch since the
    owner's decision of 2026-12-12 (ADR-025 addendum: the hub stores no copy of code, git holds the change).
    The
    frontend shows what the database holds: an event stored before that decision that holds a patch shows it as stored,
    behind "Show changes" (monospace, no syntax highlighting dependency, rendered only while expanded and at most
    20 000 characters at a time, "Show more"); whether such old data is removed is the owner's separate decision
    (E-66).
    By the owner's decision of 2026-12-15 the class `event-contents-2026-12` removes, by hand, the `session.file` events stored before 2026-12-14 above 8192 sealed bytes, and the chat shows the placeholder „Eintrag entfernt (Aufräumen 2026-12)“ where each stood ([ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-15 on event contents).
    Two or more
    consecutive `session.file` items of one session are one row "N files changed" with the time span (HOT-05); it
    expands to its newest ten files and, with more, the link "Show all" to the list page of the run, `/o/:org/t/:task/sessions/:session/files?from=…&to=…&first=…&last=…`, whose address names the range of its events and the places of its first and last change in the order of the chat, so the page shows exactly the files of the row,
    and which reads 100 at a time while scrolling (§12.3c C3), each with its path, size and, when stored, its patch.
    In the support area the page lies below the released task (§12.8a).
    The session of the address is the one the events name, so the link needs no session the client has loaded.
    A link to the commit or pull request of a
    change is not shown: the event names neither, and the client derives no such link of its own (the frontend shows
    what the database holds).
  - `session.hook` with `deny` – muted row "Blocked: <tool> (<reason>)".
  - `session.status` errors and task/session state changes – system rows.
  - `session.status` `waiting` (KOR-25, `03-api.md` §10) – a card for the task owner only: "waiting for the GitHub
    connection" with Connect (device flow or existing token, §8.1) right in the card, or "Allow repository
    `<owner/name>` for this workgroup" with the allow action for users who may write the workgroup settings.
    It shows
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
  scrolling to earlier items adds 50, at most 150 rows are rendered.
  While following, the window keeps its first row as new
  items arrive and drops the oldest rows beyond 150; once a move drops rows at the newest end, the window is anchored
  (new items wait outside the window until the person scrolls or jumps to them).
  "Jump to the latest item" returns to 100 rows at the end
  and scrolls to and focuses the last row.
  Rows are memoized on their content, so a new event renders only the new
  row; rows off screen skip layout and paint (`content-visibility: auto`; rendered rows stay in the accessibility tree
  and in the browser's find-in-page, which does not reach rows outside the window, closed details or text beyond the
  shown characters).
  The chat reads the newest page of its events when it opens; when the window reaches the oldest
  loaded item and the hub has older events, the list reads the next older page while scrolling (never all pages).
  The session
  detail's chat (§5.5) is the same list.
  Kinds
  with a verified body but without a renderer are skipped and do not break a run of file changes; an event kind the
  client's kind matrix does not know yet stays the neutral row "Unverifiable item (kind_not_allowed)".
  The
  reader writes settled events to the store at most once per frame (16 ms), so a burst of thousands of events costs
  a few store updates.
- Input: only here, only for `task:write`.
  Send = `prompt` event via `POST /v1/tasks/{task}/prompts`.
  While the main
  session is `working`, input stays enabled (prompt is queued by the session).
  A **Stop** button (`interrupt`) and a
  menu **End session** (`stop`) are shown while the main session's row offers them (`session_row.controls` of the hub:
  `interrupt` while it is `working`, `stop` until it begins to end; `POST /v1/sessions/{id}/control`).
  "Close task"
  (`POST /v1/tasks/{task}/close`) in the task menu.
  The task page offers its actions - "Close task", "Rename" of the
  agent, the GitHub identity, the profile ("Change"), the working modes and "Start agent" - only where the hub's
  `task_row.actions` names them (by the task's state; contracts/changes/TASK-SESSION-FACTS.md) and the user is a writer
  by the verified log (zero trust: both must hold).
  The runtime of the task and of each session is the hub's
  (`runtime_ms`, or the clock from `runtime_since` while it runs), the role badge of a session its `effective_profile`.
- Read-only users see no composer and no control buttons; a notice "You have read access" is shown.
- **Queue (KOR-46, ADR-083 §3)**, above the composer for every reader: `GET /v1/tasks/{task}/queue`, reloaded when
  the task's prompts, sessions or the task change.
  "N instructions waiting" with the hub's number (none: nothing shown), the first ten waiting prompts (`limit=10`)
  in event order with the sender's name ("you", "<name> (through their agent)") and their state: waiting, "waiting
  for the device" (the session's device is offline) or "being withdrawn".
  A prompt the hub marks `undelivered` (still
  waiting 5 minutes after it was received) gets a line "Not delivered to the AI for over 5 minutes: <reason>" - the
  device is offline, the session holds its instructions on purpose (a model-quota wait, a credit or budget stop),
  another turn of the session is still running, the session is paused and has not been resumed, the session is still
  starting, its device has not delivered it, or the session is stopping.
  Writers see **Withdraw** on their own
  waiting prompts (`POST /v1/tasks/{task}/prompts/{event}/withdraw`; `peer_outdated` reads "the device has to be
  updated first").
  The client never counts the queue: after a withdrawal until the next read, and with a hub that names no number, the heading and the link say none.
  "Show all {n}" leads to the list page of the queue `/o/:org/t/:task/queue` (`QueueScreen.tsx`, §12.3c C3 and C4), which reads every waiting prompt in pages of 100 (`after`, the hub's `next_after`) with the same rows and "Withdraw", in the windowed list `task.queue`.
  The prompt bubble shows the outcome of a withdrawal: "Withdrawn", "Being withdrawn" or "Could
  not be withdrawn: it had already reached the AI".
- **Triggered by**: operation cards and the operation drawer, and session rows of the Sessions tab, name the person
  whose instruction they follow from (`triggered_by`), when the hub reports one.
- Usage strip (per task): tokens (input, output, cache), cost with basis label ("provider", "list price",
  "subscription equivalent"), context-window percentage of the main session - every figure the hub's task totals
  (`task_usage`, 03-api.md §4.6: the same figures as the summary of `GET /v1/tasks/{task}/consumption`, §4.11, from one
  hub function), computed by the hub once per change: `usage` of the task answer the chat reads (when it opens and
  after a reconnect) and `task_usage` of the `session` frame after a push with usage items (one per session and push) and of the frame that creates a new
  main session (the context share then becomes unknown until that session's first request).
  The strip reads nothing itself and
  never the consumption answer; the newer totals win when an answer and a frame cross.
  The web sums nothing.
  Until the
  totals are known the strip says the usage is being read, or that it could not be read when the chat's read failed
  or brought none; totals once shown stay after a failed re-read.
  With totals that name no basis (no counter yet) it
  says there is no usage yet.

### 5.3 Sessions tab

A session's state reads in the words of the DFX Work design wherever a session is named (this tab, the session page, the agent tree of §4.0, the monitoring): Running for a working session, Waiting for an idle one, Finished for an ended one, each with its ring; the other states keep their words.

The ten newest sessions of the task (main sessions and subagents of any depth, ADR-088) as the design's card
table: Session (its name with its place, `#42` or `#42.1.2`, the link to `/o/:org/s/:session`), Id (the short ID), Model, Started
(the relative time, the exact time on demand) and Status (ring and word), and the row menu with "Start tmux" (below) and
"Details": a sheet with the device and its reachability, the runtime, the usage, the role, who triggered the session,
why the hub ended it, how many subagents it started, a subagent's identity and purpose.
The tab reads `GET /v1/tasks/{task}/sessions?limit=10`, newest first, and "Show all {n}" with the hub's `total` leads to the list page of the task's sessions `/o/:org/t/:task/sessions` (`SessionsScreen.tsx`, §12.3c C3).
The hub counts up to 10,000 sessions; above that the link says "Show all, more than 10,000".
The list page has the same columns, a search over the session's name, state and ID, and the windowed list `task.sessions`; it reads pages of 100 while scrolling and marks the session named by `?session=`.
A new session appears live in both; the hub's page and number are read again one second later, and after every reconnect.
One selector delivers the task's sessions and their usage.
The reachability of the sessions' devices is read once for the list
(`useDevicePresence`: each shown device once by its ID, `GET /v1/orgs/{org}/devices?device=&limit=1`, ten reads at a
time), not per row.
Every row's sheet, and every node of the situation view's agent tree (§4.0), shows the role of
the session: the name of the rights profile it works with (its own, else its parent's, else its task's; a built-in role
in the catalog's words; nothing without a profile, KOR-51, ADR-094 §7).
Every row also shows when the session started, its sheet how many subagents it started (the hub's `children`, ADR-715); in the head of the card a link
"Who started whom in the organization" leads to the same view at the scope of the organization (§5.3a).

The row menu of every session that has not ended (`stopping`, `stopped`, `failed` have none), a subagent's as well as
the main session, has "Start tmux" (KONZEPT E-56, change of 2026-12-04; ADR-544 section "Change of 2026-12-04";
`useTmux`): it follows the link `dfx-agent://open?task=<task>&session=<session>`.
The handler that `agent-platform window install` registered on the person's Mac opens Terminal attached to that
session's Claude Code; the hub decides read or write there.
When the browser keeps the focus for two seconds after the
click (no handler took the link), the row says: "Kein Terminal aufgegangen?
Einmal auf dem Mac im Terminal ausführen:
agent-platform window install".
The browser asks once whether it may open such a link, and macOS asks once whether
"DFX Agent Link" may control Terminal; a refused one is said by the handler itself in an alert (ADR-544, "Change of
2026-12-04" item 5), not by the page.

### 5.3a Who started whom (`/o/:org/starts`, [ADR-715](../adr/715-who-started-whom.md))

A page of the category "Tasks": a tree from the creator of each task over the task's main session down to every
subagent, at any depth.
A line from a node down to a node below it means that the upper one started the lower one.
The
creator is the one the hub names for the task (the session that captured it with `person.request`, else the author of
its first `task.meta` written by a person or an agent): a creator's session the user reads (the asking session,
labelled "Session that asked a person", or an orchestrator, labelled "Orchestrator") is itself a node and the tasks it created hang below it; otherwise the agent or the person is a node at
the top, named as everywhere (§7.1, ADR-073: "Agent of <name>", "Name not known yet", the ID never as the main line), or "Creator not recorded".
In a cycle of creators (tasks that created each other) each orchestrator no top node reaches heads a card of its own
tasks, every session a node once.
Each session shows exactly its model (the name as a plain word, wrapping; the family stays a data attribute), its start
time (§12.4, the shared `TimeLabel`: the exact time behind its button, by keyboard and touch) and, in a read the hub did
not cut, how many sessions or tasks it started; a task's main session also its title (a link to the task) and, in the
row's menu, the pin ("Pin" / "Remove the pin") and its session page.
The page shows no ID, not even in a tooltip (§12.3c C7, C9): a subagent's row, and a creator's session at the top while
its task is listed (the hub names `creator.session` apart from the capped `sessions`), link to the session page, which
shows it; a creator's session without that link (the read does not say its organization) and a person or agent without
a known name keep their ID behind the copy control of `NameWithId`.
The header names the time of the data and the number of sessions, in total and per model.
A model of every provider has the name the hub sends with it (`model_label`) and the same look; without that name the page shows the one it can form from the model's ID, else the ID.
The list of a task's sessions, a session's page and the head of its conversation name it alike.
Structure only: no prompt, answer, brief or tool call.

The tree comes from one read (`GET /v1/orgs/{org}/session-starts`, 03-api.md §4.6; never one request per session; the
titles come from the event reader as in the task lists).
The order is the hub's: the tasks the user pinned first, then
the latest activity.
A pin (`PUT`/`DELETE /v1/tasks/{task}/pin`) is stored on the hub for the person (rule E-50) and
holds in every browser; the top nodes follow the best placed task each holds, also below an orchestrator.
The page shows
the read as it is, with the hub's figures of the head (`totals`, also over sessions a cut answer leaves out; owner rule
2026-12-10: no live session is merged into the tree, nothing is counted in the browser).
Live, by one rule for the first read and every later one (`readAgain` of `core/sessions/starts.ts`): each attempt takes
a snapshot of the browser's store as it is sent (the sessions with their models, the version of each attention record
including its state); the page reads again for what the store holds now that was not in that snapshot in that form and
that the shown tree does not show (a session, also of a task created since, a changed model, a record of a listed
task), and once after a failed attempt; a second failure in a row ends the retries until a new change, a new connection
round or "Reload".
It reads at most once per window of the monitoring overview after the last attempt (§9.1, `RELOAD_MS`, 15 seconds);
starting any read ("Reload", a new connection round, a pin) cancels that timer, which only the attempt that ended last
sets again.
What the person may no longer read is not shown: the page starts anew for another organization (keyed by it); a read or
the live channel of the organization ended by a final refusal (the channel's `FATAL_CODES` but `session_expired`, after
which the person signs in again on the page) drops the tree for the neutral page.
The page watches two sets of workgroups of the verified organization state, kept apart: those the person reads (the hub
lists tasks only by this access) and those released to support (through which the hub may name a creator's session);
a workgroup lost from either set drops the tree at once and reads again, also while it stays in the other set, and one
gained in either set reads again and keeps the tree; an answer still on its way then writes nothing, not even its task
rows into the shared store.
The first arrival of that state is checked once: the tree on the page and an answer sent before it that lists a task of
a workgroup the person does not read (a release does not count) drop the tree and read again; a later answer is not
checked (the hub may know a newer grant).
Any other failure keeps the last tree with the note of the failure.
The rows are a windowed list
`starts.tree` (100 rows at first, 50 per move, at most 200), indented by depth up to four levels (deeper rows name their
level).
Below a creator at the top (a person, an agent, an orchestrator or asking session, or "Creator not recorded") its tasks stand in up to six groups, in this order: "Waiting", "Running", "Goes on by itself", "Not known", "No agent", "Finished".
A group without a task is not shown, and within a group the read's order stays (pinned first, the newest pin first and a repeated pin keeping its time, then the newest activity), so a pinned task stands first in its group (in the card's one list while the card is ungrouped).
The card at the top that holds it comes first - its creator's card, or, for a creator inside another task's tree, that tree.
The hub names each task's group in the read (`state_group` of `start_task`, 03-api.md §4.6) from the `work_state` of its attention record: waiting for merge and waiting are "Waiting", working is "Running", no agent is "No agent" (also a paused or stuck task and one with a result: the words of the row's ring), finished is "Finished".
A task in `pending` is "Goes on by itself" and one in `unknown` "Not known" (ADR-4759); a hub before that decision sends only `group` with four groups, and the page shows those.
The ring and word of a task's row come from the same read (the `attention` of its `task_row`), never from a record another page left in the browser's store, and the read's records are not put into that store.
While a task of a creator has no group (no record, or a state the hub does not group, also from an older hub that sends none), that creator's tasks stand ungrouped as one list: no task is shown in a group it may not belong to.
Every main session stays a row: a task with several main sessions has each of them in its group.
The subagents below a task, and the tasks an orchestrator inside the tree created, stay in their tree as before.
A group is a row of the same windowed list with the shared toggle of a list row (`DisclosureTrigger` of `ui/calm/Disclosure.tsx`): its label at the card's content edge, its count in the quiet mono style and the chevron after it, one button of at least 44 px with `aria-expanded`, a thin divider between two groups.
It has no `aria-controls`: the windowed list has no container per group, and a closed group renders no row it could name.
Open at first: the person's own card (without one the first card), in a card "Waiting" and "Running" (with neither, its first group); every other group and what a session started are closed.
What the person opens or closes holds by the row's key over every new read of the tree.
The figures of a card are the hub's (`creators` of the read): the distinct tasks of the creator, never its main sessions, and its tasks per group; the browser counts none of them.
While a card is open its head reads "started 15 tasks" and each group row carries its count; while it is closed its head reads "started 15 tasks · 5 waiting · 2 running", a part with zero left out; a line breaks only after a separator, never before one.
A cut read (`more` or `sessions_cut`) and an older hub send no figures, and the page then shows none; a card whose tasks have no group shows only how many tasks it started.
An `attention` frame of a listed task whose record the read does not show in that version reads the tree again by the same rule, so group, ring and figures change together; every new connection round of the live channel reads it again (`useLiveReload`), as missed frames are not replayed.
On a phone a task's row is its title line with the row menu at its right end, then one or two lines of facts.
The tree of one task is its tab "Sessions" (§5.3, the same view at the scope of the task); a task's title links
to the task.
View type of the UI health report: `starts`.

### 5.4 Operations tab

`GET /v1/tasks/{task}/operations`, newest first, as the design's card table: Operation (its type), State (ring and
word), When (the relative time) and the row menu, whose "Details" opens the dialog with the operation's card (subject,
facts, errors, who did it), its transitions (with the log time), decrypted params and result, with
the same readable views of issue and pull request lists and of a read issue as the chat card (§5.2).
A card shows the first ten issues, pull requests or comments of a result and the first ten labels of an entry.
With more, "Show all" leads to the list page of that result, `/o/:org/t/:task/operations/:operation/result` (`ResultScreen.tsx`), with a search and the windowed list `operation.result`.
The link names no number: the result is sealed, so the hub cannot count its entries.
"All labels" leads to the labels of the entry on that page (`?labels=<number>`), not to GitHub, where not every reader of the task may read the entry.
The tab reads and shows the ten newest (`limit=10`), and "Show all {n}" with the hub's `total` leads to the list page of the task's operations `/o/:org/t/:task/operations` (`OperationsScreen.tsx`, §12.3c C3).
The hub counts up to 10,000 operations; above that the link says "Show all, more than 10,000".
The list page has the same columns, a search over the operation and its state, and the windowed list `task.operations`; it reads pages of 100 while scrolling.
A new operation appears live in both; the hub's page and number are read again one second later, and after every reconnect.
"Details" opens the dialog on the page shown (`?op=<id>`), and closing it leaves the rest of the address as it was.
One selector builds the views of the task's
operations (memoized per row and per operation's events).
The detail's params and result are pretty-printed JSON,
clipped to 20 000 characters with "Show more" and "Download" (`operation-params.json`, `operation-result.json`), built
only while the detail is open.

### 5.4a Test runs and logs (KOR-43, ADR-080)

A `test.run` event is a chat card: kind, command, state (running, passed, failed, error, timed out, cancelled), exit
code, duration and start time of its VM, the summary ("Tests: 3 failed, 12 passed"), the tail (collapsed; a run
the hub stored without it since the owner decision of 2026-12-12 says, once it ended, "Output not stored: the platform keeps no file
contents, and the session got the output.", `testrun.tail.not_stored`, and a `workvm.run` without `output` the same,
`workvm.run.output.not_stored`) and "Open log"; the operation card of `test.run` shows the summary and "Open log" on the tab "Operations" only, the conversation
shows them once, in the run's card (ADR-642 §3).
`workvm.run` items name the size of a longer output and that it stays on the job's machine (ADR-080, addendum of 2026-12-12);
an item whose job kept a full log before offers "Open full log".
The work VM panel of a session shows the state, size and runtime of its work VM; its runs and test
runs are the items of the session's chat, their one place on the page (ADR-642).
Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) a work VM writes no events: the panel shows the work VM the hub measured last for the session with its measured runtime, CPU and memory, or that none was measured (none among the listed ones when the hub cut its list of 1000), and says that commands in a work VM are not logged; the chat still shows the runs and states stored before.
The log viewer reads
the log's manifest and its chunks on demand (`GET /v1/tasks/{task}/logs/{object}` and `.../chunks/{index}`, 256 KiB of
output each), checks that the manifest's `ref` and object are those of the event that named it, opens each chunk
with the workgroup key of the manifest's epoch (`src/core/crypto/runlog.ts`, `04-crypto.md` §4.12), shows a window of
lines (never the whole log in the page), jumps to the end and downloads the whole log as a file chunk by chunk.
A
truncated log says how much was kept.
Since the ADR-080 addendum of 2026-12-12 the hub stores no full log:
a log reference without an object (`{bytes, kept}`) offers no viewer;
in its place the card says "Full log not kept by the hub" / "Volles Log nicht im Hub gespeichert" with the size of the
output and where the complete output is - "it stays in the work VM or on the Mac while that runs" (`machine`) or "the
complete output ended with its VM" (`nowhere`) - never an error (`ui/logs/LogView.tsx`, `UnkeptLog`,
`data-testid="log.not-kept"`).
Logs stored before open as described.
A work VM that starts implicitly (`workvm.state` `starting`) counts down like an
open `workvm.request`; a stopped one (paused session) reads "stopped – starts again on the next use".
A run whose own last event still says running while its operation is `failed` with `device_failed` is shown
cancelled with "Reason: the device failed or runs a runner below the minimum version" / "Grund: Gerät ausgefallen oder
Runner unter der Mindestversion" (KONZEPT E-89; the hub cannot write the encrypted run
event; the operation state wins, ADR-087 §5).
An ended test run and an ended `workvm.run` job of a work VM (not of a dedicated Mac, which records none) offer their
memory timeline (JOB-TIMELINE, 08-monitoring.md §4.1) on their chat card, where the session page shows its runs
(ADR-642): a button opens it below the card and only then reads it
(`GET /v1/monitoring/job`, rights of the session's workgroup): the hub's peak, highest pressure and most cores
(`summary`, E-58), a marker when the OOM killer ended the job, the charts of the job's bytes with the VM's MemAvailable,
of the VM's memory pressure (percent) and of the cores the job used; a missed point is a gap, never 0.
A job without a
timeline yet (it reaches the hub a few seconds after the end) gets a note and the task tabs' "Reload".

### 5.4b Platform browser (KOR-44, ADR-085)

A `browser.state` event is a chat card: state (starting with the countdown to the 10 s target and "delayed" with the
real step after it, open, restarted, closed with its reason), the current URL, the number of actions, the start time
of its VM and **"Watch live"**, which opens the session's **Browser** tab.
The operation cards of `browser.open` and
`browser.close` show the browser ID and the result.
The Browser tab of the session detail (§5.5) shows:
- the **live picture**: while the tab is open the stream watches the session (`browser=<session>`, `browser_kbps`);
  each `browser_live` frame is opened with the workgroup key of its epoch (`src/core/crypto/browserframe.ts`,
  `04-crypto.md` §4.13); frames of another browser session than the newest open one, older ones and foreign ones are
  dropped, a frame older than 30 s shows its age, the picture is scaled to the width (phones included)
  and labelled "Live" with its age; without a live frame no picture is shown (the record holds none: the hub stores
  no pictures, ADR-085 amendment of 2026-12-12); watch only – no input of any kind reaches the page;
- the button **"Take over the screen"** (`src/ui/browser/TakeOver.tsx`, `src/core/browser/takeover.ts`, ADR-106 section 3a), also on the chat card of an open browser, for the task owner only and only while the browser is open:
  it sends `vnc.open` for exactly the shown browser (`browser_id`) with the person's own session, shows the one-time password with a copy button, asks for a pass (`POST /v1/vnc/{request}/passes`) and follows `dfx-agent://screen?…`, which the helper of `agent-platform window install` opens in Screen Sharing (`src/ui/window-link.ts`, shared with "tmux starten").
  When no program takes the link, it names that command; the end of the connection stays visible with its reason and "start again".
  A question of a session with the reason `sign_in` in the situation view links to this tab; a subscription login that waits for a person has the same button (§8.2);
- the **bandwidth choice** "Economical" (250 kbit/s), "Standard" (1000, default) and "Sharp" (3000), kept in the
  browser (local storage) and sent as `browser_kbps`;
- the **action record**: the session's `browser.action` events, newest first
  (`GET /v1/scopes/{wg}/events?session=…&kinds=browser.action`), the newest ten beside the live view; "Show all" leads to the list page of
  the record, `/o/:org/t/:task/sessions/:session/record`, which reads 100 at a time while scrolling (§12.3c C3): time, tool and action, target, typed text (masked for passwords and for a typing that did not succeed), URL, title, result or error and notice, as
  text - no picture per action (ADR-085 amendment of 2026-12-12; an entry stored before carries `image` and
  `image_omitted`, which the client drops unread, `LEGACY_FIELDS`, and shows the entry like any other); live entries arrive as `browser_action` frames (not replayed on
  reconnect: the tab pulls the newest page again);
- the note that the free browser of the work VM (`workvm_browse` and scripts) is neither recorded nor live (E-09).


- Tabs: **Terminal**, **Chat** (outputs of this session only), **Children**, **Browser** (§5.4b, KOR-44).
  Children shows the ten newest sessions this session started itself (`GET /v1/tasks/{task}/sessions?parent=<session>&limit=10`), each with how many it started in turn, and "Show all {n}" with the hub's `total` leads to the list page of the task's sessions with only these (`?parent=<session>`, §5.3).
  The Terminal
  tab of a recorded terminal is gone with [E-46](../KONZEPT.md#e-46) (the session view shows the text log); the
  description below is kept as it was built, and its read-only rules (no input, the label) are removed by
  [E-52](../KONZEPT.md#e-52) (changed 2026-12-02): nothing forbids typing into a session's terminal any more.
- Terminal: `@xterm/xterm`, cursor hidden; selection + copy allowed.
  Size from the asciicast header (`cols`/`rows`, 160 × 48 by
  default); `addon-fit` scales the font to the container width; on narrow screens the terminal scrolls horizontally
  instead of reflowing (no resize is ever sent).
- Data: on open the newest page of `GET /v1/scopes/{wg}/events?session=…&kinds=session.terminal&before=…` (newest
  first, old-hub fallback, §2.3), live via SSE `terminal=<session>` (max 3 watched sessions); the view registers the
  session as shown.
  Chunks are applied strictly in `scope_seq` order; a gap triggers an ascending pull of at most 3
  pages before further rendering – a longer gap (or a `resync`) reads the newest page again.
  Chunk lists grow by push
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
  session with `not_running`); a session that is an orchestrator already says so.
  The dialog (loaded when it
  opens) asks for the session's keys, checks `device_sig` and the fingerprint under the device key of the verified
  platform log (`pairing_mismatch` otherwise), names the session, its device and the full access, says "It becomes one
  of your orchestrators.
  Your other orchestrators stay connected." (it names no orchestrator to replace, ADR-432), runs
  the pairing-tagged passkey ceremony and the confirmation of §8.3, sends the signed handover and waits for the
  session's claim (connected / failed).

### 5.5b Repositories (`/o/:org/repos`, [ADR-1035](../adr/1035-central-repository-overview.md) section 7 as [ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) sections 7 and 9 keep it)

The central repository overview, a page of the category "Tasks" for every member (no feature switch: ADR-1137 section 9
retired `repo_overview`).
The landing page reads `GET /v1/orgs/{org}/pulls/summary` and opens with two summary figures that no column shows - the
repositories blocked by a red `develop` or `staging` and the superseded pull requests, both the hub's -, the note of
every repository whose `develop` or `staging` is red (it holds no merge), the note of a reader that does not
read ("not configured" without the hub's GitHub App, "throttled until <time>" while GitHub holds it back), how many open
pull requests the user ignores (left out of every figure), and a table with one row per core repository - open,
drafts, conflicts, red CI, ready to merge, open issues, CI of develop / staging / main, the age or the error of the
newest read (a readable text per error code) or the reader's state - and the total row with the hub's totals, the one
place of the column totals (no figure repeats them).
The table has at most ten rows, which the hub filters and orders (`show`, `sort` and `limit=10` of the summary), and "Show all {n}" with the hub's `repos_total` leads to `/o/:org/repos/all`, the list page of all of them, whose orders by name and by open pull requests the hub makes too (`sort=name_asc`, `sort=open_desc`).
The chosen figure (`?show=blocked` or `superseded`) stands in the address and goes with that link; every figure stays that of all repositories.
The search opens the list page with its text (`#q=`, in the fragment, so no address log holds it): the hub takes no search text, and a search among the first ten rows would look like one of all.
The note of the blocked repositories names at most ten (`blocked_repos`) and with more leads to all of them (`/o/:org/repos/all?show=blocked`); the note of the reader is the hub's (`reader`).
A row opens `/o/:org/repos/:owner/:name` (a repository the hub names only by its alias does not link): the repository's
facts and its link to GitHub, and its pull requests of `GET /v1/orgs/{org}/pulls?repo=<owner/name>` (number and title
linking to GitHub, author, head → base, class, CI, review, the age of the last change, the task linking to its page
where the hub names one) with the filters class, author and "without task", which the page sends to the hub
(`class`, `author`, `task=none`), and the switch to the release pull requests (`release=1`).
The filter `counted` (`counted_as`) lists exactly the pull requests a count of the overview page of the GitHub owner
counts (§5.6c), the ones the user ignores included; the switches for release and ignored ones are not shown with it,
nor is the number of open ones in the facts, which leaves the ignored ones out.
A red branch names its causes in a word each below its ring in the table, with since when it is red, and the page of the repository has the card "State of the branches" ([ADR-4679](../adr/4679-the-hub-names-a-red-branch-with-its-cause.md)).
The card shows each branch the hub judged with its state and since when, and for a red one each cause with its reason, the first red commit, the last commit without it and the pull requests in question.
Where the hub does not know a commit or the pull requests, or no commit brought the cause, the card says so.
Each cause also says where its repair stands ([ADR-4983](../adr/4983-the-hub-orders-the-repair-of-a-red-branch.md)): its state with the reason, since when, the attempt, and the links to the task, the measuring runs and the pull request.
An ordered repair whose session still waits for its start after ten minutes says so as its reason, and a measuring run whose new results wait in its open pull request says that it waits for the merge.
The table names that state in a few words behind the cause, and the list page shows the same line per cause above its rows.
Each branch shows one state everywhere, the hub's last verdict, so a red branch stays red while a new commit is still being checked; only a branch without a verdict shows the checks of its newest commit.
The card names at most ten red checks, rows and pull requests of each cause.
With more, "Show all {n}" with the hub's number leads to the list page `/o/:org/repos/:owner/:name/branches`, narrowed to that branch, cause and kind; it reads the summary of this one repository with `evidence=all`.
Above its list that page names each red branch of the chosen filters with since when it is red and each of its causes with its reason and since when, whether or not a check, a row or a pull request stands behind it.
A branch without a verdict whose newest commit failed stands there as well, with that state and without a time or a cause.
Where a red branch of the chosen filters has none of the three, the list says that it is red without one; it never reads as if nothing were red, nor as if a green branch were.
Where the hub counts more rows than it keeps by name, the list page says how many it names.
When a filter changes, the rows of the filter before go at once: the list says that it reads until the hub answered.
The author is typed by name, because the page reads only a part of the pull requests and so cannot offer every author to choose from.
The page shows the first five of them (`limit=5`), since more rows below the facts and the filters exceed the height of C2, and "Show all {n}" with the hub's `total` leads to their list page `/o/:org/repos/:owner/:name/pulls` (§12.3c C3), which keeps the filters and reads the hub's pages of 50 after `next` while scrolling.
The search stands on the list page: "Search a pull request" in the head leads there however few there are, and an address with a search text (`#q=`) goes on there with its filters.
Its orders are the newest number first (the hub's), the oldest first and the last change first (`?sort=oldest`, `?sort=updated`).
The hub counts up to 1,000; above that the link says "Show all, more than 1,000".
A live frame reads the pages the list holds again and shows them at once, so the reader keeps the place.
The user's own ignore list (ADR-1035 amendment 1): "Ignore" and "Unignore" on each pull request
(`POST /v1/orgs/{org}/pulls/ignores`, `POST .../ignores/{id}/remove`) and "Show ignored" (`ignored=1`), which lists only
the ignored ones.
Every frame `pulls` of the org reads the pages again; the pages compute no figure (owner rule 2026-12-10).

The measuring runs ([ADR-2852](../adr/2852-the-hub-measures-develop-every-night.md)) have their page `/o/:org/repos/measuring`, which the head of the landing page links.
It reads `GET /v1/orgs/{org}/measuring-runs` and again on the frame `pulls` with `measuring`, which the hub sends when a standstill of a run begins or ends.
It also reads it every 20 s while it is visible, since the hub sends no frame for the other changes of a run (a defect against [E-105](../KONZEPT.md#e-105)).
The page itself reads that first page alone; its list page also reads an older page again that shows a run under way.
A run shows its repository, its state, who or what started it, the counts of its VMs and values as the hub has them, why it failed and the link to its pull request.
A run that stands still also says since when nothing moved it, when the hub noticed, and why, in the tone of a warning (`stands`, ADR-2852 point 20).
While the hub cannot record that, the run says so with since when, in the same tone, and shows the code of the error on demand (`stands_failed`).
The hub reads the reason that one time, so its sentence is in the past tense and stands behind that time.
A reason without a sentence of its own says so and shows its code on demand.
The line of the setting shows the task, the share of memory that stays free and how many VMs with how many cores run at the same time, on one device and in all; an admin changes them in its dialog, which offers the defaults first and refuses a number outside its range.
The dialog sends the task and only the numbers the admin changed since it opened, so a number somebody else changed meanwhile stays; the page then shows the setting the hub answers.
The page shows the five newest runs, and "Show all measuring runs" leads to their list page `/o/:org/repos/measuring/runs/all` (§12.3c C3); the hub names no total of the runs, so the link names none.
It has no opening summary (§12.3c C14): the newest runs with their counts are the summary, and the hub sends no figures over all runs.
On the desktop the repositories stand in two columns, so that the page keeps the height of C2 with seven of them.
The list page has the search, the filters repository and state and the orders newest first and repository, all over the runs read so far; the next ten come while scrolling.
An administrator of the organization starts a run of one repository or of all, stops one that is under way and does not publish yet, and changes the setting, each in a dialog; a start says for each repository whether a run began, one was under way already, or why none began.
The dialog of a start says that its VMs are billed to the task of the setting, and what a start gave is said until the newest runs show the end of that run.
Until the setting names a task no run can start, at night or by hand, and the page says so.
Beside the repositories, on the phone below them, stand the three newest nights in which a measured repository got no run, each with its repository, its date and the reason in a sentence; without such a night the page has no such card.
"Show all nights without a run" leads to their list page `/o/:org/repos/measuring/nights/all`, with the search and the filters repository and reason over the nights read so far.
Its orders are the newest first and the oldest first, both the hub's over every night, and each brings its own further pages (`nights_sort`, 03-api.md §4.22); a hub from before the second one offers none to choose.
The page states no number of the nights, because the hub names none ([E-101](../KONZEPT.md#e-101)).
Below them stand the values of develop that wait for a person (`given_up`), only while there are some: the three that are too old first, each with its list and its repository.
One whose new value waits for its merge has the link to the pull request and the deadline of the merge, also once that has passed; one the hub starts no further run for has the time from which it is too old, the number of tries and why the last one failed, or that no run can start because the hub refused a list of the repository or could not read them.
The card and the list page read these rows again on the live frame `pulls` with `measuring` and after the live channel reconnected.
The times are relative, and a click or tap shows the exact one.
"Show all {n}" with the total of the hub leads to their list page `/o/:org/repos/measuring/given/all`, with the search, the filters repository and kind and the orders too old first and repository, all over the rows read so far; the next ten come while scrolling.
A run of the hub between the nights says that it renews values soon too old, and the line of the setting names how many hours before that the hub measures a value again.

### 5.6 Pull requests and "Fix conflicts" (KOR-48, ADR-084)

- **Links.**
  A pull request belongs to a task through a link: the device registers one after
  `github.create_pull_request`, a person links one by its address.
  `GET /v1/workgroups/{wg}/pr-links` (`?task=` for
  one task; newest first, 100 per page, the next one while scrolling) lists `{epoch, tag, sealed, task_id, session_id, linked_by,
  outcome, outcome_at}`; a row without `outcome` and `outcome_at` (the form before contracts/changes/PR-LINKS.md) is
  refused; the browser opens `sealed` with the workgroup key of the row's epoch, bound to the row's workgroup, epoch, tag,
  task and origin (`device:<session_id>` / `user:<linked_by>`), and recomputes the tag (04-crypto.md §4.11a).
  A
  row without a body (older runner), without the epoch's key or whose body does not open is shown as "Pull request
  (details unavailable)" with its task (`core/pulls/links.ts`).
- **State.**
  The state of a pull request comes from the hub alone, never from a device (ADR-1316 work package P2): the summary
  of the organization (`GET /v1/orgs/{org}/pulls/summary`, the core repositories the hub keeps with their
  `read_error`) and the hub's row of each pull request (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`,
  ADR-1137), with every pull request of the view batched into one read (≤ 50, one batch at a time,
  `core/pulls/status.ts`).
  A pull request of a repository the summary does not name takes its state from `GET /v1/orgs/{org}/pulls/states`
  (`core/pulls/hubState.ts` `readOthers`): the open pull requests of the core repositories and of every other repository
  of a GitHub owner with an active webhook into the hub, in pages of 100 (`?after=`).
  The client reads that route only for such pull requests, ends once it found each of them or read the last page, and
  reads at most 100 pages; what it did not find by then is `unavailable`.
  A failed read of the route fails these pull requests alone.
  The platform starts no action on a pull request the route marks `display_only`: its state names no head repository, so
  the row offers no "Fix conflicts" and says why (`pulls.fork`).
  A row the hub answers with `fork: true` says that the hub starts no checks for a branch in a fork and what to do (`pulls.fork-checks`, contracts/changes/PR-LINK-FORK.md), in every list of rows, the task's tab included.
  An open page gets it with the live frame `pr_watch` (`fork: true`); a frame without it leaves the row's hint as it is.
  A pull request of a repository neither read names fails with `not_kept`, one of a repository the hub cannot read with
  that `read_error`, one without a row with `no_row`, and one the states do not list as open, in a repository the hub
  has read, with `not_open`; a merge state the hub does not hold as current is "Being checked".
  One the states do not list in a repository whose newest read failed (the reader `failing`) is `no_row`.
  A row of such a repository is that of the read before: it carries the reader `failing`, and the row says so in one
  sentence, as it does for a reader that is `throttled` or `not_configured` (`pulls.reader.failing`).
  The states name a repository the hub cannot read to an admin of the organization alone, so any other member reads
  `not_kept` for its pull requests.
  Rows show open /
  draft / merged / closed and, for an open one, "Conflict" (`mergeable: false` alone), "Being checked"
  (`mergeable: null` – never "No conflict"; read once more after 10 s by itself, then "Check again") or "No
  conflict"; the link to GitHub (https only) and the task.
  `github_not_connected` offers "Connect GitHub" in the row
  (§8.1, E-05); other failures show their reason and "Check again".
  A failed read says "State not readable" in the row and its reason in the row's "Details" (ADR-796 C6), so ten rows of the landing page stay within three phone screens (C2).
  The hub's row names no head repository, so the row of a pull request that is not `display_only` takes the pull request's own repository as its head's (`core/pulls/checks.ts` `fromHub`) and offers a conflict of a pull request from a fork as fixable.
  This is a declared limit (ADR-1316 P2): the session of the linked task finds out when it pushes.
  A link the hub knows as merged or closed (its
  `outcome`, reported by the device that registered it; [KONZEPT E-58](../KONZEPT.md#e-58)) is shown as "Merged" /
  "Closed" with the address on GitHub and is never read by itself (`core/pulls/view.ts` `displayOf`, `ended`);
  "Check again" still reads it.
  Every other row shows the merge state the platform keeps (`watch` of the row, ADR-608) at once, before the read of the hub's row answered (`kept`; contracts/changes/PR-LIST-OPEN.md): the row never waits for that read.
  A row reads the hub's row by itself (`core/pulls/hubState.ts` `readStatuses`) only for a link whose kept state the hub does not call current ("Updating…" beside it), one without a kept state, a kept conflict ("Fix conflicts" needs the pull request's own state) and a kept end of a link the hub stores as open again, which is no merge state (`readsByItself`).
  The read runs in the background and its answer replaces the kept state in the row as it arrives, while a failed read leaves the kept state with the failure's reason.
  When the platform's watch of a pull request (ADR-608) sees its state change, the hub sends the live frame `pr_watch` to the readers of the workgroup and the row shows the new kept state at once (`core/store/slices/pulls.ts` `frames`).
  The hub sends the same frame when it writes a closed task's link from its own reader (ADR-608 amendment of 2026-12-22); the row takes it like any other.
  This holds also over an older answer of the hub's row: a kept state of another `checked_at`, from the frame or a reloaded list, wins over the answer (`supersede`), and the row reads anew only as above.
  The state the hub stored of the link (contracts/changes/PULLS-LINK-STATES.md) wins over every answered read, whichever view asked for it: a read that found an open link merged or closed, an ended one open or ended otherwise, and any read of an unknown one count as none (`displayOf`), and a changed stored state supersedes the answer given before.
  A superseded answer counts as none, so a link opened again shows "Open" also while the platform still keeps its end.
  An ended link shows its stored end also over a superseded answer of that same end.
  The merge state kept beside a stored end or an unknown state never shows, also not while a read runs: the row then says that it is being checked.
  An end (`merged`, `closed`) the frame brings after the row was loaded shows at once over the stored state "open" or "unknown" of that row, until the hub's next row of the link replaces both (`PullWatch.live`).
  Over a stored end only a merge does so, over "closed": a stored merge is final (contracts/changes/PULLS-LINK-STATES.md).
  It is a value the hub stored and sent, no derivation of the client: the frame carries no stored state, and only an end the row was loaded with is no newer than the stored state beside it.
  Every list and figure of a workgroup's links on the screen is read again at the live frame `pr_links` (contracts/changes/PULLS-LINKS-FRAME.md), which the hub sends once it stored what they answer now, and after every new connection of the live channel (`core/pulls/queries.ts` `watchQuery`).
  The first read begins with the frame, at most four lists at the same time in the order they came onto the screen (`READS_AT_ONCE`) and as many pages as each holds; what arrives while it runs is one more read after it, and no timer has a part in it.
  So the last list of a view with one list per line follows after the longest reads, not after the sum of all: twelve lists whose reads take 100 ms each are all read after 300 ms instead of 1,200 ms (`web/tests/core/pulls/queries.test.ts`).
  The four are the bound of the workgroup, not of one trigger: the reads a frame began and the ones after a link, an unlink or a change of a link's person on the page itself (`rereadQueries`) share them, and a read that finds none free begins when one that runs has ended, in the order they asked.
  A read nobody needs any more holds none of the four: when its list leaves the screen or the person signs out while it runs, it gives its place back at once and its request is cancelled through the signed client (an `AbortSignal`), so the read after a change on the next page never waits behind the reads of the page before; its list is as it was before that read, neither "loading" nor failed.
  A read that rejects ends only itself: the reads after it go on.
  A list that left the screen while the ones before it were read is not read, and none is after a sign-out; both are looked at again right before each read begins.
  A row of a list always stands as the hub answered it, also over a frame `pr_watch` that arrived before or during its read: that frame leaves before the hub stored what it says and may arrive late, so it decides no order against a row.
  Lists share their rows, and each list keeps only its own newest read: among the reads of different lists the one that began later decides a shared row, so a slow first read of one list never puts an older answer over the row a later read of another list brought (`core/pulls/state.ts` `listPage`).
  Among themselves the frames `pr_watch` of a link are ordered by the kept state they describe: one whose `checked_at` is before that of the kept state the link holds is dropped whole, so a late close never shows a pull request that was opened again as closed; a frame without a kept state names no time and is taken (`core/store/slices/pulls.ts` `applyWatch`).
  What the hub stores after that answer, another kept state or another reason of an untold conflict included, is followed by a frame `pr_links` after its commit, and the read it begins shows it.
  The one exception is a newer time of the same facts, for which the hub sends no frame `pr_links` (contracts/changes/PULLS-LINKS-FRAME.md): `checked_at`, `told_at` and `text` of the watch, `since` of `untold`, and the times, the points left and GitHub's message of its `read`.
  A row read before such a commit keeps its older time until the list is read again for another reason.
  A read of a pull request that says something else than the stored state of its link has the lists of the workgroup read again once, and the label stays the stored one until they answer (`core/pulls/status.ts`).
  A link of an unknown state offers no "Check again": the hub has no row to answer with, and its stored state stays.
  A link whose address does not open shows the stored state and its reason as well, without a link to GitHub.
- **Fix conflicts** (users with `task:write`, only for a conflict in the same repository, never for a `display_only` pull request) posts the fixed platform
  instruction v3 without its reason line (ADR-1088 section 9: `core/pulls/instruction.ts`, one text with the hub's
  `agent_hub/autofix/instruction.py` and the tool's `agent_runner/github/fix_instruction.py`, kept equal by
  `tests/platform/test_fix_instruction_twins.py`) as an ordinary prompt to the linked task (`POST /v1/tasks/{task}/prompts`), so the task's own conversation resumes (ADR-072).
  After the send it
  records the person's request as the task's `asked` involvement (`POST /v1/workgroups/{wg}/pr-involvement`, ADR-650);
  a refusal of that record never fails the send.
- **Who worked on it** (ADR-650, `ui/pulls/Involved.tsx`, `core/pulls/involvement.ts`): in every row, on request,
  the tasks and sessions that took part in the pull request, the ten tasks that took part last
  (`GET /v1/me/pr-involvement?limit=10` with the tag under every epoch the browser holds, rows and links opened and bound
  like links) and "Show all {n}" with the hub's total to their list page, which reads on with `before`: one row per task with
  its title (the row's own task as "The linked task", its title stands in the row already) and one line naming each
  session that took part (and every main session) with kind, model and roles with their times - "Review 1", "Review 2"
  per reviewing session, "Pushed after a review" - then a person's entries and how many further sessions of the task
  took no part ("N more sessions of the task took no part").
  Rows and links that do not verify are counted, never
  shown; a task whose entries or sessions the hub cut says so; a failed read can be repeated.
  The number of a review and the time of the first one come from the hub, for a page does not hold every review.
  "Who worked on a pull request?" of the workgroup
  view shows the same for any pasted address, also of a pull request without a link, and says when no task or session
  of this workgroup worked on it (the tool's `pr show` reads every workgroup the person may read), or that the hub does
  not record it yet (the read answered `404`).
- **Auto-merge** (ADR-695 §10, `ui/pulls/AutoMerge.tsx`, `core/pulls/autoMerge.ts`): a row whose link carries the
  hub's `auto_merge` (`pr_link_auto_merge`; a hub before it sends none, a malformed one refuses the row) shows the line
  "Auto-merge: <state> – <reason>" exactly as the hub decided it - the state (waiting, merging, merged automatically,
  stopped) or, without one, the setting (on, off, by default), the reason of the closed list
  `enums/auto-merge-reasons.json` in the user's language (for example "pull request from a fork, a person merges it",
  "protected path, a person merges it – or the hub could not read every changed file at GitHub", "the checks are not green, or the hub could not read them at GitHub") and the refused attempts of the head.
  While the hub waits or has stopped, the line also says what comes next and who does it - the hub, the task or a person - for the reasons of `AUTO_MERGE_NEXT` (`pulls.auto-merge.next.<reason>`), and a draft names what holds it (ADR-695, addendum of 2026-12-31).
  Below `sm` the row says the state alone and its "Details" the whole line (§5.6 "Calm pages").
  `inherit` is the default since the owner decision of 2026-12-14 (ADR-695, "Owner decision of 2026-12-14: merge by default"): the hub merges the pull request once it is finished, since ADR-1276 only when its head is in a class that changes nothing in production, which the hub decides itself for every setting and mode (ADR-1316 P5, ADR-1276 addendum of 2026-12-16).
  A pull request a person's merge order covers needs no class (ADR-1433): the hub merges it on the mechanical conditions alone, and the link's `auto_merge` names the order (`merge_order`).
  A head in no class shows "Auto-merge: waiting – not eligible: <class_reason>" (`pulls.auto-merge.reason.not_eligible.why` with `pulls.auto-merge.class-reason.<class_reason>`, the hub's `class_reason`; without it the rule itself, `pulls.auto-merge.reason.not_eligible`).
  The line is left out for a link with the setting `inherit` only while the hub has it not in effect and gives no state (for example its task is closed or its pull request ended without the hub's merge); an open link the hub decides on always shows its state.
  Writers of the workgroup, and admins of the organization while the workgroup is not archived, get "Auto-merge settings" in the row of an open link, closed until asked for (C6): on,
  off or by default (the hub merges once the pull request is finished, if it is tests only, ADR-1276), the optional extra conditions (GitHub approvals of the head 0-10,
  at most 20 named checks one per line, a quiet time after the last push of 0-1440 minutes; an out-of-range field is
  named and nothing is sent).
  That an agent merges the release of develop into staging and a person everything else the platform does not merge, also every change of a protected path and every merge into the production branch, stands behind the i symbol beside the heading of the settings (C15).
  "Save" sends `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge {setting, conditions}` and
  the row shows the hub's answer; a refusal is shown in words.
  The browser computes neither `effective` nor the state
  (E-58); the agent tool's `pr auto-merge` and `pr show` set and show the same.
  The working mode itself is chosen in
  the task form's field "Working modes" like every mode of the catalogue (never preselected).
  The field's one preselection is `coordinator`, while the organization's setting `default_modes` names it (§8.6, [ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The default is a setting"): ticked, the person may untick it.
- **Conflict auto-fix** (ADR-1088 §§7, 8, 10 and 13, `ui/pulls/AutoFix.tsx`, `core/pulls/autoFix.ts`): shown only while
  the hub publishes the feature `auto_fix_conflicts` (`GET /v1/config`).
  The link rows carry nothing of it: after the list opens its links, every load of the list (and a pull request a
  person links) reads the auto-fix of their pull requests by repository and number,
  `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>%23<n>` with up to 50 pull requests per request, and holds no
  cache of its own.
  The hub answers in the order asked, `auto_fix` null for a pull request its central state does not hold; such a pull
  request, and one whose read failed, shows nothing of auto-fix.
  The row's second line shows one short state "Conflict auto-fix: <state>" exactly as the hub decided it (off, on and
  not in effect, instruction ordered, handed to the session, taken by the session, or blocked) and when it last fired.
  Behind "Details" (C6) a blocked state shows its reason and the step that unblocks it in the user's language, with the
  hub's install link of the platform's GitHub App on the fork's owner as a link only when it is `https:`.
  Writers of the workgroup, and admins of the organization while the workgroup is not archived, get the switch on/off in "Details" of an open link whose pull request the hub answered for;
  it sends `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix {setting}` and the row shows the hub's answer, a
  refusal in words.
  The browser computes neither `effective` nor the state (E-58); the agent tool's `pr auto-fix` and `pr show` set and
  show the same.
- **Feedback.**
  "Conflicts fixed, branch updated (merge commit …)" once the task's verified operation events hold a
  succeeded `github.push` to the pull request's head branch of a commit made by `github.commit` with `merge: true`
  (`core/pulls/fixed.ts`); the state is then read again until it shows the merge commit as head.
- **Review verdict.**
  "Review passed on …" / "Review rejected on …" with the short head from the newest succeeded
  `review.verdict` of the task on that pull request (repository and number of the device's result,
  `core/pulls/verdict.ts`); when GitHub reports another head now, the row adds that the verdict does not cover the new
  commits.
  Read from the same operation events as the feedback, no further hub request.
- **Where.**
  While the feature `pulls_one_page` is on, the workgroup's landing page leads to the overview `/o/:org/pulls` with its workgroup tabs (ADR-1516 section 9).
  The overview shows figures alone, and the sub-pages named here are the lists they lead to (ADR-1516 section 15).
  The workgroup view `/o/:org/w/:wg/pulls` with a workgroup bar (the default workgroup's is linked from the landing page `/o/:org/pulls` of the one entry "Pull Requests", ADR-1516 section 5),
  which lists the open pull requests of the workgroup (`GET /v1/workgroups/{wg}/pr-links?state=open`, PR-LIST-OPEN; the
  task tab lists all links of its task); its "Who worked on a pull request?" answers a pasted address first with who
  is responsible (`ui/pulls/Responsible.tsx`, `core/pulls/responsible.ts` `lookupPull`, PR-LIST-OPEN), from two pages of
  ten tasks of `/v1/me/pr-involvement`, one of this workgroup and one of all others of the organization the user reads.
  Each names, whatever its tasks, who may answer for the pull request (`made=1`, contracts/changes/LISTS-TOOK-PART-MADE.md).
  More than 200 key epochs go in the body of the `POST` of the same path, up to 1000, so none of them is missing from a list or its total.
  Past that the lookup and the deep link of a pull request read all epochs in several requests, so no link and no task that made it is missed (`readEveryPart`).
  They bring ten tasks in all: each request after the first asks only for what is missing to ten, at last for none (`limit=0`, contracts/changes/LISTS-TOOK-PART-SORT.md).
  An opened row reads them one request after the other, the newest epochs first, each asked only for what is missing to ten tasks (`readFirstPart`).
  Of a task several answers name, the row of the newest epochs counts; its sessions stand in the hub's order, then those an older answer alone names.
  They name a total only where every task of each answer is known, and otherwise say that some may be missing and lead to the list without a number.
  A list page then leaves the oldest epochs out, says so, names no total and never says that there is no task, because the answers of several requests have no common order.
  The part shows the responsible task (number, title, link; the one that created the pull request, else a device's link,
  else a person's link, the oldest first) and person (the assignee, else who opened the task - an agent account shown
  as its person; without a name in the directory "a member of the organization" with the ID behind a copy control),
  then the first ten tasks of other workgroups that took part, with "Show all {n}" and the hub's total to their list page
  (`…/all?list=tasks&org=&without=<wg>`, `ui/pulls/OthersAll.tsx`), which holds the responsible task as well and reads on
  while scrolling, the task that took part last first or the other way round (`?sort=oldest`, the hub's order over
  every task it reads for the total, never the browser's over the pages read so far); then who worked on it in this workgroup, the first ten of their own list, whose list page has the same two orders.
  A
  person that cannot be resolved is said in words with the request to report it (one catalog text per reason), never
  as unknown or as a code; no linked task is said so,
  the page "Pull requests" of the category "Tasks" (its sub-navigation; on phones the bar's Tasks, then the
  sub-navigation, ADR-642); the task tab "Pull requests"; in the situation view
  (§4.0) an entry whose task has links shows a compact line per pull request with "Fix conflicts" (states read only
  for the entries on screen): the first three, and with more "Show all {n}" to the task's tab "Pull requests".
  Whether a task has links, and how many, the hub says on the task row (`pr_links`,
  `pr_open`): the entry loads only its task's own links (`?task=`, again when either number changes, so a link that
  ended shows its outcome at once) and never reads the
  links of the whole workgroup to filter them (`ui/screens/home/PullLine.tsx`).
  A link past the bound of ADR-608
  shows the hub's `untold` on its line: why its conflict was not told to the agent, or why nobody read it, in the
  catalog's words, and since when (the first report of the conflict, the last read, or the link's creation, as the
  hub's `basis` says) - the reason the attention text of `blocked/conflict_untold` points to; the frame `pr_watch`
  sets or clears it live.
  An entry whose record is `blocked/conflict_untold` loads its task's list also without a
  link of its own: the list then holds the closed task's link the task works on (`watching_task_id`).
  "Paste a pull-request address" (`https://github.com/<owner>/<repo>/pull/<n>` or
  `<owner>/<repo>#<n>`, writers) looks the pull request up under every epoch the browser holds first: a linked one
  is shown with its task and nothing changes; else `POST /v1/workgroups/{wg}/pr-links` under the current epoch.
  A
  person's link can be removed ("Unlink"); a device's link stays.
- **Calm pages** (rule E-70, ADR-796, calm pages WP-6; `ui/screens/pulls/`, `core/pulls/order.ts`).
  The workgroup view is a landing page: the heading with its explanation behind the i symbol (C15), "Link a pull request" as one control that opens the form in a dialog (the task chosen with a search over the titles), the workgroup bar, the summary, the first ten rows and "Show all {n}".
  The summary names the open pull requests of the workgroup, those with a kept conflict, those past the bound of ADR-608 (`untold`), those whose auto-merge waits and those older than 24 hours.
  The last one says "should be 0" and is in the bad tone while any (contracts/changes/PR-AGE-RESPONSIBLE.md).
  The figures are the hub's `counts` over every open pull request of the workgroup - its counted link only, one per pull request linked under several key epochs (contracts/changes/PR-LINK-SAME.md) - (the first page of `GET …/pr-links?state=open`), each a link to the full list with that filter set (`?age=stale` for the last).
  "Open" is a pull request the hub knows as open: a link whose state it does not know is in no figure of the open ones and in no open list, but in the hub's list `state=unknown` with its reason (contracts/changes/PULLS-LINK-STATES.md).
  The client counts nothing itself (rule E-58): from a hub before `counts` the figures are "–".
  While the hub sends `stale_people` (the feature `pulls_stale_by_person`, contracts/changes/PR-STALE-BY-PERSON.md) and any pull request is older than 24 hours, "By responsible person" stands directly below the figures, closed until asked for (C6; `?people=1` opens it, `ui/screens/pulls/StalePeople.tsx`).
  Opened, it is a compact table of the first ten persons with the number of their open pull requests older than 24 hours, in the hub's order (the most first); the numbers of all persons add up to the figure.
  When there are more than ten persons, "Show all {n}" leads to the sub-page `.../pulls/people` (`PullsPeopleScreen`, C3/C4).
  A person is named as the rows name them, never by an ID, and leads to the full list filtered to their pull requests older than 24 hours (`?age=stale&person=<user>`).
  The sub-page `.../pulls/people` is the sub-page shell (`FullListPage`, list `pulls.people`) with every person of the hub's `stale_people` as sent, a search over the names and the orders "Most first" (the hub's order) and "By name" (`?sort=name`).
  While `pulls_one_page` is on it shows the persons in the hub's order only and offers no other.
  An empty `stale_people` makes it say that no person has an open pull request older than 24 hours; without `stale_people` (the feature off, an older hub) it says that the breakdown is not available and leads back to the pull requests, and states nothing about the persons.
  While the hub has a further page the way on is "Show all pull requests" without a number.
  The rows stand in the order "needs action first": a kept conflict, then past the bound, a stopped auto-merge, a link without a known state, the clean ones and the ended ones, the hub's order (newest first) within each; the order reads only the hub's fields, so it never moves while the rows read their state.
  "Merged, reviews or fixes pending" stands below the list and leads to the sub-page `.../pulls/obligations` (ADR-1153 decision 8): a merged pull request is no open one, so the open list never holds it, and that sub-page reads the hub's own list of the links whose merge obligation is open (`GET …/pr-links?state=obligation`).
  That sub-page shows each row with its words "Merged, review pending" or "Merged, fix pending" and a search over `owner/name#n`; further pages come while scrolling.
  While `pulls_one_page` is on it has the orders "Newest first" (the hub's order) and "Oldest first" (`?sort=oldest`), which the hub makes as well (`sort` of the request); further rows come while scrolling in both.
  The approval keys of a production release stand in the dialog of the card "Production release" and in the release pull request (ADR-1821 section 2): "Details for an operator" shows the first ten, the sign-in passkeys first; these pages and the approval page of a deploy request read no more than ten (`limit=10`).
  While the hub has a further page, "Show all" without a number leads to the sub-page `.../pulls/release-keys` (`ReleaseKeysScreen`, list `release.keys`, C3/C4); the hub names no number of all keys, which would cost work that grows with them (03-api.md section 4.1b).
  That sub-page and the one of a deploy request show every key with a search over the fingerprint and the orders "Sign-in passkeys first" (the hub's order) and "By fingerprint" (`?sort=fingerprint`).
  A key is named by its kind and its fingerprint on every page, never by a number: the order follows the last use of a passkey, so a number would change.
  The hub stores no fingerprint, so the browser computes and searches it and needs every key: the page reads them one page of 100 after the other, the exception of §12.4 for a list the hub cannot search; one page holds the keys of nearly every person.
  While a further page follows, this list and that of the deploy request say how many keys they have read so far; without a key that can approve, both say why with the sentence of the approval pages.
  What an operator does with a line stands behind the (i) of "Details for an operator", of that sub-page's heading and, on the approval page of a deploy request, beside its link "Show the allowlist lines of your keys" (C15).
  Its quiet button "Use this key for approvals" on each row chooses that key: the release section and the approval page of a deploy request then read with `first=<credential ID>` and offer it before the others, so a key beyond the first ten approves as well.
  While the person has more than one key, the release section names the key its button asks for, for the first approval and for "Approve again" alike, and links the button to that name (`aria-describedby`), as the approval page of a deploy request does; it offers "Use another key" only while there is another one to approve with.
  The choice is kept in the memory of the tab only and ends with a reload or the sign-out (`core/store/slices/approvalKey.ts`); the way back leads to the page the person came from when the link carried it.
  On the approval page of a deploy request the same link leads to that page's own sub-page `/deploy/:target/:request/keys`, which shows the allowed-signers line of every key as well and signs with any of them.
  A key that signs there is the chosen one once the mailbox holds its signature; a cancelled, refused or failed step leaves the earlier choice as it is.
  That approval page lists each key once: its "Approval keys" links to the sub-page for the allowed-signers lines instead of listing the keys again.
  "Who worked on a pull request?" stands below the list, closed until asked for (C6).
  While the workgroup is being unlocked for the user (ADR-058 §2) both pages show that line in place of the list and offer no "Link a pull request", because a link is sealed with the key of the current epoch.
  The full list `.../pulls/all` is the sub-page shell (`FullListPage`) with the same rows, a search over `owner/name#n`, four filters and three orders; further pages come while scrolling.
  While `pulls_one_page` is on, the hub filters, orders and counts it: the page shows the total the hub stored for exactly its filters, no number where the hub stores none (the answer then has no `total`), and it never counts its rows.
  It then says how many linked pull requests have an unknown state, as a link to `?held=unknown`, which lists them with their reason (`state_reason`) and the filter "Why" (`?reason=not_core|not_tied|not_read_yet|read_failed`); they stand in no list and no figure of open pull requests (contracts/changes/PULLS-LINK-STATES.md).
  The filters are "Age" (`?age=stale`: older than 24 hours, the hub's `stale`), "Responsible" (`?person=mine|nobody|<user>`), "State" (`?state=conflict|untold|checking|clean|unknown`) and "Auto-merge" (`?auto=waiting|merging|stopped`).
  "Age" stands in the bar, the other three behind "More filters"; a filtered list is an address that can be kept and sent.
  The orders are "Newest first", "Oldest first" (`?sort=oldest`) and "Needs action first", by the time GitHub opened the pull request (`opened_at`), else the link's `created_at`.
  While `pulls_one_page` is on "Newest first" is the default and the other is `?sort=need`; with it off "Needs action first" is the default and the other is `?sort=newest`.
  While a filter or "Oldest first" is set the page reads every page of the open list (only open pull requests), so a figure and the filtered list it leads to agree and the oldest pull requests are among the rows.
  After a link or an unlink on the page it reads the hub's figures anew (the first page of one row); the client computes no figure.
  Every pull request has one responsible person, the same concept as a task's (`core/pulls/person.ts`, `core/tasks/people.ts`).
  It is the person a member set for the link by hand (`assignee_id`), else the task's `assignee_id`, else the signed opener of the task; "nobody" only when it can never be known.
  The hub's rule, while it sends the person of each row, takes the task's `owner_id` (an agent read as its user) in place of the signed opener and always names a person.
  While the hub sends the person of each row (`person_id`, PR-STALE-BY-PERSON) the row shows that person and "Responsible" filters by it, so a row, the filter and the table of the landing page agree; the client then applies no rule of its own to the row.
  While the hub has the feature `pulls_stale_by_person` on every row has a person, so "Responsible" offers no "nobody".
  Such a row shows the hub's person as of the read of its list; a change of the person of its task shows there only when the list is read again, while a change of the link's own person on the page takes the answer's `person_id` at once.
  While "Responsible" is set the page reads the task rows and openers of every loaded link without such a person, so the filter takes every loaded row.
  While the hub sends `stale_people`, the page reads the hub's figures anew after a change of the person by hand (`refreshCounts`); without them it reads nothing more, because the counts do not change with a person.
  A row has the same four columns as a row of `/o/:org/pulls/open`, and its actions after them (`ui/pulls/columns.tsx`, ADR-1516 section 15): the pull request, "State and what blocks it", "What happens next" and "Opened"; on a phone they stand below each other in this order.
  The first column holds `owner/name#n` as the link to GitHub, the title, the author, the task and the responsible person; the task is left out in the task's own tab.
  Its title opens "Details", and below them stands what asks for a step.
  The second column holds the state in words with its tone and the conflict state; for a pull request of unknown state the reason in words, and after a failed read the kept state with the error, which wraps inside its column.
  Below them in the same column stand the hub's reader when it is not `ok` (`ReaderLine`: throttled by GitHub until a time, or without the hub's GitHub App, so the row is the hub's last read), the migration check in one sentence and the review verdict.
  The third column holds the auto-merge line, without its reason where the second column says the same one already; the fourth says "Opened …" only where the hub says that the time is GitHub's (`opened_known`), and "Linked …" else.
  Every state word, check and error text wraps inside its column, at every width.
  A link the hub stores as `ended` shows as merged or closed, never with a merge state kept from before.
  After "Link a pull request" the form says that the lists show the pull request once the hub has stored its state, among the open ones or under "State unknown".
  The actions are "Fix conflicts" as the one primary button, and "Check again" with "Unlink" apart (danger tone, C13) in the row's menu.
  "Details" holds who opened it, the responsible person by hand, the auto-merge settings and "Who worked on it"; the task tab shows the same rows.
  The responsible person by hand is offered to users who may write in the workgroup: "As the task" or a member (`PUT …/pr-links/{epoch}/{tag}/assignee`, `task:write`).
- **Volume** (ADR-086 §1): the landing page and the task's tab show the first ten rows, and "Show all {n}" leads to the list page (§12.3c C3).
  The rows of the list pages are windowed lists (lists `pulls` and `task.pulls`, rows added per move; only rendered rows read their state) over the hub's cursor pages, read while scrolling.
  A list page renders at most 100 rows (`.../pulls/all` for the workgroup's), since a pull request row is heavy (`PULLS_MAX_ROWS`, ADR-086 §1 "Weight, not only rows"): 175 rows measured 6 515 elements, over the page budget of 6 000 (KOR-35).
  The task's tab "Pull requests" has the same window, moved by 25 rows (`PULLS_STEP`): 200 of its rows measured 7 436 elements.
  A situation-view entry names at most 3 links of its task and counts the rest of the hub's `pr_links`
  with a link to the task's tab; the task choice of "Paste a pull-request address" offers the first page of the workgroup's tasks (50).
- Test IDs: `pulls.screen`, `pulls.level`, `pulls.item` (`data-pull`, `data-state`, `data-conflict`), `pulls.state`
  (`data-at`: the hub's time of an outcome),
  `pulls.conflict`, `pulls.github`, `pulls.task`, `pulls.fix`, `pulls.fix.sent`, `pulls.recheck`, `pulls.fixed`,
  `pulls.fork`, `pulls.fork-checks`, `pulls.connect`, `pulls.unlink`, `pulls.unavailable`, `pulls.more`, `pulls.link.input`,
  `pulls.link.task`, `pulls.link.submit`, `pulls.link.created`, `pulls.link.exists`, `pulls.link.invalid`,
  `pulls.list`, `task.pulls`, `attention.pull`, `attention.pulls.more`, `attention.fix-conflicts`; calm pages WP-6:
  `pulls.summary` (`.figure.<id>`, `.link.<id>`, `.show-all`, `.remainder`), `pulls.actions` (`.more`, `.destructive`),
  `pulls.details` (`.toggle`, `.panel`), `pulls.migrations.summary`, `pulls.link.open`, `pulls.link.sheet`,
  `pulls.link.close`, `pulls.lookup`, `pulls.all` (`.title`, `.back`, `.count`, `.sort`,
  `.rows`); PR-AGE-RESPONSIBLE: `pulls.age` (`data-at`, `data-kind`: `opened` or `linked`; `.time`), `pulls.person`
  (`data-person`: a user, `pending` or `unresolvable`; `data-own`), `pulls.person.change`, `pulls.person.select`,
  `pulls.person.saved`, `pulls.person.error`; PR-STALE-BY-PERSON: `pulls.stale.people`
  (`.toggle`, `.panel`, `.overview` with `.show-all`, `.table`, `.link` with `data-person`), `pulls.people` (`.title`, `.back`, `.count`,
  `.sort`, `.rows`, `.row` with `data-person`, `.link`, `.number`, `.none`, `.empty`, `.unavailable` with `.back`);
  ADR-650:
  `pulls.involved.open`, `pulls.involved` (`pulls.involved.task` with `data-task`, `pulls.involved.own`,
  `pulls.involved.task-link`, `pulls.involved.line`, `pulls.involved.none` with `data-older`, `pulls.involved.overview`,
  `pulls.involved.truncated`, `pulls.involved.unverified`), `pulls.involved.loading`, `pulls.involved.error`,
  `pulls.involved.lookup` (`.input`, `.submit`, `.invalid`), the list page `pulls.involved.all` (`.back`, `.title`, `.rows`, `.empty`, `.failed`, `.retry`);
  the list page of a task's pull requests `task.pulls.page` (`.back`, `.title`, `.rows`).

### 5.6a CI (`/o/:org/t/:task?tab=ci`, one head: `?tab=ci&run=<run>`, [ADR-691](../adr/691-ci-check-page.md))

- **What.**
  The checks of `.agent/ci.json` that the platform's own CI ran for the task's pull request heads
  (spec 16 §18.1): one block per head (run), newest first, with repository, number and the first 12 characters of the
  commit, the run's state (red as soon as one check is red, green only when every check passed, else in progress) and
  when it was queued; per check its name, state ("Waiting for Review 1", queued, running, passed, failed, timed out,
  cancelled, error, superseded) with the reason, exit code and test counts, start, duration and "Open log" once it
  ended for a log stored before 2026-12-12 (the log viewer of §5.2, text only, one page at a time);
  a check since then names only the size of its output and says "Full log not kept by the hub" (§5.4a).
  A red check (`failed`, `timed_out`, `error`) whose event carries `tail` shows it in a closed `Disclosure` "Why it
  failed (last 8 KiB of the output)" / "Warum es fehlschlug (letzte 8 KiB der Ausgabe)": the last 8 KiB of its output
  with secrets masked by the runner, as text in a `<pre>`, and its check ID only behind the copy control of
  `NameWithId` (C9) (`FailureTail`, `data-testid="ci.check.tail"`; ADR-080 clarification of 2026-12-16); an event
  without the field shows nothing of it.
  There is no live log: a running check shows "After
  the end".
  An ended check that names its job (`job_id`) also offers the job's memory and CPU timeline below its row
  (JOB-TIMELINE, 08-monitoring.md §4.1), like the card of a test run (§5.4a): the tab is the check's one place for it.
- **Source.**
  The runs as the hub lists them, newest first by their ID (`GET /v1/tasks/{task}/ci-runs`, `core/ci/runs.ts`), ten a page with their newest 20 events each; the older events of a run follow from the events route, since a run is known only with the states of all its checks.
  The verified, decrypted events are what the page shows (`core/ci/checks.ts`); the live channel adds later states, and a run that begins meanwhile has the list read again.
  A
  body that does not follow `body_ci_check` is left out; a later body of a run that names another head is left out.
  A run shows its state only once every one of its events was read and verified, since a check that is missing may have failed.
  Until then the page says "Being read…" / "Wird gelesen …" in its place (`data-state="reading"`).
  After a failed read, for a run with more events than the page reads, and for one with an event that does not verify or is left out, it says "Could not be read in full" / "Konnte nicht vollständig gelesen werden" (`data-state="unread"`).
  An event whose header is missing or names no usable run may belong to any run of the task, so while the page holds one it shows no state of any of them.
  The same holds for an event the live channel adds: while it is being checked the run is being read, and one that does not verify takes the state away; one that names another kind or task has no effect.
- **Waiting for a device** (contracts/changes/CI-WAITS.md).
  Above the runs a card names the checks of the hub's own queue that no device has yet (`ui/task-tabs/ci/Waits.tsx`, `core/ci/waits.ts`): no event tells of them, and their public check run says nothing about the devices.
  Checks of one run that wait since the same time for the same reason are one entry: pull request and commit, the names with their cores, since when they wait, why, and each device of the workgroup by its name under the first point it fails on.
  "Why" is the last stored judgement, that no device could take it, with its time and never as a fact of now, that it stands behind an earlier check or that other placements went first, each since when, or that no judgement of the devices is stored: before the first round, and after a device gave the check back.
  The tab shows the first ten checks of the queue, the address of one run the first ten of its own (`waiting_run`), and with more "Show all" leads to the list page `/o/:org/t/:task/ci/waiting`, which keeps the run (`?run=`).
  The link and the page state no number, because the hub stores none of a queue that moves on ([E-101](../KONZEPT.md#e-101)).
  That page has one row per check, ten a page while scrolling, with a search over pull request, commit and check, always in the order of the queue, which the hub makes.
  The list (`waiting` of the runs' route, read as `?limit=1&events=1`) is read on opening, at every live frame `ci_waits` of the task and after a reconnect; a failed read keeps what was read and offers "Try again".
  While every check of a run waits, its address shows this card in place of "not known".
- **One head.**
  `?tab=ci&run=<run>` (a UUIDv7; anything else is ignored) shows that run alone with "All runs of this
  task"; the CI controller gives this address to every status of the head's checks (`agent/ci` and each
  `agent/<name>`).
  An unknown run says so.
  A restarted controller follows a head again under a new run of the same device (a run of another device never replaces one).
  The hub cannot tell such runs apart, since the head is sealed, and counts both: so the list shows every run it counts, and the older one says that it was replaced and links to the newest (`ci.run.replaced`, `ci.run.newest`).
  A run reached by its address reads all of its own events, and the newest event of each run after it to find the one that replaced it: at most the 80 newest runs of the task, beyond them it says nothing of a newer run.
- **Untrusted content.**
  Repository, check name, commit and codes are checked against the contract's patterns and
  closed lists; everything is rendered as text, nothing from a pull request becomes markup or a link.
- **Volume** (ADR-086): the tab reads and shows the newest ten runs, and "Show all {n}" with the hub's number ("Show all, more than 1,000" beyond what it counts) leads to their list page (§12.3c C3), the windowed list `task.ci` (at most 50 rendered).
  The link stands also when none of the ten newest runs can be opened here: older ones may (`ci.unreadable`).
  That page reads ten runs at a time by the hub's cursor while scrolling, newest first or oldest first by the hub, with a search over the runs read so far.
  With the oldest first the run that replaced a shown one may stand behind the pages read so far: the page reads the newest event of at most the next 80 runs behind the last page it has loaded, and of none behind an earlier page.
  A run whose successor stands farther away shows its last state without a note of a newer run, until the page that holds the successor is read or the live channel names it.
  When only this read fails, the runs of the page stay as they are, without such a note and without an error.
  The checks of one run are at most 20: a run shows its first ten, and "Show all {n}" leads to the list page of its checks.
  The view type of the UI health report is `task.ci` (`contracts/enums/ui-views.json`); the
  volume gate measures the tab and its three list pages (`e2e/volume/task-tabs.spec.ts`, one run per round of the volume task).
- Test IDs: `task.ci` (`data-status`), `ci.runs`, `ci.run` (`data-run`, `data-state`), `ci.run.head`, `ci.run.state`,
  `ci.run.open`, `ci.run.replaced`, `ci.run.newest`, `ci.all`, `ci.check` (`data-check`, `data-state`, `data-failed`), `ci.check.state`,
  `ci.check.reason`, `ci.check.exit`, `ci.check.summary`, `ci.check.started`, `ci.check.duration`, `ci.check.log`,
  `ci.loading`, `ci.empty`, `ci.failed` (the shared `LoadError` of §12.6 with its "Try again"),
  `ci.runs.overview` and `ci.checks.overview` (`.show-all`), the list pages `ci.runs.all` and `ci.checks.all` (`.back`, `.title`, `.rows`),
  `ci.checks.reading` (`data-state`: `reading`, `unread`), `ci.waits` (`.list`, `.overview.show-all`, `.failed`), `ci.waiting.all`, `ci.wait` (`data-run`, `data-why`),
  `ci.wait.head`, `ci.wait.checks`, `ci.wait.why`, `ci.wait.devices` (`data-reason`).

### 5.6b Deep link of a pull request (`/github/:owner/:repo/pull/:number`, PR-DEEP-LINK)

- Purpose: the address of a pull request on GitHub with the host of the platform (`https://agent.dfx.swiss/github/DFXswiss/agent/pull/1526` for `https://github.com/DFXswiss/agent/pull/1526`) opens the overview of exactly that pull request inside the app.
- Address: owner, name and number follow the rules of a pasted address (§5.6, `parsePullAddress`); owner and name are compared without case, the static segments are matched without case, and a trailing slash is accepted.
- A malformed address (a name GitHub would not allow, a number with a leading zero or beyond the tag's bound) shows "This is not a pull request address" in the frame of the error pages (§12.6) with the way into the app of "not available" and reads nothing.
- Sign-in: the route needs the unlocked identity (`ui/shell/guard.ts`); a locked or anonymous browser goes to `/login?next=<the address>` and comes back to it after the sign-in or the unlock.
- Lookup: per organization of the user, independent of the selected one, one page of `/v1/me/pr-involvement` (ADR-930, LISTS-TOOK-PART-MADE) names the pull request's tag under every held epoch of every workgroup the user reads (`core/pulls/deeplink.ts`); every link stands on it, whatever its tasks.
  More than 1000 epochs are read in several requests (§5.6).
  Where tasks are missing, the page says so instead of naming the pull request one nobody took part in.
- Every read of the pull request itself on this page asks for the first ten blockers of its stored decision (`?blockers=10`); only their list page reads all.
- An organization whose log is not verified yet is verified first; one that stays unverified, is blocked or whose read fails is counted in one line with "Try again", and the other organizations are still shown.
- Every link of an answer is opened with the key of its epoch and counts only when its sealed body names exactly this repository and number; a link that does not open, has no body or names another pull request is counted as unverified and never shown.
- While the hub has `merge_requests` on, the card "Merge by the hub" of each workgroup that links the pull request is the first card of the page, above the links.
  What stands below loads meanwhile and is shown once these cards have their first answers, after 2 seconds at the latest (`MergeSections`).
  A card without its first answer by then keeps a fixed height from that moment on and scrolls inside, so what stands below never jumps.
- The card reads its answers again at once on each live frame `pulls` of the organization, after a reconnect and when the page becomes visible again (KONZEPT E-105); its read every 30 s is only the net for a lost frame.
- The card reads the newest merge of the pull request alone (`GET /v1/workgroups/{wg}/merge-requests?repo=&number=&limit=1`) and its newest ten transitions (`GET /v1/orgs/{org}/audit?limit=10`), newest first.
  While the hub has more, one link with their number leads to their list page `/github/:owner/:repo/pull/:number/merge-history/:org/:wg` (list `merge.history`).
  The hub counts them up to 1,000 (`total` of the audit); above that the link says "Show all, more than 1,000", and it names no number where the hub names none.
  That page reads on while scrolling and stays with the merge it began with, also when a new one starts meanwhile.
- On the release pull request `staging` -> `main` the card of the release shows at most ten entries of each part - its pull requests, checks, migrations and feature switches (`GET /v1/workgroups/{wg}/release-overview?repo=&number=&limit=10&conditions=10`) - and at most the newest ten steps of its rollout.
  Each part with more has one link with its total to the list page `/github/:owner/:repo/pull/:number/release/:org/:wg?part=` (list `release.brings`), the steps one to `/github/:owner/:repo/pull/:number/release-steps/:org/:wg` (list `release.steps`).
  Both show the steps in the order of the rollout, because they are numbered and each follows from the one before; the list page offers the newest step first as well (`?sort=newest`).
  Nothing is signed or confirmed on the card: a person signs and confirms only a list they see as a whole.
  The first ten of the thirteen lines of the release text lead to the page of the approval, `/github/:owner/:repo/pull/:number/release-sign/:org/:wg` (list `release.sign`), which shows every line with the approval's button above them.
  Its step `?step=checks` shows every open check with the one button that releases in spite of them and leads back to the text; that confirmation lives in the memory of the page and ends with a new head, a further open check or one that got worse.
  Its steps `?step=required`, `?step=approvals` and `?step=conditions` show every check GitHub requires, every approval given for the request and every open condition the person's own act passes over, whose first ten the card shows.
  The card reads only those ten conditions, with the number of all as the hub stored it (`own.conditions_total`).
  The page of the approval reads every one of them once more from the first page of the checks (`part=checks`) where there are more, because the person signs exactly that list; an answer for another head is refused.
  A list with fewer conditions than its total is never signed or sent: the approval refuses it before it asks for the key.
  The step `?step=conditions` says "No condition holds this release" only for an open request that nothing locks.
  Without an act of the person it names the state of the request with the reason that locks it, and without a request it says why there is none and that the conditions are not known.
- The page: the heading `Pull request <owner>/<name>#<n>` with "Open on GitHub", then the verified links newest first, each with its organization and workgroup and its one row of §5.6 (`PullRow`: state, merged or closed as the hub keeps it, conflict, linked task, responsible person, verdict, auto-merge, actions by the user's rights).
- The overview shows the first ten links and then "Show all {n}" to the sub-page `/github/:owner/:repo/pull/:number/all`.
- The sub-page lists every link in the shared sub-page shell (list `pulls.deeplink`), newest first or oldest first (`?sort=oldest`), with the same lines of what could not be searched; its way back leads to the overview, which has "Try again".
- Its search matches the names a row shows - the organization, the workgroup and the task's title as the browser holds them - and the task's number; the text stands in the fragment `#q=`.
- Then, per organization that names the pull request, the responsible task and person and the first ten other tasks that took part (`ResponsibleAnswer`, §5.6), with "Show all {n}" to `…/all?list=tasks&org=`.
- While the hub has `ci_start_action` on (docs/platform/pull-request-records.md, "The comments end"), per workgroup that links the pull request the section "Start checks" (`ui/cistart/CiStartSection.tsx`).
- For a person with write access it holds the form that starts the named light checks, at least one, of the head the hub keeps; no heavy check runs in the CI (ADR-4552).
- Below it the newest five starts of the workgroup (`limit=5`) with their state and the reason of a refused one, and "Show all {n}" with the hub's number (`total`) to the sub-page `/github/:owner/:repo/pull/:number/ci-starts/:wg` once the hub holds more.
  After a new start the section reads the list again; until the hub has answered the link names no number.
- That sub-page lists every start of the pull request in the workgroup in the shared sub-page shell (list `ci.starts`), 20 a page from the hub while scrolling (`before`), newest or oldest first, searched by state, head and check names; while the switch is off it says that the action is off and reads nothing.
- Test IDs of the section and its sub-page: `ci.start.section` (`data-wg`), `ci.start.form`, `ci.start.names`, `ci.start.ask`, `ci.start.refusal`, `ci.start.overview` (`.show-all`), `ci.start.list` (`.item`), `ci.start.row`, `ci.start.state` (`data-state`), `ci.starts.all` (`.back`, `.title`, `.rows`), `ci.starts.all.empty`, `ci.starts.off`.
- The records of the platform ([pull request records](../pull-request-records.md) "The page", `ui/records/PullRecords.tsx`): below the links, one card per organization that links the pull request, only while the hub has `pull_records` or `task_todos` on; with both off nothing of it is rendered or read and the page is as before.
  With `pull_records` on it reads `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` and shows its parts in this order.
  First the stored decision, only when the answer carries one with `on_head` true, with when it was assessed (`assessed_at`, the shared time label) and its blockers; a stored `merge` reads "The pull request's own rules pass", never "can merge".
  The blockers stand under "Still missing" as a plain list, one line each, never in the words of the merge requests (§5.6), whose reasons are other codes.
  A code that is the same condition in auto-merge (`AUTO_MERGE_BLOCKERS`, `core/records/model.ts`) has the words of auto-merge (`pulls.auto-merge.reason.<code>`), every other code (`DECISION_BLOCKERS`) words of its own (`records.decision.blocker.<code>`).
  The hub stores only the code, also when it could not read the fact at GitHub, so the words of `draft_hold`, `guard`, `checks`, `migrations`, `changes_requested`, `pr_text`, `protected_path` and `merge_method` name both cases.
  `waits_for` and `earlier_open` name what the pull request waits for (ADR-695, addendum of 2026-12-25), `no_change_yet` that its head changes no file (addendum of 2026-12-29).
  `rules_mixed` says that rules documents change together with other files or that the files are not known, `rules_release` that the release of an admin of the repository for exactly this head is missing (ADR-4767); the decision tree shows both facts, names a kept release also where it stands in for an admin's pull request (`rules_released` at `by_admin`), and no page gives the release yet.
  Auto-merge itself names a head whose files the hub does not know `files_unread`.
  A pull request of no admin (`not_admin`) is no blocker of the stored decision, whose verdict is then `person`; the card of its link names the reason.
  A merge owner's pull request (ADR-695, addendum of 2026-12-28) has neither `not_admin` nor `protected_path`; the decision tree names the fact `from_owner` (`merge.tree.found.from_owner`) and a merge request the hub ordered for one without a link the origin `owner` (`merge.origin.owner`).
  The merge owners themselves have no web page yet: they are read and set with `GET`/`PUT /v1/orgs/{org}/merge-owners` and `agent-platform repo merge-owner`.
  The words of `release_base` and `release_reviews` also name the case that the hub has no approval rules to judge by.
  `tests/platform/hub/evaluation/test_page_words.py` fails when the hub knows a code without words; an unknown code is named with its code.
  The first ten blockers stand on the page, which asks the hub for no more (`?blockers=10`) and takes their number from it; with more, "Show all {n}" leads to the page of all of them (`…/all?list=blockers&org=`, `ui/records/RecordLists.tsx`) in the hub's order or by the words (`?sort=name`), with a search over them.
  Then the reviews of the current head (run, the model number of each lane, complete passes, counts per class) with the summary and the findings on request (`GET /v1/orgs/{org}/records/{record}/findings`, merge blockers first, each by its position, class, harm and to-do).
  A review the hub carried over to the head says which head was reviewed and why it still counts (`records.review.carried`), and a run without a review says why the review of the earlier head lapsed (`records.review.lapsed`; ADR-2930).
  Then the tasks, then the other records of the head.
  Last "Earlier heads", folded, which reads the newest ten of `…/records` and shows the records of every head but the current one by their clear facts.
  With more, "Show all" leads to their list page, which hands the answer's `next` back as `before` while scrolling (§12.3c C3), newest first or oldest first by the hub.
  The list page of the findings of a review has the two orders the hub makes (`order=class`, `order=position`).
  With `task_todos` on, each task that links the pull request shows its compact to-do list, folded behind its count of open to-dos (§5.2b "To-dos": the task's list is the canonical view, here the same list presented with the to-dos this pull request left marked, "Left by this pull request").
  Its "Show all" leads to the task's full list `/o/:org/t/:task/todos`; "Mark done" names this pull request at the head the hub keeps.
  At most ten tasks stand on the page; the others are named by their count with a link to the full list of every link of the pull request (`…/all`, the list `pulls.deeplink`), each with the way to its task.
  With only `task_todos` on, the card is named "To-dos of the linked tasks" and its information says only that.
  While the hub has `pull_records_all_repositories` on as well (`features` of `GET /v1/config`), a pull request of which `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answers `404` is read as one outside the core repositories (`core/records/api.ts` `readOutside`).
  A page of one entry of `…/records` (`limit=1`) then names the hub's row of it in `pull`, whose head and counts the card shows, and the records of that head in `head_records`, whatever page of the history holds them; the card shows them as the reviews and other records of the head, "Earlier heads" reads as above, and there is no stored decision.
  In its place the card shows why the hub does not merge the head and who can, a person or the hub (`records.hold` with `data-reason` and `data-merged-by`), while `pull.hold` names it.
  An answer without `pull` reads as a pull request the hub keeps no row of; its reviews (`records.reviews`) carry `data-outside="true"`.
  With that switch off such a pull request reads as before.
  An answer without records says "The hub sends no records for this pull request.", a pull request the hub keeps no row of says "The platform keeps no records of this pull request."; the page says nothing an answer does not hold.
  No answer carries a text: the summary of a review is the sealed parameters of its `review.verdict` (`operation.params` of the reviewing session, found by session, task, repository, number, head and run), read from the workgroup's events into the event reader and opened there; one that is not found or does not open is said in words.
  The record carries no `operation_id` of the verdict it records, so an accepted verdict cannot be told from a refused one of the same session, head and run.
  So the page reads the session's events to their start, whatever the store holds, and opens the summary only when they hold exactly one candidate; more than one, or a walk that hit its bound or failed, leaves it unopened ("cannot be opened here").
  A field `operation_id` of the review record in the contract of the records would let the page take exactly that verdict.
  The page does not move while it is read: while visible it reads the head's records again every 30 seconds, and a new record, a new head or a new stored decision (its verdict, blockers or `assessed_at`) is offered as one line with "Show" (`records.fresh`).
  Outside the core repositories it also reads right after a live frame `pulls` of its organization and after a reconnect, and a new or ended hold of the same head stands there at once, without a click.
  A read of such a change that fails is tried again after 300 ms, 1 s and 3 s (`RETRY_MS`); after that the next 30 seconds find it.
  For a core pull request that interval in the place of a live frame is a defect against [E-105](../KONZEPT.md#e-105), and so is the one of the notes below.
  The volume gate keeps measuring both routes with the switches off; with them on, the routes of the records are measured with their rows of the hub call inventory before the switches are turned on.
- "Merge after Review 1" (ADR-1153, amendment of 2026-12-30, `ui/merges/MergeAfter.tsx`): one card per organization of the user that keeps the pull request, read from `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release`.
  It says by whose word Review 2 follows the merge now - the pull request's release, its task's or the organization's setting - or that the hub waits for both reviews, and for a release who gave it and when.
  An admin of the organization releases or takes back with one button; everybody else only reads.
  A pull request that takes no release and one the hub does not keep have no card; only an organization that links or names the pull request says that its first read failed.
  The card of a pull request the hub just learned of appears with its first stored state, which the hub stores and tells by the frame `pulls` as soon as it keeps the pull request.
  When reading again fails, the card keeps its last answer and says beside it that it could not be read, with "Try again", until a read or a change succeeds; an answer `not_found` hides the card.
  The tab "Details" of the task page shows the same card for the task (`GET /v1/tasks/{task}/merge-release`).
  Both are live: every frame `pulls` of the organization, which the hub sends after every change of what the card shows and only once the new state is stored, and every reconnect read the card again.
  Test IDs: `merge.after`, `.org`, `.info`, `.line`, `.by`, `.person`, `.at`, `.release`, `.take_back`, `.failed`, `.unread`, `.retry`.
- The notes of tasks ([ADR-2925](../adr/2925-notes-about-a-pull-request-stay-on-the-platform.md), `ui/records/PullNotes.tsx`): below the records, one card per organization of the user, read from `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes`; without a note, or for a pull request the hub keeps no row of, there is no card.
  Only an organization that links or names the pull request says that its read failed.
  Each note shows its class, its head, a link to its author's task, its time and its text; a text longer than its first line, or than 280 characters, shows its beginning and folds the whole.
  The card reads and shows the newest five (C2: the page holds other sections too); with more, "Show all {n}" with the hub's total ("Show all, more than 1,000 notes" beyond the 1000 the hub counts) leads to the list page `/github/:owner/:repo/pull/:number/notes/:org` (`ui/records/PullNotesAll.tsx`).
  That page lists every note in the shared sub-page shell (list `pulls.notes`), 20 a page from the hub (`limit`, `before`) while scrolling, newest or oldest first, filtered by class and searched by text, class, head and task number.
  The texts are sealed and the hub filters no notes, so "oldest first" reads every further page by itself, one at a time, and a search or the filter goes on while scrolling; both say how many notes are read (§12.4).
  A further page that fails keeps the notes read so far and says so at their end with "Try again".
  The text is the `operation.params` event with `ref` = the note's ID of the author's workgroup, read by that reference and opened in the browser; one of a workgroup the person does not read, or that does not open, is said in words.
  While visible the card looks for a newer note every 30 seconds and offers it as one line with "Show"; where no note is shown yet, the first one appears by itself.
- Test IDs of the notes: `notes.section` (`data-org`), `notes.info`, `notes.org`, `notes.fresh` (`.show`), `notes.list`, `notes.note` (`data-note`, `data-class`, `data-head`), `notes.class`, `notes.head`, `notes.task`, `notes.at`, `notes.loading`, `notes.sealed`, `notes.text`, `notes.whole` (`.text`), `notes.failed`, `notes.retry`.
- Test IDs of their list page and the link to it: `notes.show-all` (`data-total`), `notes.all` (`.back`, `.title`, `.read` with `data-count`, `.rows` with `.older`, `.newer`, `.retry`), `notes.all.empty`, `notes.all.failed`, `notes.all.retry`, `notes.all.invalid`.
- Test IDs of the records: `records.section` (`data-org`), `records.info`, `records.org`, `records.fresh` (`.show`), `records.loading`, `records.failed`, `records.retry`, `records.not_kept`, `records.unserved`, `records.decision` (`data-verdict`; `.verdict`, `.assessed`, `.blockers`, `.blocker` with `data-reason`, `.blockers.overview` with `.show-all`, `.note`).
- Test IDs of the reviews: `records.reviews` (`data-head`), `records.reviews.none`, `records.counts`, `records.review` (`data-run`, `data-record`; `.at`, `.models`, `.passes`, `.counts`, `.sealed`, `.summary`, `.summary.text`), `records.findings` (`.list`, `.loading`, `.failed`, `.retry`).
- Test IDs of the findings and tasks: `records.finding` (`data-class`, `data-position`; `.class`, `.harm`, `.position`, `.todo`), `records.tasks`, `records.tasks.overview` (`.remainder`), `records.task` (`data-task`), `records.task.link`.
- Test IDs of the other records: `records.others` (`.list`, `.none`), `records.record` (`data-kind`, `data-head`; `.kind`, `.head`, `.counts`, `.at`), `records.earlier` (`.list`, `.overview` with `.show-all`, `.loading`, `.failed`, `.retry`), their list pages `records.earlier.all`, `records.findings.all` and `records.decision.blockers.all` (`.back`, `.title`, `.rows`).
- The reviews of a release (docs/a38.md "Stage 3", `ui/release/ReleaseReviews.tsx`): on the page of an open release pull request `staging` -> `main` the section "Reviews of this release" with the two rows "Release-Review" and "Security-Review".
  The page of every pull request asks for them with one call over every organization of the user, `GET /v1/me/release-reviews` (`ui/release/useRelease.ts`), whether a task links the pull request or not: the automation opens a release without a task, and only this answer says that it is one.
  The same answer names the workgroups of the user's live release grants, and the page shows the release approval (`ui/release/ReleaseSection.tsx`, [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 15) once for each of them and for the workgroup of the user's own release act.
  A task link alone names no workgroup for it, because nobody approves a release where they hold no live grant.
  Once the hub answered for the grants, the page shows and asks for the first ten of these workgroups, and with more "Show all {n}" with the hub's total to the sub-page `…/all?list=release`.
  Where the workgroup of the user's own release act is none of the grants read, the link names no number, because the page adds nothing up itself ([E-101](../KONZEPT.md#e-101)).
  A row whose release action turns out not to be the user's takes no space.
  That view of the sub-page reads the grants and the user's own acts (`GET /v1/orgs/{org}/person-acts`, `ui/personacts/useOwnPlaces.ts`) and no link.
  It lists every one in the shared sub-page shell, in the order of the page or by name (`?sort=name`), with a search over the names of organization and workgroup, and says that there is none only when both reads succeeded.
  While one of them failed it says "Not every organization could be searched right now.", without a number.
  A pull request no organization of the user keeps as a release shows nothing.
  The page reads again at once on every live frame `pulls` of one of these organizations, so a release the hub learns of after the page opened appears by itself; the own acts of the sub-page and of the section "With your GitHub account" (`ui/personacts/PersonActs.tsx`) follow the same frame, also after a `404`.
  While the hub counts a total anew the page shows no number; the hub sends the person the same frame right after the count, so the number stands there within one second of the change ([E-105](../KONZEPT.md#e-105)).
  It also reads again after a reconnect and when it becomes visible again.
  Every 30 seconds while visible it reads only while the release is known or the newest read failed, and of the own acts only those whose read failed: a new release comes by the frame alone, so no timer hides a lost one.
  Several organizations that keep the release are told apart by their name.
  The page reads and shows the first ten of them (`release.reviews.orgs`), those where it is open first, and with more "Show all {n}" with the hub's total to the sub-page `…/all?list=reviews` (`release.reviews.all`).
  That view of the sub-page lists every one in the shared sub-page shell, in the order of the page or by name (`?sort=name`), with the hub's total and a search over their names.
  Both lists of the sub-page come ten at a time from the hub while scrolling.
  The names are sealed for the hub, so the order by name and the search read every further page first, one at a time, and apply only to the whole list.
  After a failed read the list of the reviews says so with "Try again" and never that there is none.
  The hub derives each state for exactly the present head: not started, running, passed, not passed, not finished, or outdated (a result exists only for an older head); the page counts nothing itself and refuses an answer of another form as a whole.
  The result may be of a review another release pull request with the same head has; its task and its report are linked all the same.
  A row shows the state in words with its ring, the number of blocking findings, the time, the older head of an outdated result, and the links to the task and the report; a finding itself is never shown.
  The link to the report is the line `Report: <URL>` of the record's sealed text (`core/records/sealed.ts` `readReleaseTexts`), only for a GitHub address and only for a user whose browser opens that text; otherwise the row has no such link.
  The button stands only where the hub offers the start (a live release grant, a state that can start, a workgroup to start in, and a known commit of `main`).
  It creates one ordinary task with the fixed order of `core/release/reviewOrder.ts` and the plaintext `release_review`, whose commits are the hub's own.
  The order has the run finish and record its result for the named head also when the pull request gets a newer one; the hub accepts that record of a started run, and the row then reads outdated.
  A second click joins the running start, a lost answer sends the same bytes again, and the refusal `exists` is no failure; every other refusal is said in words beside "Try again".
  A failure goes for good once a read shows the review running, passed or a newer run of it.
  The section reads again after a start as well; a failed read drops the older answer.
  The page says so with "Try again" where it knows that the pull request is a release, from an earlier answer or from the row of the records above (`staging` -> `main`); otherwise it shows nothing and tries again.
  While the hub does not know the commit of `main`, one sentence says that no review can start.
  One sentence says that the release gate of some repositories does not count these results yet and that a listed person still posts the two record comments there.
  A gate that reads the commit statuses `release record / …` of the hub counts them (pull-request-records.md, "How a release gate learns the result").
  A message, an answer, a whiteboard entry or its edit, a new to-do or a working mode the hub refuses because the task is a running review (`409 conflict`, `release_review_running`) is said in a sentence of its own: in the chat, in the input of "Claude Code", at the next step of the situation view, in the editor of the whiteboard, in the form of the to-dos and at the working modes.
- Test IDs of the release reviews: `release.reviews` (`.org` with `data-org`, `.list`, `.unread` with `.retry`, `.no_base`, `.gate`), `release.reviews.row` (`data-type`, `data-state`), `release.reviews.state`, `release.reviews.findings` (`data-count`), `release.reviews.at`, `release.reviews.head`,
  `release.reviews.task`, `release.reviews.report`, `release.reviews.start` (`data-step`), `release.reviews.failed` (`data-code`, `data-reason`).
- The person's own act ([ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)): the page offers what the hub says the person's GitHub account may do on this pull request (`GET /v1/orgs/{org}/person-acts`): merge, mark ready, approve, close, reopen, re-run a run or start a workflow.
  It names every open condition of the platform and of GitHub as the hub lists them, and the person confirms them all before the act is sent; a lock names its reason and offers nothing.
  Before the confirmation it says what GitHub does not promise: Ready, a close and a reopening are tied to no commit, and a draft stays ready when GitHub refuses its merge.
  After `conditions_changed` the page shows the new list, and nothing was sent to GitHub.
  Each time it is opened it names the person's connected account to the hub again.
  For a pull request the organization does not keep, the page names it to the hub (`POST /v1/orgs/{org}/person-pulls`) and reads the stored state every 3 seconds while the hub's read is due (`outside`).
  It says in one quiet line that the read is awaited, that GitHub did not answer or that GitHub does not show the pull request (`acts.outside`, `data-state`); a person with several organizations sees the last one for none of them.
  That no GitHub account of the person is connected, with the link to the connection (`acts.connect`), stands on the card of each organization that knows the pull request, so two of them both say it.
  Where none of them knows it, one line says it for all of them.
  While GitHub has not named the person's account to the hub, the page has the central executor ask for it once per visit (`credential.check` of the kind `github`, ADR-3819), also when it shows several organizations.
  Afterwards it names the pull request to the hub again.
  When that comes to nothing, it says so and links the connection (`acts.connect`).
  The dialog names the base branch the order pins, and keeps it when the page reads anew behind it.
  The dialog of a merge offers the methods the repository allows, the hub's choice first; a refusal for the method shows the allowed ones, and a method a rule of the branch excludes adds its condition (`method_ruled`).
  While it stays open the page asks for a new read once a minute; the runs of the branch are there for a kept repository only.
  For any other repository the page takes the number of a run instead and offers all its jobs (`acts.outside.again`) or the failed ones (`acts.outside.failed`), and shows what came of it (`acts.outside.made`); it starts no workflow there.
  A finished run with a failed job also has "Run failed jobs again" (`acts.run.failed`).
  In the settings section "Confirmations" an act an agent asks for shows whole, with the pull request's ID at GitHub (`confirmations.act`), and confirming it seals and signs exactly that act.
  The request is sealed to the central executor in the browser; while none is online, nothing is sent and the page says so.
  The page shows the outcome and, after a lost answer, that the hub's facts will show what came of it.
  Of what each of the newest acts passed over it reads and shows the first ten (`conditions=10`) with the number of all as the hub stored it (`passed_over_total`).
  With more, "Show all {n}" leads to the page of all of them (`…/all?list=passed&org=&act=`, `ui/personacts/PassedAll.tsx`), in the hub's order or by the words (`?sort=name`), with a search over them.
  The outcome is the central executor's report of GitHub's answer.
  Only an account the person connected themselves counts: without one, also where an operator installed one for them, the section says so, offers the connection and shows neither a right nor an act (`ui/personacts/useOwnAccount.ts`).
  On the page of the release the same act goes beside the approval with the passkey, before the merge or after one made on GitHub (ADR-1821 section 16), only where the approval with an exception is closed to the person; no release needs it.
- The release needs the passkey alone (ADR-1821 section 7): where only open checks hold it and the person may except them, one enabled button names their number ("Release anyway (1 check open)") beside their names; the locked button stands only where no exception of the person lifts the lock.
  After the approval the page reads the merge every 5 seconds until it ended and the rollout until the target said its last word, where a live frame belongs (a defect against [E-105](../KONZEPT.md#e-105)).
- A pull request no task of a readable workgroup touched and one the user cannot read show the same sentence, so the page never tells whether an inaccessible workgroup knows it.
- Readable workgroups without any key of the browser yet are counted in one line ("still being unlocked") and not searched.
- Each of these lines says a count of one in the singular.
- The hub serves both pages with status 200 for their routes and for every spelling of them the client accepts (`DEEP_LINK` of `agent_hub.static_routes`); their figures are M40 of the hub call inventory.
- The view type of the UI health report is `other` for both; the volume gate measures both routes and the list with a linked pull request of the volume workgroup (`e2e/volume/github-pull.spec.ts`).
- Test IDs of the overview: `deeplink.screen` (`data-pull`, `data-status`), `deeplink.title`, `deeplink.github`, `deeplink.loading`, `deeplink.none`, `deeplink.merge` (`data-held`), `deeplink.rest` (`data-waits`), `deeplink.links`, `deeplink.overview` (`.show-all`), `deeplink.list` (`.item`), `deeplink.hit` (`data-org`, `data-wg`, `data-task`), `deeplink.place`, `deeplink.tasks`, `deeplink.org`.
- Test IDs of the lines, the malformed address and the sub-page: `deeplink.unverified`, `deeplink.locked`, `deeplink.unchecked`, `deeplink.retry`, `deeplink.invalid` (`.title`, `.body`), `deeplink.home`, `deeplink.all` (`.back`, `.title`, `.intro`, `.count`, `.sort`, `.rows`, `.empty`).

### 5.6c Overview page of a GitHub owner (`/github/:owner`, [ADR-2895](../adr/2895-the-overview-page-of-a-github-owner.md))

- Purpose: the address of an organization on GitHub with the host of the platform (`https://agent.dfx.swiss/github/DFXswiss`) shows the state of its maintained repositories; the owner is matched without case and with or without a trailing slash.
- Data: only `GET /v1/orgs/{org}/github/{owner}` and `.../entries` of the Agent API, asked in every organization of the user (`core/github/owner.ts`), and again on a live frame `pulls` of one of them.
  The page computes no figure; a figure the hub has no data for is a dash, never 0; one line below the figures says for how many repositories the pull requests, test runs or endpoints are not up to date.
- Rights: an owner without a repository the user may see and one of an organization the user is no member of show the same sentence, without a name or a number.
- Head: the owner with "On GitHub" and seven figures, each a link to the rows it counts: maintained repositories, open pull requests, ignored entries, red and due test runs, due endpoints and endpoints over their maximum.
  Seven figures and one card per repository are the owner's approved design, an exception to C14 and C2 (ADR-2895 point 12).
  The whole tile is the link; where two tiles stand in a row, the third one takes its row alone, so no spot stays empty.
- Ignored per repository ([ADR-3234](../adr/3234-ignored-measurements-and-tests-per-repository.md)): a table of the first ten maintained repositories in the order of the hub, the most ignored entries first, and no more are read; then "Show all {n}" to `/github/:owner/ignored/repositories?org=<id>`, the list of all of them.
  Its three columns are the repository (the link to its page `/o/:org/repos/:owner/:name`), its ignored measurements and its ignored tests.
  Each number is the link to its entries (`/github/:owner/endpoints?state=ignored&repo=<name>`, `/github/:owner/tests?state=skipped&repo=<name>`), with the time it was read beside it.
  A number that is not the newest says why in a word (being read, newer state to follow, last read failed); "none kept here" stands where the repository has no such list and, for the tests, no marker, and "not read yet" where the hub knows nothing, never a 0.
- Ignored test runs and endpoints: at most five of the ten the hub sends, so the page keeps the height of C2 (§12.3c), the soonest expiry first, then "Show all {n}" to `/github/:owner/ignored`; each with its repository, result, expiry and the task or pull request that repairs it, or the mark "Assigned to nobody".
  The expiry is the local date itself (`10.1.2027`, in English `1/10/2027`; `shortDate`) and beside it the time left ("in 2 Wochen", "in 2 wk."), here and in the lists.
  The time of an ignored endpoint has a neutral mark, because the hub does not judge it.
- One card per repository: its open pull requests, each counted in one state (conflict, red, ready, in review, in progress), the CI of its branches (`develop`, `staging`, `main`, then the others by name), its open release pull requests, and the test runs and endpoints of `develop` by state with those that expire within 12 hours.
  Each count of the pull requests is a link, also in its colour, to exactly those on the page of the repository (`/o/:org/repos/:owner/:name?counted=<state>`, §5.5b), the ones the user ignores included, as the count holds them.
  A branch the hub never read says so instead of a state, and one it has not read for ten minutes shows its age.
  Each count of the test runs and endpoints is a link, also in its colour, to exactly the rows of this repository and this list it counts, for example its ignored test runs (`/github/:owner/tests?state=ignored&repo=<name>`).
  What holds a release stands in plain words (`holds.tsx`), one line per kind and all items of the gate in one, each number a link to its rows on the branch the release is judged on; an item of the gate the client does not know is shown with its name and state.
  From 1181 px two cards stand side by side, below one under the other; a single card takes the whole width.
- The list of the repositories (list `github-owner.ignored-repos`) shows the same numbers and links per repository and reads the answer of the overview, which holds every row.
  It has a search over the names and two orders in the address (`?sort=`): the hub's, the most ignored entries first (the default), and by name.
  Its organization comes with the link (`?org=`); without one it is the first organization of the user that maintains a repository of the owner.
- Lists: `/github/:owner/tests`, `/github/:owner/endpoints` and `/github/:owner/ignored` in the shared sub-page shell (list `github-owner.entries`), filtered by the hub by repository (`?repo=`), state (`?state=`) and branch (`?branch=`), 100 a page while scrolling (§12.4).
  No control brings rows (§12.4), and a failed read of a further page keeps the rows and says so at their end with "Try again".
  A live frame reads as many rows again as are shown; one read is under way at a time, and a frame or a further page asked for meanwhile comes after or with it.
  A failed read keeps the rows and says so above them with "Read again"; when only a page after the rows shown fails, the rows read before it still count and the end of the list says it.
  On the overview the last page of the organization stays in the same way, with a notice that names the organization directly above its figures; the notice of an organization without a page stands above all.
  When the newest read of an organization failed, the overview shows its newest answer, also one that arrives after the failure; a page older than an answer that no longer knows the owner never comes back.
  Without a search and an order to choose they are an exception to C4 (ADR-2895 point 13).
  Under a filter the number above the rows is the hub's `total`, also once every row is read, for the list itself names none there (C4).
  A repository in the address the hub does not know leaves the filters on the page with a sentence of its own.
  They name the repositories that keep no list, those the hub holds no row of in any list asked for, and those with a list that is not up to date.
  A row shows its result or time beside the reason it does not pass; the rows of another filter never stand under a new one while that is read.
  With the state "ignored, also in the code" (`?state=skipped`, test runs only) the list also has the tests skipped in the code, each with its file, line and kind and without a date; the filter by branch is left out, as the hub answers these of `develop` alone (ADR-3234).
  Without a choice the branch is `develop`, and the filter says so instead of "All" (`FilterDef.emptyLabel`).
  An endpoint without a measurement is "never measured", a test run without a run "never run", in the filter and in the row.
  While the hub holds none of the lists asked for (`total` null), they show no number and say that no list was read yet, or that none is kept.
- The hub serves the pages with status 200 for their routes and every spelling of them the client accepts (`DEEP_LINK` of `agent_hub.static_routes`).
- The view type of the UI health report is `other`; the volume gate measures the pages in `e2e/volume/github-owner.spec.ts`.
- Test IDs of the overview: `github-owner.screen` (`data-status`), `github-owner.summary`, `github-owner.missing`, `github-owner.by-repo` (`.info`, `.table`, `.repo`, `.count`, `.state`, `.all.show-all`),
  `github-owner.ignored`, `github-owner.expiry` (also in the lists), `github-owner.repo`, `github-owner.pulls`, `github-owner.ci`, `github-owner.branch.age`, `github-owner.releases`, `github-owner.count` (`data-state`), `github-owner.none`,
  `github-owner.failed` (`data-org`), `github-owner.retry`.
- Test IDs of the list of the repositories: `github-owner.ignored-repos` (`.back`, `.rows`), `github-owner.ignored-repo`, and `github-owner.by-repo.repo`, `.count` and `.state` of the table.
- Test IDs of the lists: `github-owner.entries` (`.back`, `.rows.older`, `.rows.newer`, `.rows.retry`, `.total`, `.none`, `.unread`, `.stale`, `.empty`, `.failed`, `.retry`, `.no-repo`), `github-owner.entry` (`data-state`, `.reason`, `.result`, `.marker`).

## 6. Whiteboards and notifications

### 6.1 Whiteboards

- Locations: org level (`/o/:org/whiteboard`), workgroup level (`/o/:org/w/:wg/whiteboard`), task level (task tab).
- List: entries newest first (`GET /v1/whiteboards`), decrypted latest text (Markdown), author, updated time,
  "edited" marker.
- Create/edit/delete only with the right of `04-crypto.md` §4.3 (org level: admin; wg/task level: wg write).
  Create
  form has an optional checkbox **"Notify participants"** (sends `notify:true`, `03-api.md` §4.9).
- History drawer: the versions (`GET /v1/whiteboards/{entry}/history`) newest first with author and time, diff to the
  previous version (line-based, client-side).
- Volume (ADR-086 §1): the board selects only the `whiteboard.*` events of its scope (chat traffic in a workgroup
  scope does not re-render it).
  The task tab reads the newest ten rows (`limit=10`) and shows the newest ten entries, and "Show all {n}" with the hub's `total` leads to the page of the task's whiteboard, `/o/:org/t/:task/whiteboard` (§12.3c C3).
  The number is read again (`limit=1`) one second after a newer entry arrived.
  On the pages of their own the entries are a windowed list (`whiteboard.entries`, newest first, 40 rows at first,
  20 more per move, at most 60 rendered), rows memoized on their content, the Markdown parsed only near the viewport;
  the board reads the first page of rows (`limit=50`); older pages of rows only while scrolling
  (`before=<next_before>`, ADR-086 §2), never all pages in a loop.
  Each row brings the events that say what the entry is now (`events=true`: its creating event, its newest edit and its
  delete), so the board reads no other event of its scope.
  An entry known from its events but
  missing from the rows read so far counts as unlisted (`event_conflict`) only when every page is read or the hub
  received its creating event strictly (ms) after the `created_at` of the oldest row read (the hub orders rows by
  `created_at DESC`); otherwise it is shown from its verified events.
  The history drawer reads and shows the newest ten versions (`limit=10`), and "Show all {n}" with the hub's `total` leads to their list page, `…/whiteboard/:entry/history` (§12.3c C3).
  A version whose predecessor is not read yet says so in place of its diff.
  The list page reads pages newest first
  (`limit=50`, then `before=<next_before>` while scrolling); a hub that refuses `before`/`limit`
  (`400 request_invalid`) is asked once more without them (whole history, capped) and remembered per client.
  The
  history is a windowed list (`whiteboard.history`, newest first, same sizes); each version's diff is collapsed
  ("Show changes") and computed only when expanded; it shows only the changed hunks with 3 lines of context under
  `@@ -a,b +c,d @@` headers and is clipped at 20 000 characters ("Show more", "Download").

### 6.2 Notifications

- Bell with unread badge: the hub's count (rule E-58) – `unread_notifications` of `GET /v1/me`, then the `unread` of
  each SSE `notification` frame and of the answer of `POST /v1/notifications/read`, the latest of them; the client
  counts nothing itself.
  A frame whose notification has `read_at` marks the known row read and closes its toast.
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
  The rows are a windowed list (ADR-086 §1): 100 rows at first, 50 more per move or loaded page, at most 200
  rendered; older pages come from the hub (`before` cursor) while scrolling, when the window reaches the
  loaded end.
  The names of all rows come from one selector of the list.
- Toasts for live notifications (auto-dismiss 6 s, accessible live region).
- `prompt.waiting_for_device` (KOR-46): "Your instruction in task Y waits for the device of its session", opening the
  task.
- `monitor.alert` (ADR-940 §7), one text per event of the detail, opening the task: `degraded` "The monitor of task Y
  is degraded: its check failed", `stale` "The monitor of task Y has reported no run for a while", `wake_cap` "The
  monitor of task Y was paused: too many wake-ups within one hour", `cost_cap` "The monitor of task Y was paused: the
  daily cost cap is reached", `recovered` "The monitor of task Y runs again"; an event the client does not know reads
  "The monitor of task Y reports" (German texts in the same catalog).
- `host.waiting` (ADR-904 stage S4b): "A session of task Y wants your laptop – switch the laptop bridge on", opening
  the task; pushed to the installed app with the variant `laptop` ("A session wants your laptop.", `sw.js`).
- `model.access_none` (2026-12-14, to the admins of an organization once per outage): "No subscription of X is usable until 21:40 – sessions on them wait", the release in the user's zone, opening the organization's home.
  Without a known release it reads "No subscription of X is usable for an unknown time – sessions on them wait".
  It is pushed to the installed app with the variant `no_access` ("No subscription of your organization is usable right now.", `sw.js`).
- `workgroup.merge_constraints` (ADR-1316 D-7, to the admins of the organization, at most once per workgroup, settings event and cause): the hub cannot merge for workgroup X because the merge rules of its newest settings were not published (`stale`) or two publications differ (`disputed`), opening the settings of the workgroup, where the page offers the repair.
- `measuring.standstill` (ADR-2852, to the assignee, else the owner, of the task the measuring runs belong to, once per standstill): "A measuring run of X makes no progress – its page says since when and why", opening the page of the measuring runs; not pushed.
- `measuring.standstill_over` (ADR-2852, to whoever was told of that standstill, once): "The standstill of a measuring run of X is over – its page shows how it goes on", opening the same page; not pushed.
- `branch.red` and `branch.green` (ADR-4979, to the admins of the organization and the people responsible for the pull requests in question, each once per red phase): "develop of o/r is red – cause: Code" and "develop of o/r is green again – cause was: Code", opening `/o/:org/repos/:owner/:name/branches`; not pushed.
  Without a readable detail they read "A branch of X is red" and "A branch of X is green again".

### 6.3 Direct messages (`/o/:org/messages`, ADR-1050)

Two members of an organization write to each other end-to-end encrypted (the format: `04-crypto.md` §4.19).
The pages
exist only while the hub has the feature `direct_messages` switched on (`GET /v1/config`); otherwise neither the routes
nor the navigation entry nor the link in the member list exist, and a `message.direct` notification only marks itself
read.
Both pages are calm pages (ADR-796): a landing page (the newest ten conversations, or the newest five messages of one conversation) and "Show all {n}", and a full list.

- **Conversations** (`/o/:org/messages`): the hub's figures (unread messages, conversations), the newest ten
  conversations (the other person's name, the hub's unread count, the number of messages, the time of the newest one,
  each a link to the conversation), "Show all {n}" with the hub's `total`, and the control to write to another member
  of the organization.
  The full list (`/o/:org/messages/all`) reads the hub's pages while scrolling and has a
  search by name and an order.
- **One conversation** (`/o/:org/messages/:member`): the hub's unread count and the time of the newest message, the
  newest five messages in the order of a chat (`MESSAGES_SHOWN`: ten message cards made the page 1 493 px high on the
  desktop and 2 711 px on the phone in the volume gate, over C2 of §12.3c; the page reads these five and no more, so an
  answer to an older one reads "In reply to an earlier message"), "Show all {n}", and the composer (the
  shared text composer: Enter sends, Shift+Enter breaks the line, a counter near the limit, "Reply" on a message
  answers it).
  A message shows who wrote it
  ("You" or the other person's name, marked when an agent of the person signed it), "New" while the signed-in person has
  not read it, its time, the message it answers and its text; a long text shows its beginning in the line of its
  sender and opens whole on request; the beginning breaks into lines inside the message on a narrow phone, never wider
  than it (C12).
  Every message is verified before it is opened (§5 of ADR-1050); one that fails
  shows "Message could not be verified", never its content.
  While the page is visible, the read position moves to the
  newest unread message of the other person among those shown; the hub marks it and every older one as read.
  A
  refused send keeps the text; a repeat after an unknown outcome sends the same sealed message again.
  The full list
  (`/o/:org/messages/:member/all`) shows every message, newest first, whole, with a search in the texts and the order;
  further pages come while scrolling.
  After a new message or a reconnect both full lists read every page they have loaded again and show them at once, so what the reader scrolled to stays.

## 7. Organization management

### 7.1 Members and rights (`/o/:org/members`)

- List: members (name: the member's own `member.profile`, else the provisional name an admin gave – marked with who
  gave it –, else "Name not known yet" with what happens next and, for admins, "Enter name"; the ID only behind "Show
  ID", never as the main line; ADR-073), role, workgroups with access; devices are on §7.3.
  Admins enter or change the
  provisional name of a member without an own name (`member.name`).
  Admitting an existing account and inviting a user
  ask for the person's name; the invitations list says for whom each invitation is ("Invitation for <name>"), and an
  invitation whose account was meanwhile admitted directly is shown as settled with "Close invitation" (the admission
  closes it by itself).
  Opening an org whose log has no own `member.profile` of the user writes the user's own name
  from another org, without a dialog.
  An access a
  member has only because it is an admin (ADR-058) is shown as "reads as admin" and has no ungrant control.
- Accounts and access, for admins only ([ADR-1811](../adr/1811-accounts-and-access-of-the-members.md), `GET /v1/orgs/{org}/access`): the card "Konten und Zugänge" ("Accounts and access") stands above the member card.
  It opens with five figures of the hub's totals as its job counted them (`Overview`, C14): accounts with the roles as their hint, permanent access, sign-in passkeys (a disc), connected agents (a square, the active agent pairings) and valid browser sessions.
  The labels take the terms of the agents page (C10): "Agenten" ("Agents"), "verbundene Agenten" ("connected agents"), "getrennt" ("disconnected").
  The split of the permanent access, the removed passkeys and the disconnected or uncompleted agents, and the organization's devices (with a link to §7.3) stay closed until asked for (C6); why other members' times are private stands behind the (i) of the card's title; the time of the count stands below, and before the first count the card says the totals are being counted.
  The member table gains one column of the hub's figures of each person, "permanent (passkeys + agents) · sessions"; on a phone the cell names itself ("Access").
  The row menu's "Show access" opens the person's details in a read-only dialog: the figures in a sentence, registration where the hub gives it, membership since, the first ten passkeys and the first ten agents with how each is connected and its times, and, in a disclosure, the ten newest valid browser sessions with the number of their passkey.
  Each of these lists is asked for on its own (`GET /v1/orgs/{org}/access/{user}/entries?kind=&limit=10`), and "Show all {n}" with the hub's total leads to its list page `/o/:org/members/:member/access/:kind` (list `members.access`), which has no search, since the hub names only numbers and times.
  Its order is the newest or the oldest first (`sort`, §12.3c C4), of the times a member's entries begin; no order names a time the hub withholds.
  The page "Members" asks for the figures of the ten members its table shows (`?members=&detail=false`) and again when the order brings others.
  The member whose access is open is asked for as well when the table no longer shows them.
  Its table is not ordered by the permanent access, since that needs the figures of every member; the list page `/o/:org/members/all` reads them all, 50 at a time, and offers that order.
  The lists of the dialog are card tables of `ResponsiveTable`; on a phone each time names its column.
  The details live in the dialog, not in the row, so the rows stay within the page budget of KOR-35.
  The workgroups stay in the row's own column.
  Times are relative with the exact time on request; the times of another member's access are shown as "Private": the hub gives them only for the reader's own account.
  The card reads on entry, on every change of the log, after a reconnect, when the page is shown again, every minute while it is visible and every five seconds while the totals are counted; a failed read shows its failure with "Reload" (`ReadState`), and while the hub counts anew the card says so (the hub's `counting`; the client decides no state of its own).
  A member who is no admin sees none of it, and the page does not ask the hub for it.
- Volume (ADR-086 §1): the members, the open invitations and every other list of §7.1–§7.4 on a page that shows anything else as well show their first ten rows, and "Show all {n}" leads to the list page (§12.3c C3).
  The list pages are windowed lists (§12.4: 100 rows at first, 50 more while scrolling, at most 200 rendered) in the order stated here (members: admins first, then by name).
  The first ten members stand in the order of the column whose head was chosen, out of all of them; "Show all" leads to `/o/:org/members/all`, whose rows show the same facts and the same row menu, with a search by name and the orders of the heads.
  The link names the hub's number of the members (`GET /v1/orgs/{org}/members/count`), asked for only while there are more than ten; the members themselves come from the verified log.
  The ten newest invitations are asked for with `kind=user&state=current&limit=10`, and "Show all {n}" with the hub's total leads to `/o/:org/members/invites`; the orders of the heads are orders of the whole list there, which is read to its end while one is chosen.
  A failed read of the figures is said above every member on `/o/:org/members/all`, whose rows come from the verified log, with "Try again".
  Every list of invitations says why its read failed with "Try again"; the reason of a refused revocation is a line of its own without it, because reading the list again revokes nothing.
  The member rows of §7.1 are heavy rows as well: their list renders at most two pages of 50 (`MEMBER_MAX_ROWS`, ADR-086 §1 "Weight, not only rows"), since 200 rows of an org with 20 workgroups measured 9 000 elements, over the page budget of 6 000 (KOR-35).
  The rows are built once per change of their inputs (log, names, the hub's list) and re-render only
  when their content changed.
  A row's workgroup chips show the first 8 and one link "Show all {n}" to the list page of the row's workgroups.
  Present state: the members come complete with `GET /v1/orgs/{org}` (ADR-086 §2) and are not paged.
  Target (§12.3c C3): a page that shows anything else as well reads at most ten members and the hub's total, and only the list page reads larger pages.
- Hub paging (ADR-086 §2, `core/org/pages.ts`), present state: the platform candidates (§7.3) are searched by the hub, ten matches at a time (§12.4).
  The user invitations (§7.1), the devices and the open device invitations (§7.3) and the platform invitations (§7.4) stand at the rule of §12.3c (C3, C4): their page asks for ten rows and the total, their list pages read pages of 200 (devices) and 100 rows while scrolling, also when a page holds no row the verified log keeps open.
  A re-read (log change, creation, revocation, the device presence poll) reads the loaded
  range again: the same number of pages from the newest one.
  An old hub that refuses the parameters
  (`400 request_invalid`) is asked once more without them and remembered (per loaded configuration); its whole
  answer is one page, and a note says when its cap cut the list (`truncated`).
- Admin actions:
  - **Invite user:** role (member default, admin), workgroups with read/write (default workgroup always write),
    expiry (72 h default, 1 h–30 d), an optional personal message for the invitee (one line, up to 500 characters,
    sealed in the package, rule E-28).
    Result screen shows link `<origin>/invite#<code>` and the code, with copy buttons
    and a warning to transmit confidentially; the code is not shown again.
    The invitations list shows each user
    invitation's state – "Not opened yet", "Link opened – not joined yet", "Account created – not joined yet" (with
    revoke), and "Accepted – <name> is a member" until it expires; the state is the hub's `status` with `accepted_by`
    (`03-api.md` §4.2, KOR-36), the browser computes none of its own.
    Its one own check is zero trust against the
    verified log: a row is shown only when the log knows the invitation with that kind, "accepted" only with the log's
    `accept` (and the member that accept admitted, where the log names it), an open state only while the log has
    neither revoked nor accepted it, "settled" only when `accepted_by` is an active user member of the log; any other
    row is left out.
  - **Add an existing account (ADR-060):** the account code the person sees in its settings (or one of the accounts
    registered through the admin's own platform invitations), role, workgroups, one button.
    The identity is checked
    against the platform log before the button is enabled (`core/org/admit.ts`); the person does nothing and finds the
    org at its next sign-in, with the notification `org.admitted`.
    Settings → Passkeys shows the user's own account
    code (computed from the unlocked identity).
    An org whose log holds an entry type the bundle does not know is shown
    as "a newer version is available – reload" instead of the blocking error.
  - **Change role** (`role` entry); last-admin protection: the control is hidden for the last admin, the hub
    returns `last_admin` otherwise.
    Demoting an admin goes through the same batch as a removal (the rotation of every
    workgroup it read only as admin is added automatically); the dialog says in one sentence that already read
    content stays with the person.
    An admin that demotes itself owes nothing in its batch: the rotation becomes
    pending (job 4).
  - **Remove member** and **ungrant** (of an explicit access only; an admin keeps its inherited read): confirmation
    dialog explaining "already read content stays with the person", then the client builds the atomic batch (entry +
    `rotate` for every affected scope + wraps for all remaining recipients) while the dialog shows only "Saving …"
    (key handling stays out of sight, ADR-058 §4) and sends one `POST /v1/orgs/{org}/log`.
    On `seq_conflict` the
    client re-reads the log and rebuilds the batch automatically (max 3 attempts; "attempt 2 of 3" is shown).
  - **Grant workgroup access** (read/write) on any workgroup that is not archived, with an option "also give access
    to older content".
    The batch carries the wraps the admin holds; it does not need to hold the key itself – the
    key holders deliver the rest by catch-up.
    Granting `read` to an admin makes the access explicit (it then survives
    a demotion).
- Members can **leave** the org (self `remove`; for the last admin hidden).

### 7.2 Workgroups (`/o/:org/workgroups`)

The page is the list page of the workgroups itself (§12.3c): a search by name, an order (default workgroup first and archived last, name, access, devices) and every workgroup with its name (decrypted `wg.profile`), my access,
devices, archived flag and where its tasks run, which a row reads once it comes near the viewport.
Admin: create (new `WK_1`, one batch with `wg_create` (the creating admin gets write), `grant` entries for chosen
members, self-wrap + wraps for those members, every other admin and chosen devices (`device_assign`), `wg.profile`
event); the note says "Every admin of the organization can read it.
You can write."
(ADR-058), rename
(`wg.profile`), archive (not the default workgroup).

Admin: "Rename organization" (`core/org/orgname.ts`, twin of the tool's `org rename`): a new `org.profile` and, in the
same `POST /v1/events`, a `wg.profile` giving the default workgroup the new name while its name still follows the
organization's (the old org name, "Default" or "Standard"); a name chosen on purpose stays.
The (i) beside the
name says "The default workgroup takes the new name too, unless it was given a name of its own."
Opening an org (the layout, once per
org and sign-in, like the own name of ADR-073) an admin's client writes without a question: a default workgroup still
called "Default"/"Standard" gets the organization's name; for the founder only (its signing key is the log's
`founder`) a private organization still called "Private"/"Privat" or "Privat <an earlier own name>" gets
"Privat <own name>", with its default workgroup while that still follows.
The hub cannot read the names, so there is
no migration on the hub.

Admin: "Unique name" (`UniqueName.tsx`, ADR-2813) sets, changes or removes the name the organization's addresses carry (§2.4), with `PUT /v1/orgs/{org}/unique-name`.
The dialog shows the name, the address it gives and the former names, which keep leading here; members without admin rights see no control, as for the rename.
Its (i) says that the platform can read the unique name, unlike the display name, which stays encrypted, and names the form.
The hub alone judges the form (`400 params_invalid`); a name of another organization (`name_taken`) and one name too many (`names_limit`) have a sentence of their own.
Removing the name asks for a confirmation of its own.
The dialog belongs to the organization it was opened for: it closes when the address moves to another one (the browser's Back) or the admin right goes away, and never saves for another one.
After a change the client reads `GET /v1/me` again, so the address changes at once.

Per workgroup, every VM its device reports outdated (`vms[].upgrade`, ADR-093 §3): "a new version is available",
"moves as soon as its sessions are paused", "is switching" or one line per hold with its time, as the hub's
`upgrade.status` says (`moves`, `switching`, `held`; the client derives no status, KONZEPT E-58); admins get "Switch now"
with the preview as confirmation (the paused sessions that move along).
HOT-24: the hold `checkpoint_impossible`
reads "Session … cannot be saved on this VM (since …).
The VM stays on its version until you switch it by hand; the session then continues without the state of this VM."
(`de`: "Session … lässt sich auf dieser VM nicht sichern (seit …).
Die VM bleibt auf ihrer Fassung, bis du von Hand wechselst; die Session macht dann ohne den Stand dieser VM weiter."), and the confirmation lists those sessions – the hub's
`upgrade.without_state` – under "Continue without the state of this VM (what happened there since their last save is
lost)": each "from its save of …" (`checkpoint_at`) or "fresh – it reads the messages of its task".
A row shows at most ten outdated VMs and ten holds of each, the confirmation at most ten sessions of each kind; "Show all {n}" leads to `/o/:org/workgroups/:wg/vms`, filtered to the VM and the kind.
While a hub names no number of the outdated VMs, the link stands without one, "Show all", as long as the hub says there are more (`outdated_more`).
The row reads no more than it shows (`outdated=10`); the list page reads all of them and offers "Switch now" of each VM as well, on its first row that the filters and the search leave.

### 7.3 Devices (`/o/:org/devices`)

The card judges the physical host only ([`08-monitoring.md` §1.2](08-monitoring.md#12-device-monitoring-judges-the-physical-host-only)): its bars, badge, warning and state come from host values, and the VM rows below it keep their guest values and lifecycle events as their own.
The i symbol beside its measured values names their source (measured on the physical device by its runner; the VMs below have their own values) (`devices.item.values.info`, C15); the values end with one line that names the macOS memory pressure and the host's swap as not measured, since no runner reports them.
The measured values open by themselves only for the warnings of the host beside its name; a VM's memory alarm or a VM set aside never opens them.

- **The one place of a device** (ADR-760, ADR-642): each device of the organization is shown here once, as its card,
  and nowhere else in the organization's pages.
  Besides what the next point lists, the card shows what the monitoring
  overview (§9.1) measured: the age of the newest value (greyed when stale), "Unreachable", a stopped synchronisation
  (`sync_fatal`), the disk as a third bar of the same style ("10 GiB of 100 GiB disk space in use"; its share is the hub's
  `disk_share`, the client computes none, so without it there is no disk bar), network ("Network:
  ↓ … ↑ …", the hub's rates, else the totals), uptime ("Running for …") and the prepared VMs ("Prepared VMs: 1"), and the
  buttons "VMs of your workgroups (n)" – the first ten of its VM, session and work VM rows follow the card, as
  §9.1 describes them, and "Show all {n}" leads to their list page (§12.3c C3) – and "Charts".
  Beside the memory bar stands the installed RAM the runner reports (`memory_total_mib`)
  with the words that the bar leaves out the reserve the system keeps ("32 GiB installed; the bar leaves out the
  reserve of the system"; the client computes no reserve, E-58), so the bar's "18 of
  28 GiB" is never read as a second figure of the same memory; the sample's own CPU and memory figures are not shown
  (the bars carry the hub's, the charts both series), and the details leave out what a bar names (the installed memory is
  never a detail, it always stands beside the memory bar; the free disk only while there is no disk bar).
  R-7.2 stays met on the card: CPU and RAM by their bars, storage by the
  disk bar or the free disk, network, runtime as uptime, reachability as presence and "Unreachable", state as presence
  and a stopped synchronisation, free capacity as the rest of the memory bar, the prepared VMs and the capacity badge;
  the history of each in its charts.
- List: the page "Devices" shows the ten newest devices as a card table in the hub's order (`GET /v1/orgs/{org}/devices?retired=none&limit=10`) and "Show all {n}" with the hub's total to `/o/:org/devices/all`, the windowed list of every device with a search and, for admins, the filter "State" (`?state=retired`).
  The name of a device opens its detail: the card, and of each opened level – VMs, the sessions of a VM, the work VMs of a session – the first ten entries with one link to the list page `/o/:org/devices/:device/vms` (`?vm=` for one VM), which lists every one.
  The list page reads the hub's pages of the device's VMs (`part=device`) or, with `?vm=`, of the sessions of that VM (`part=vm`) with its cursor, so it also reaches sessions the bounded overview of the organization leaves out.
  The hub orders the VMs by their creation and the sessions by their last activity, newest or oldest first.
  With `?session=` it lists every work VM of that session (`part=session`), by ID; the link below the work VMs of a session leads there, on the page of the sessions of a VM only below a session with more than the 100 its page holds.
  A read that failed for one opened VM stays named until that VM is read or closed; the answer for another VM does not take it away.
  The retired devices are the organization's own ones (`?retired=only&kind=org`), so their number is the number of the list; the page of one device asks for that device alone (`?device=&limit=1`).
  While the log names a platform device, the page also reads the ten newest retired ones among them (`?retired=only&kind=platform&limit=10`), only to leave them out of its list; while the hub has more of them, the list shows only the devices the hub names.
  The detail stays open when newer devices push its device out of the ten; it closes when the organization no longer has the device.
  From then on this one device is read on its own (`?device=&limit=1`), again every 15 s, so the detail never shows what an earlier read said.
  The page of the device `/o/:org/devices/:device`, where a name of the list page leads, shows the same detail with the first ten VMs always in sight.
  The open detail reads what it shows and no more: the device with its first ten VMs (`GET /v1/monitoring/overview?part=device&device=&limit=10`) and, of each opened VM, its first ten sessions with at most ten work VMs of each (`?part=vm&vm=&limit=10`), again every minute; the page itself reads no measured value.
  The numbers of these levels and of their links are the hub's (`vms_total`, `sessions_total`, `workvms_total`).
  The card shows: label (decrypted `device.profile`), kind (platform/org), online state,
  last seen, agent version, assigned workgroups (chips bounded as in §7.1) or **"Whole organization"**, first the
  device's **load** (rule E-71, ADR-819 §10): its one load score in percent ("Load 63%", the number the hub places new
  sessions by) with its two inputs as two bars of one style, one under the other – the CPU use and the RAM use of the
  whole device ("CPU 63% in use", "Memory of the device 47% in use"; they carry no verdict and are never red; each
  percentage is written for the locale through `Intl`, `formatPercent`, §12.3c C10) –, all
  read from the hub's `load` of the row; a score the hub does not count as fresh (`load.fresh`, the client judges no
  age) is greyed with "no current measurement", a device that never reported one shows a dash ("Load –"); no second
  card, list or page shows the score.
  Then the memory bar of the VM budget ("229 of 488 GiB memory in use"), red
  while the hub names the really free memory short
  (`capacity_reasons`, CAPACITY-STATE; the figure and its verdict are the hub's `memory_use`: room, not load) – and
  under the memory bar the memory promised to the VMs and the VMs waiting in the device's queue
  ("16.4 of at most 56 GiB promised to VMs · Queue: 2 VM(s) with 16 GiB"; the queue only while VMs wait), so measured use
  and promise stand apart, the **capacity-low badge** when `capacity_low` (`03-api.md` §4.6.2) with what the hub found
  short ("Capacity low: memory", "All memory for VMs promised" and "VMs waiting for memory", joined by " · ", and "Free
  memory not reported" for a runner that reports none; red while the host itself is short, amber for the promise, the
  queue and the missing report alone; the plain "Capacity low" from a hub that names no reasons; the client decides no reason itself,
  and the memory bar takes its red from the same reasons; the CPU is no reason of the warning any more - the reason
  `cpu` ended with E-71, and a hub that still names it is read without it) and its (i): the rule with the device's
  really free memory, promise, queue and threshold, each with the hub's verdict (a hub that names no reasons is said
  to be older instead; an (i) still open when a poll ends the
  warning stays and says that the warning has ended); the fleet page (`/platform/fleet`) shows no such badge: low
  capacity is one of the hub's reasons of a device's one state there, and its load is the hub's `load_use` (§7.6); and the
  details CPUs (always: the CPU bar shows percent and names no cores), free disk (only while there is no disk bar), running
  VMs and active sessions - never a number of VMs or sessions the device could hold (`contracts/changes/VM-SLOTS.md`;
  the VMs themselves with their workgroup and "Sessions (3)" are the drill-down of the card, ADR-760); for a platform device the line "Organizations served: 12" and, when it joined this
  organization by itself, "Joined by itself, without an assignment by an admin" (`serves` of the hub's list, ADR-471;
  its sessions and VMs are not repeated, the details above name them).
  The rows come from the verified log, the presence from the hub's list (newest enrolment first; the list page reads pages of 200): while older pages exist the list ends with the last device the loaded pages
  name, and on the list page scrolling reads the next one; once the hub's list is complete every device of the log is shown (one
  the hub did not send with "status unknown") except one whose hub row carries `retired` (ADR-1006: in no list, count
  or choice; its admins see the owed removal instead).
  The presence poll (every 15 s while visible) and a log change read
  the loaded pages again (one request per page) and re-render only rows whose presence changed.
- **Open device invitations** (admin): the ten newest with the hub's total and "Show all {n}" to `/o/:org/devices/invites`; the hub filters them (`kind=device&state=open`).
- **Add org device** (admin): choose workgroups → code + instructions block:
  `agent-runner enroll --hub <origin> --code <code>` (copy button), expiry 24 h default; the device appears live when
  it accepts.
  Invitations carry the keys of the chosen workgroups, so only workgroups whose current key the admin holds are
  offered ("You can add a device as soon as a workgroup is unlocked for you").
- **Assign platform device** / **assign to a further workgroup** (admin; any writer in a private org): every
  workgroup that is not archived; candidate list (`GET /v1/workgroups/{wg}/device-candidates`, pages of 100 in the
  hub's order; the hub searches them, §12.4), platform-log verification, batch.
  The batch wraps the keys the admin holds; the transition rule of ADR-058 §2 (`compatSkip`)
  withholds a workgroup key the admin reads only by inheritance and did not create, which the key holders deliver by
  catch-up.
- **Assign to the whole organization** (admin; ADR-075 §5): one batch `device_assign_org` + wraps (`OK`, the `WK`s
  the admin holds, own `CK`); the dialog states plainly: "The device will run tasks of every workgroup, also of
  workgroups created later.
  To run them it receives the keys of every workgroup: whoever controls the device can read
  their tasks, chats and whiteboards and the access data of their members.
  To keep a workgroup off the device, assign
  it to single workgroups instead."
  **Remove from the organization** (`device_unassign_org` + rotation batch; not for a platform device that joined by itself, which would join again: for it "Unpair" alone, ADR-471).
- **Where the tasks of a workgroup run** (`PUT /v1/workgroups/{wg}/placement`, writers): always "Automatic" (rule
  E-78: a workgroup has no default device); the dialog offers only the test workgroup's "a VM of its own per task"
  (ADR-112), and saving sends no device, which clears a default stored before.
  While one is stored (`default_stale`), the dialog warns above "Save" that saving removes it for good, also without a change: a warning, never behind the i symbol (C15).
- **Unassign** from a workgroup / **Unpair** (remove from org): confirmation ("the device loses access to new
  content; content it already read stays on the device") + automatic rotation batch (§7.1).
- **Retired devices** ([ADR-1006](../adr/1006-retiring-a-device-that-will-not-return.md)): a device of the log whose
  row in the hub's list carries `retired` is not in the list, in no count and in no device choice (composer, default
  device, assignment).
  For an admin, a notice above the list names the retired **org** devices that are still members, the ten newest with "Show all {n}" to the list page (`?state=retired`; the hub filters, `retired=only`):
  its name, "Retired by the platform operator", the time (relative, the exact time on demand) and the operator's
  reason, with the one action "Remove from the organization" - the "Unpair" above with its confirmation and rotation
  batch.
  One visible sentence says to remove each device, so that it cannot read new content (`devices.retired.remove-each`); why they are here stands behind the i symbol (`devices.retired.info`).
  A retired platform device is only left out (the root's decertification takes it out of the log, and the
  rotation job unassigns it).
  Members who are no admins see nothing of it.
- Rename (admin, `device.profile`).
- **Runner below the minimum version (KONZEPT E-89).**
  The card of a device whose `runner_version` the hub judged `below_minimum_version` shows the red badge "Outdated" / "Veraltet" followed by the running and the minimum version, "Runner 1, minimum version 2 – gets no new work" / "Runner 1, Mindestversion 2 – bekommt keine neuen Aufträge".
  A runner that reported no valid version (none, or one out of form) reads "Runner version unknown, minimum version 2 – gets no new work" / "Runner-Version unbekannt, Mindestversion 2 – bekommt keine neuen Aufträge".
  The platform overview (§7.6) shows no badge: there an outdated runner is one of the hub's reasons of the device's one state, and the page of one device names both versions under "Runner version".
  A device that meets the minimum, a malformed value or an older hub without the field shows nothing; the client judges nothing itself.
- **Names of devices without a label.**
  The runner proposes a name from the hardware (`name_hint` of the hub's device
  lists, `03-api.md` §6.2: "Mac Studio M5 Ultra", "MacBook Pro M4 Max", a Linux computer's maker and model, else the
  host name).
  Wherever a hub list names the device – this list (the one card of a device, ADR-760; the monitoring pages name
  no device) – a device without a label is shown by that proposal; "Device without a name" only
  remains while neither is known.
  An admin's client writes the proposal once as the label of every device without one
  when it opens the full device list `/o/:org/devices/all` (no dialog; only after every page of the org's `device.profile` events was read –
  at most 20 pages of 1 000, a longer history writes nothing –, at most once per org and sign-in).
  No other page of the organization starts it, neither the page "Devices" nor the page of one device, because it reads the whole device list and a page asks the hub only for what it shows (ADR-796); until then every list shows the proposal.
  A label a person
  set is never replaced: a device counts as labelled when any `device.profile` event names it in its unchecked header
  (`ref`), whatever the reader made of it – verified, unverifiable or still pending.
  The set is built from the pages as
  the hub answered them (plus the profile events the store holds from the live channel), never from the store alone,
  which evicts old entries; an event of these pages whose header names no device writes nothing at all.
  `agent-platform device list` does the same for an admin (all pages of the profile events, the same rule), and
  `device add --this-computer` names the new device after its Mac right away under the same rule.
  Since ADR-3033 the label written is "<host name> · <hardware>" when the hub names the host name of a platform device (`host_name`), the host name alone without a hardware name, and the hardware name alone while no host name is known or the two together exceed the label limit.
  It is written only while the device has no label: directly before each write the client reads every page of the profile events again and writes only while no event names the device; a rename in the short moment between that read and the write is not excluded, as with the first label before.
  A label that exists is never replaced, also one that is only the hardware name (an earlier proposal): this list and the fleet page (§7.6) name a platform device whose label is missing or exactly its hardware name by its host name instead, without any write.
  A computer without a model proposes its host name as its hardware name: when the hardware name is the host name (equal but for case and surrounding space, or the full host name whose first label it is) the first label is the host name alone, and the fleet page shows the name once and not again as hardware.
  The client also runs it when an admin opens the full device list `/platform/fleet/all` (once per org and sign-in, a failure at the next open; no other page of the fleet overview, for the same reason as above), and `agent-platform device list` does the same.

### 7.4 Platform invitations (`/platform/invites`, `platform:inviter`)

Shown to users with the role `inviter` and, while the root-signed switch `open_platform_invites` is on, to every user
(both read from the verified platform log, ADR-079); a user without the role sees only its own invitations.
The page
"Invitations" is in the category "Platform" of the main navigation, shown only to these users
([ADR-765](../adr/765-header-without-navigation.md)).
Create (code generated client-side, `POST /v1/platform/invites` with `invite_id` and the validity in hours; the hub sets the expiry by its own clock), show link/code once,
list open/used/revoked/expired, newest first: the page shows the ten newest with the hub's total, "Show all {n}" leads to `/platform/invites/all`, which reads further pages while scrolling (§7.1); revoke.
The list page has the orders newest and oldest first and a search by the ID, both the hub's (§12.3c C4).
Its window holds at most 100 rows (§12.4), since an invitation row is heavy (`INVITES_MAX_ROWS`, ADR-086 §1 "Weight, not only rows"): 200 rows measured 6 001 elements, over the page budget of 6 000 (KOR-35).

### 7.5 Org switcher

Header control listing the orgs from `GET /v1/me` with decrypted names (more than ten are searched, §12.4); switching
changes the SSE `org` parameter and reconnects the stream.
"Create organization" (non-private genesis with a new default workgroup) is available to
every user; such an org cannot use platform devices until DFX grants platform access (ADR-026); the device
screen says so.
Private organizations are only created from a platform invitation.

### 7.6 Platform devices and VMs (`/platform/fleet`, `platform:admin`)

Shown to platform admins: users whose verified platform log grants the role `operator` or `inviter` (the switch
`open_platform_invites` grants nothing here); "Devices and VMs" is the first page of the category "Platform" of the
main navigation, next to the platform invitations ([ADR-765](../adr/765-header-without-navigation.md)).
Anyone else gets the neutral "not available" page (§12.6); the hub refuses them too and records every read
(`GET /v1/platform/fleet`, `03-api.md` §4.11, `08-monitoring.md` §6.2).

**Device values are host values** ([`08-monitoring.md` §1.2](08-monitoring.md#12-device-monitoring-judges-the-physical-host-only)): what these pages say about a device - its figures, its one state, its free capacity, "needs attention", order and filters - comes from its physical host only.
A VM's guest values (memory light, alarms, pressure, OOM kills, swap) and its lifecycle events (set aside, failed start) belong to that VM; the pages show them only on the page of one device, in its VM groups and VM lines after the drill-down, never as a value of the device.
The landing page and the full list are device lists: they show no guest memory alarm and no VM attention anywhere - no banner or warning sentence, no figure of VMs that need attention, no red or warning tone for set-aside VMs -, also not labelled as about VMs; their VM inventory, counts and navigation stay, in a neutral tone.

**A calm page with two sub-pages** ([ADR-796](../adr/796-calm-pages.md), §12.3c); what the two points below list is
all still shown, in these places:

- **The landing page** `/platform/fleet`: the free capacity of the platform, the tiles, the charts, the filters, at most five devices as one row each, "Show all" and the work starts, in this order.
  **The free capacity** opens the card of the tiles, before every tile (contracts/changes/FLEET-FREE-CAPACITY.md): the hub's `free.pct` as "38.1% free" / "38,1 % frei" with a short bar whose fill is the free part.
  It always shows its one decimal place ("38.0% free"); with nothing free the bar is empty and the figure is red.
  It has the look of the head figure of "Model availability" (`ui/calm/FreeShare.tsx`, one component for both), and it is no tile (C14).
  Beside it stands "10 of 14 devices usable" / "10 von 14 Geräten nutzbar", the hub's `summary.usable` of `summary.devices`; without `usable`, as an older hub answers, it is left out.
  On a phone the figure and the count stand on one line with the bar below them in the full width, and the tiles stand 8 px apart, so the page keeps within the calm-page height (C2; ADR-3035 names the measured heights).
  The i symbol of the card's heading says what the figure means: for each device the resource it has least of left counts, weighted by its CPU cores; below it stand the time of the step and the number of measured devices.
  It also says what counts as usable, which the state alone decides: a device that is online or restricted by low capacity alone, even if starts on it keep failing.
  The figure is the newest computed 300-second step of the chart "Free capacity of the platform", never a figure of the page's own.
  It therefore equals the last computed point of the chart in the ranges 1h, 5h and 24h (the default); the last point of 7d, 30d and 90d averages a longer step and may differ.
  Without a current measurement (`free` or `free.pct` null, or an older hub) the page says "No measurement of the free capacity right now." with no bar, no 0 % and no older value.
  The tiles are the four states of the hub's `summary.states` (offline, paused, restricted, online), then active sessions and VMs: six figures (C14).
  The four state counts are the hub's and add up to its `summary.devices`; the page counts no state of its own (E-58).
  That number stands once on the card: in the line of the free capacity ("10 of 14 devices usable"), and below the first state ("of 9 devices") only while the hub sends no `usable`.
  A state tile that counts a device takes the tone of its state (offline bad, paused and restricted a warning); a tile at zero and the tile online stay calm.
  An older hub without `summary.states` shows a dash in each of the four tiles, never a zero it did not count.
  Two figures the page had as tiles of their own before the one state are lines of tiles (contracts/changes/FLEET-SUMMARY-TOTALS.md, no tile and no sum of the page).
  Below "Restricted" the hub's `summary.capacity_low`, "3 devices low on capacity" / "3 Geräte mit knapper Kapazität", which counts a device whatever its state and so is no part of the restricted ones.
  First in the line of "VMs in total" the hub's `summary.test_vms_total`, "3 test VMs" / "3 Test-VMs".
  An older hub without them shows neither line.
  The figure VMs reads "VMs in total": the hub's `summary.vms`, the whole inventory; that it also counts reserve, stopped and set-aside VMs stands behind the i symbol of the page (`platform-fleet.info`).
  A figure an older hub does not send (active sessions) reads "–", never zero.
  A line above the tiles says that the page is read again every 15 s ("Live: updated every 15 s").
  The hub keeps the answer ready and builds a new one with every read; every page of the overview reads it the same way (`ui/screens/platform-fleet/useFleet.ts`).
  An answer the hub marks `outdated` (built more than 5 s before the request, after a pause in reading) is shown, but not as live: in place of the live line a quiet status says that the page is updating and names the hub's `built_at` as the page shows times ("Data as of 3 min. ago" / "Stand vor 3 Min.").
  Such an answer is read again after 1 s, at most five times in a row, then with the 15 s poll; the line stays while the answer is outdated, and a current answer brings the live line back.
  The page judges no age of its own, and an answer without a valid `built_at` (an older hub) reads as live.
  While the hub has no answer stored (before its first one, or when the stored one is gone), or the stored one misses a change of a device it would show, it refuses with `503 unavailable` and `Retry-After`.
  That is no failure: the page keeps what it shows (before the first answer "Loading…") and reads again after the given time, at most ten such answers in a row, the tenth shows the failure with its code and the poll goes on.
  The list pages of the VMs and of the organizations of one device wait in the same way (`useBuiltRead`) and are read again every 15 s.
  An `unavailable` without `Retry-After`, `forbidden`, a network failure and every other failure show "The overview could not be loaded." with its code at once.
  A shown answer with a `built_at` no longer reads as live from the first failed read on, a `503` with `Retry-After` included and also after the tenth: it shows the quiet status with its `built_at` in place of the live line until a current answer brings the live line back.
  When the page is shown again after a pause, the shown answer with a `built_at` no longer reads as live at once, before the read that follows, and stays so while that read is slow or fails, until a current answer brings the live line back.
  An answer of a read that left before the page was shown again is shown but never as live while the read after it has not answered, and dropped once that read answered; the number of the read decides, not the order of the answers.
  An answer without a `built_at` (an older hub) stays as it is in all these cases, and a page that becomes hidden changes nothing and reads nothing.
  Nothing is read again while the page is hidden, one wait runs at a time, the poll skips its read while such a read is scheduled (it comes within 15 s) or while a read that left within the last 15 s is still out, a page shown again reads at once in place of the scheduled read, and a late answer of an older read never replaces a newer one.
  The figure active sessions is the hub's `summary.active_sessions`, with `summary.active_vms` below it as "n active VMs" (agent VMs with a session and running work VMs, which run no session of their own).
  The hub's `work_state` (contracts/changes/FLEET-ASSIGNMENT.md) adds no tile: its figures are lines of the tiles (C14); from `lg` the tile of the active sessions, which holds the longest of them, takes two columns of the row.
  Below active sessions: "work executing: n · queued: n · waiting for a VM - work: n, CI: n, sessions: n" (work VMs executing, central starts queued at the hub, and the hub's counts of the starts waiting on a device for a VM per kind; the page adds nothing up).
  While the hub names listed devices without a fresh queue (`queues_unknown`), the line adds "VM queue not known on n devices", so the counts never read as complete or as zero.
  Below VMs: "warm pool ready: n" (the hub's `hardware_total.pool_ready`), the hub's test VMs per kind (`summary.test_vms`) and "executing - CI: n · test run: n", the test VMs executing now, never counted as work.
  A line the hub does not send (an older hub) is absent, never zero.
  The hub's `summary.memory_alarms` is no figure, banner or sentence of this page (`08-monitoring.md` §1.2).
  **The charts** stand between the tiles and the devices, in a disclosure "Capacity over time" / "Kapazität im Verlauf" that is open at load, an exception to C6 of 2026-12-26 (ADR-3035).
  A person can still close it; the choice stands in the address (`?charts=0` closed, `?charts=1` open) and its padlock keeps it.
  The charts of one device on its page stay in a disclosure closed by default (C6).
  Opened, it reads `GET /v1/platform/fleet/series?range=` and shows two compact charts with the shared chart component, one below the other at every width, each in the full width of the section (ADR-3757), and the range switch of the monitoring (1 h, 5 h, 24 h, 7 d, 30 d, 90 d; 24 h by default, `?fleet_range=`) on the line of its heading, only while it is open.
  The first chart is the platform's free capacity in percent per step (`free_pct`), one line of the hub's total, "Free capacity of the platform" / "Freie Kapazität der Plattform".
  Its data table also names the devices behind it per step: those that reported (`devices`) and those with a figure (`measured`), so a device without a figure is told and never hidden in the line; they are no chart of their own.
  The second shows the work the platform carried per step in CPU core hours (`core_hours`).
  On the wide screens both plots are 80 px high with their time axis (`OVERVIEW_HEIGHT`, the shared chart's `height`), lower than a chart of the monitoring page, in compact cards (the chart's `compact`) without a legend (`legend` false): each has one line, whose name repeats its title, and the tooltip and the data table still name it.
  Below 861 px each compact card draws its chart across its content width, 64 px high, with its value range and its newest value in one row above the drawing and its time range below it (§12.1, ADR-3670).
  These charts and the five rows of the devices (below) kept the landing page with the charts open and drawn within C2 (§12.3c) while the charts stood side by side, measured in the volume gate with the app shell and a day of the hub's fleet steps; ADR-3035 names the figures.
  Without the charts, develop at `32c791ac` was already 1 390 px high on the desktop with ten rows, over the 1 385 px of C2.
  One below the other (ADR-3757) the second chart's card adds 162 px on the desktop, about 1 502 px, so the page is an accepted exception of C2 (`C2_ACCEPTED`, ADR-3757 point 9); the phone height is unchanged.
  A step without a value, and a step the hub has not computed yet (`computed: false`), is a gap of its line, never a zero.
  A range without any value reads "No data", a failed read is a sentence with its reason, and the charts load only while the disclosure is open.
  **The rows**: each row shows, in this order, the device's own name, its one state, its free capacity, the last contact, its active work, the number of its VMs and the row menu with "Copy ID".
  The name column shows only the device's own name (or "Device without a readable name"); the hardware model of the runner stands smaller below it, where the name does not already say it.
  A label that also writes hardware (the hardware name, a chip or a size such as "96 GB") is shown without it, for example "runner-07" for "runner-07 Mac Studio M3 Ultra" (`shortLabel`).
  The whole label stays the title of the name's link, a term of the search and a value "Label" on the device's page.
  A label that is nothing but hardware, and the hardware name of a device without a label, stay whole, and a name that more than one listed device shows gets its number as before.
  Since ADR-3033 a platform device whose label is missing or nothing but hardware is named by the host name the hub serves (`host_name`), so devices of one model read apart without a number; a hardware-only label then stays the title of the link and the value "Label" on the device's page, and the hardware name the value "Hardware" there.
  A hardware name that is only the host name is no hardware: it stands neither below the name nor as the hardware on the device's page.
  The search and the order by name on the full list use the shown name; "· no. n" remains only for names that are truly equal.
  The number of a device whose host name or hardware name is shown, also as its label, is the hub's `name_number`, counted over all listed devices, so a page that reads a few devices names each as the full list does.
  The hub cannot open the labels, so a device keeps that number when others of its hardware name have a label; devices of one label are numbered by the client among those the page read.
  **One state**: a row shows exactly one state label, the hub's `status.state` in words: "Online", "Restricted", "Paused" or "Offline" ("Online", "Eingeschränkt", "Pausiert", "Offline").
  No second label stands beside it: what made the state - offline, paused, low capacity, the runner below the minimum version, a device state other than active, not reachable by its newest sample - are the hub's `status.reasons`.
  The reasons are the hint of the label in words, each with since when where the hub names it (its title, read by a screen reader after the label); the page of one device lists them.
  A low capacity names what is short in the words of the capacity badge of the devices pages, from the hub's `capacity_reasons` and `capacity.vms_queued`.
  For example "Capacity low: memory · All memory for VMs promised · VM starts queued: 3" ("Kapazität knapp: Arbeitsspeicher · Arbeitsspeicher für VMs ganz zugesagt · VM-Starts in der Warteschlange: 3").
  An older hub without `capacity_reasons` reads "Little room left for new VMs".
  Failed starts are no reason of the state and set no "needs attention" (08-monitoring.md §1.2, contracts/changes/FLEET-STATE-STARTS.md); the code `start_failures` of an older hub reads "Another reason".
  The hub's `start_failures` is a detail of the scheduling, apart from the state: while the hub counted any in its window, the i symbol "Starts that did not come up" / "Nicht zustande gekommene Starts" beside the row's active work, and on the page of one device a value of that name beside the active work, say their count, the window and what they mean for new work.
  While the hub counts operations that wait for their start (`operations_waiting`, 03-api.md §4.5), the page of one device and the device card of the organization show the badge "Operations waiting" / "Operationen warten" with their number and the age of the oldest; it is no reason of the state either.
  The badge comes, changes and goes with the live frame `device_waiting` (03-api.md §5); after a reconnect both pages read their list again.
  For example "4 starts did not come up in the last 30 minutes – new sessions go to another device while one can take them" ("4 Starts kamen in den letzten 30 Minuten nicht zustande – neue Sessions gehen an ein anderes Gerät, solange eines sie übernehmen kann").
  Below the threshold "… – it keeps getting new sessions below 3" ("… – unter 3 bekommt es weiter neue Sessions"), and on the device's page without any "None in the last 30 minutes".
  The words are neutral, never "its VMs fail to start": the hub also counts starts without a model access because of the device (`agent_hub.scheduler.health`).
  A device state other than active names the hub's device `state`: "Its device state is not active: Waiting for certification" apart from "…: Decertified" ("Wartet auf Zertifizierung", "Dezertifiziert"); any other state reads "Another state", never its code.
  A reason the page does not know reads "Another reason"; an older hub without `status` reads "Not known", never a state of the page's own.
  Below the name and the model a row says "Differs from the other devices" / "Weicht von den anderen Geräten ab" for a device the hub names a `feature_difference` for (rule E-78, contracts/changes/FEATURE-DIFFERENCE.md), followed by the features it has more and those it lacks: "only here: ci.checks · missing here: vnc" / "nur hier: ci.checks · fehlt hier: vnc".
  That is no state and no reason of one: it describes the device, so it stands with its name, never beside its one state.
  The page compares no devices; without the field, or with a malformed one, it shows nothing.
  Below it a row says what fills the device's disk, from the hub's `storage_notice` (contracts/changes/STORAGE-NOTICE.md): "Disk too full for another VM" / "Speicher zu voll für eine weitere VM", or "Disk too full for the next image build" / "Speicher zu voll für den nächsten Image-Bau" where the hub names that need, with the free and the needed space,
  and "Stopped VMs held for long" / "Gestoppte VMs lange festgehalten" with their number and size.
  The page of the device also names each cause with its number of VMs and since when the oldest holds; the causes it does not know stand together as "Another reason" / "Anderer Grund".
  This is no state either; without the field, or with a malformed one, the page shows nothing.
  **One figure of the free capacity**: the column "Free capacity" / "Freie Kapazität" shows the hub's `load_use.free_pct` as one percentage with one bar, "38% free" / "38 % frei", the bar the free part; the resource that binds (`load_use.binding`: CPU, memory or disk) and the time of the measurement are the hint of the cell.
  The bar warns from 20 % free down, the limit of the meter (§12.3a) read from the free side; at 0 % it is empty and the figure itself is red, grey once it is the last report.
  No row states the use: every percentage of a device on these pages is what is free of it.
  The i symbol beside the head of the column says in one sentence what the figure is (C15).
  Below `md` the table has no head row, so the i symbol beside the heading of the devices (`platform-fleet.devices.info`) says the same sentence there (`platform-fleet.devices.info.load`, hidden from `md`), on the landing page and the full list.
  A figure whose measurement is not fresh (`load_use.fresh` false) or of a device that is not online is greyed with the words "(last report)", never shown as current; a device without `load_use` shows a dash.
  The rows show no CPU, RAM, disk, cores or installed sizes: these stand on the page of one device.
  The switch `fleet_device_hardware` (contracts/changes/FLEET-HARDWARE.md) stays in the hub's switches, and `GET /v1/config` still names it; its values stand in `src/agent_hub/features.json`.
  Nothing reads it any more: the rows, the full list, the page of one device and the hardware sums in the i symbol show the hub's values whatever the switch.
  The hub serves the physical RAM of the sample, `disk_free_bytes` and the disk sums of `hardware_total` whatever the switch as well (`agent_hub/platform/fleet.py`).
  Each row also shows its active work, the hub's `active` as "n sessions" and "n active VMs", and a dash where the hub sent none.
  Below the number of its VMs a row names the groups that hold any in words, for example "1 agent VM · 4 reserve VMs · 2 stopped"; a device without VMs reads "0".
  A pool, stopped, set-aside or stale VM counts in the inventory only, never as active work: what is active the hub decides (`03-api.md` §4.11).
  Set-aside VMs appear in a row only in the neutral words of its groups ("2 set aside"), never as a notice, a warning or in red.
  **The filters** below the head of the devices card: a search by name, the order, the state with exactly the four states and the kind.
  The page reads `GET /v1/platform/fleet?part=overview&limit=10` with the chosen `state`, `kind`, `sort` and `dir` (contracts/changes/LISTS-ADMIN.md): the figures of the platform and at most ten devices of each of its two lists, never a VM.
  The hub applies the order, the state and the kind on change to all its devices, and until its answer comes the rows of the choice before stay.
  The labels are sealed, so the hub cannot search or order by them: the search opens the full list with its text, the filters and the order, typing reads nothing, and the head "Device" orders nothing here.
  A click on the head of a sortable column orders the rows, a number with the most first, the free capacity with the least first, a second click turns it; the order "State" follows the precedence of the hub, offline first, then paused, restricted and online.
  There is no total row: the number of devices stands below the first state tile.
  The installed hardware of the listed devices stands in the i symbol beside the heading of the devices (`platform-fleet.devices.info`), below where the values come from.
  It is the hub's `hardware_total`: the logical CPU cores, the RAM and the free of the total disk, each with "reported by n of m devices" while not every listed device reported it.
  A sum no device reported is left out, and an older hub without `hardware_total` adds nothing.
  These sums stand there only: the i symbol of the full list names the source of the rows alone, and no row or tile holds them (one place per figure, rule E-61).
  "Show all {n}" leads to the full list, {n} the hub's number of devices (`summary.devices`), never the length of the list the hub may cut.
  While the state alone narrows the rows (an order alone changes no count), the link names the hub's count of that state, "Show all {n} matches" / "Alle {n} Treffer anzeigen" ({n} from `summary.states`), whether the hub cut the list or not.
  With a kind it names the hub's number of the listed devices under the filters (`total`); while the hub cut its list it reads "Show all matches" / "Alle Treffer anzeigen" without a number: the page counts no rows of its own (CONTRIBUTING.md, the client computes no count).
  The card of the rows names no number beside its title.
  The landing page shows the first five rows of the chosen order at every size (`LANDING_ROWS`, the shared table's `limit`, so no further row is rendered), as stacked cards below `md`, and "Show all {n}" appears once the hub has more devices (or matches) than the page shows, so every device stays reachable.
  Otherwise the same place holds "Open the full list" / "Vollständige Liste öffnen" (`platform-fleet.full-list`), so a small fleet keeps its way to the filter "needs attention" and the orders by hardware of the full list; it takes the chosen filters along in the same way.
  "Show all {n}" takes the chosen state, kind and order along to the full list, and the search its text as well (`showAllAddress`: `#q=`, `?state=`, `?kind=`, `?sort=` with the column), so each filtered match the five rows do not show is reached there; the full list orders a column in its one direction, a number with the most first and the free capacity with the least first.
  What the hub cut stands above the rows.
  The i symbol of the card of the rows names their source: each row is a physical host with its one state and its free capacity, and the details and the values of its VMs are on the page of its device (`platform-fleet.devices.info`, C15).
  No sentence about memory alarms stands on the page.
  Until the hub has answered the filter or the order just chosen, also after a failed read, the rows are marked as busy and "These devices still belong to the previous selection." / "Diese Geräte gehören noch zur vorherigen Auswahl." stands above them (`platform-fleet.devices.pending`), outside of the part marked as busy.
  Without a row the list says that it is loading, never that no device matches, and after a failed read nothing beside the error.
  The page holds the first ten of the hub's order, the newest enrolment first until an order is chosen – the page picks none by a rule of its own.
  After the devices stands the section "Scheduling: central work starts waiting" (`08-monitoring.md` §4.3), scheduling and no device monitoring: closed by default, its summary in sight, on how many devices central work starts wait (the hub's `waiting_total`, no total of the page's own).
  Opened, it lists the at most ten devices of the hub's `waiting`, the oldest wait first, each with the hub's central waits, oldest wait and reasons in words and the device's own queue in a column of its own, never added to the central waits; no task, session or text.
  With more devices "Show all {n}" leads to `/platform/fleet/work-starts` (`FullListPage`, list `platform.fleet.work-starts`): every device with waits in the same row, the oldest wait first, with a search by name, hardware name or ID and the orders "most central waits" and name.
  An older hub without `work_starts` reads "not reported", never zero, and a wait sets no notice, figure, tone, order, filter or "needs attention" of a device.
- **Every device** `/platform/fleet/all` (`FullListPage`, list `platform.fleet`): the same row per device - name with its model, one state, its free capacity, active work and VMs - in the hub's order, the newest enrolment first (the default, "newest first").
  It has a search by name, the further orders by state (offline first), name, least free, most active sessions and most VMs, and the filters state (the four states, visible), kind and "needs attention" (`?attention=yes`, the host needs attention as before the one state; both behind "More filters").
  It keeps the orders it had before the one state, with their address values (`FULL_LIST_SORTS`): type, model, chip, variant, most CPU cores (`cores`), most memory (`ram`), largest disk (`disk`), least CPU, memory and disk free (`cpu`, `memory`, `disk_use`, by the hub's `free_shares`, which the page of the device shows).
  A device without the value comes last in an order of a number and first in an order of a text.
  These orders and the filter stand on the full list only: its rows show no column of them, and the landing page offers neither.
  The rows of the full list follow the landing page: no guest memory alarm, no VM attention and no warning tone for set-aside VMs.
  The text of the landing page that names the source of the rows stands behind the i symbol beside the heading of the list as well (C15), without the hardware sums of the landing page.
  An older address with the filter `online` of the list before the one state (`?online=online`, `offline` or `paused`) opens with the filter of the same state, and the old key leaves the address.
  The search also finds the hardware name and the ID of a device (pasted from its copy control).
- **One device** `/platform/fleet/:device`: below its name its one state, then the region "Free capacity and resources", the charts, its values and its VMs in the seven groups.
  Below the name, apart from the state, it says "Differs from the other devices" with the features, as in its row (rule E-78); that is no state.
  The region "Free capacity and resources" lists the reasons of the state in words, each with since when, and shows the free capacity (`load_use.free_pct`) with the resource that binds and the time of its measurement.
  Beside it stand CPU as cores used of the CPUs present, memory and disk as used of present, each with the hub's free share in the small line below it (`free_shares`, "6.0 GiB of 8.0 GiB" and "25% free"), and the time of the measurement.
  Where the sample has no CPU, the CPU is what the hub's load measurement leaves (`free_shares.cpu`): "83% of the whole device free" with "capacity measured 08:00" (the time of that measurement) in the small line below, greyed with "(last report)" while `load.fresh` is false or the device is offline.
  On a wide screen these values stand in five columns: the ones with a second line (free capacity, CPU, memory, disk, reachability) in the first row, the time of the sample and the hardware in the second, so the page keeps within the calm-page height (C2).
  The small line of the disk also names its free space from the same sample (`disk_free_bytes`, "90 GiB free (90%)").
  "Reachability" is a value of the sample, not a second state: "Reachable", or "Unreachable" in red while current, each with the time of the sample; "Not known" without a sample; an old report is greyed with "(last report)" and no longer red.
  The reason `not_reachable` of the state stays.
  It also shows the hardware: the hardware model, the logical CPU cores (`capacity.cpus`), the installed memory (`capacity.memory_total_mib`) and the size of the VM volume (`disk_limit_bytes` of the newest sample); a value the device did not report is a dash.
  A value of a sample past its `stale_at`, or of a device that is offline, is greyed with the words "(last report)"; a missing free capacity reads "Not known".
  The charts follow in a disclosure "Free capacity and resources over time", closed by default: `GET /v1/platform/fleet/{device}/series?range=` as one chart of what is free of the device and of its CPU, memory and disk in percent per step (`free_pct`, `free_cpu_pct`, `free_memory_pct`, `free_disk_pct`, every line in the same direction), with the same range switch as the landing page.
  Its values (a disclosure closed while the device is calm, open by itself while it needs attention) show kind, the age of its values, version, uptime, the last contact as a relative time with the exact time on demand, network and the organizations.
  It names the first ten organizations, and "Show all {n}" with the hub's number (`orgs_total`) leads to `/platform/fleet/:device/orgs` (list `platform.fleet.orgs`), which reads `GET /v1/platform/fleet?part=orgs&device=` page by page, the first or the last created first.
  The values also show its active work, the number of all its VMs (without the groups, which its disclosures count), the whole label where the title shows it shortened, and for a paused device since when and the reason the operator wrote (never the operator's ID).
  The VMs stand in the seven groups, each a disclosure with its count that is closed unless the group needs attention – it holds a VM set aside, or a VM whose memory raised an alarm – or the address names it (`?pool=1`).
  The page reads `GET /v1/platform/fleet?part=device&device=&limit=3` with the chosen `state`: the device, the first three VMs of each group and the hub's word on each group (`groups`: how many VMs it holds in that state, and whether one of them needs attention, also one the page did not read).
  A filter by state applies to all groups, and a group with a match opens; it offers every state a VM can have.
  Until the hub has answered the state just chosen, each group is marked as busy, names only how many VMs it has at all and shows none of the state before.
  The search over the VMs (kind, state, organization, workgroup) matches names only the client reads, so it stands on their list page: "Search VMs" / "VMs suchen", beside the filter on one line (C2), leads there with the state.
  A group that opens for a VM's attention is the drill-down of VM monitoring: it changes neither the device's state nor its free capacity.
  This page is the place of the platform overview where a VM's memory alarm and a set-aside VM are shown as such: in the group, in the VM's line with its light, and in the note of a set-aside VM.
  Its queue has one place, "VMs waiting (reserved)" of the room for VMs: the queued VMs and their memory, and below them the hub's fresh `vm_queue` as "waiting for a VM - work: n, CI: n, sessions: n" with "reasons - memory: n, …" while any is named, then "oldest waiting since" and "queue reported" with their times; a queue older than 60 s is no line.
  A work, CI or test VM shows what it does now beside its state (executing, idle, starting or not known, the hub's `assignment.activity`) and the check of a CI VM ("Check light", with "dfxswiss/agent #1888" only where the hub names the pull request for the reader's own organization).
  Among its values it shows its role, work image, core limit, the time of the report they come from ("Reported") and task (an ID with its copy control); a value the hub did not send reads "Not known".
  The value "Runner version" stands among its values as the hub judged it: "Runs 6, minimum version 5", "Runs 4, below the minimum version 5" for an outdated runner, or "Not known (the hub sent no runner version)" for a missing or malformed `runner_version`; the page compares no numbers.
  The values are those of the host (`08-monitoring.md` §1.2), and the i symbol beside them says so (`platform-fleet.device.values.info`, C15): values of the physical host, measured by its runner, while the VMs below have their own.
  Beside the network they show the macOS memory pressure and the host's swap as "Not measured", since no runner reports them; never a value of a VM in their place.
  The free disk of the VM volume (`capacity.disk_free_mib`) stands only while the sample names no disk, so the volume shows once (§12.3b), as on the device card.
  The host values of the sample (network, uptime) while the sample is past its `stale_at` or the device is offline, and the free disk of the last heartbeat while the device is offline, are greyed with the words "(last report)", never shown as current (`08-monitoring.md` §1.2); a value the sample does not carry stays a dash without them.
  Below them the region "Room for VMs" keeps measurement and reservation apart: the memory really free for VMs (`memory_measured_free_mib`, "measured"), the memory promised to VMs of what may be promised and the VMs waiting with their memory ("reserved").
  A runner before CAPACITY-STATE reports the room for new VMs already less its queue (`memory_free_mib`) instead of the measured free memory; it stands under its own name ("Room for new VMs (less its queue)"), never as measured.
  Each figure shows only where the runner reports it, the region not at all without any; for an offline device it says that the figures are its last report.
  After the values of the host, a block "Scheduling: central work starts waiting" of its own shows the device's central waits, the oldest wait and the reasons in words in one line that wraps, each label beside its value (a device with every reason keeps its page within the calm height).
  The block shows the device's own queue in a sentence apart (`08-monitoring.md` §4.3).
  The block reads "not reported" for an older hub or runner, never zero.
  A group shows its first three VMs, and "Show all {n}" leads to their list page `/platform/fleet/:device/vms` (list `platform.fleet.vms`, §12.3c C3) with the group and the state taken along.
  `n` is the hub's number of the group's VMs, under a state of those in it.
  The list page reads the VMs page by page (`GET /v1/platform/fleet?part=vms&device=`), the answer names the core limit of a VM (`assignment_cap`) as the page of the device does, the hub filters them by group and state, and the search matches the names the admin's client reads, over the rows read so far while it reads on.
  The hub orders them by kind or by the share of the memory in use, the fullest VM first.
  A VM is one line – what it is in words ("Agent
  VM") with the copy control of its ID, its state in the words of the monitoring (`monitoring.vm-state.*`, never the
  code; "Another state" for one it does not know), the memory light and the age of its values – and its values
  (size, CPU, memory, uptime, organization, workgroup, sessions, network) open below the line on request.
- **Retire a device** ([ADR-1006](../adr/1006-retiring-a-device-that-will-not-return.md); only while `features` of
  `GET /v1/config` has `device_retirement` on, and only for a user whose verified platform log grants the role
  `operator`): the one place of the action is the page of one device `/platform/fleet/:device`, at its end and apart
  from every harmless control (§12.3c C13); not on the landing page or the full list.
  For an online device it is
  disabled with the sentence that only an offline device can be retired.
  Its confirmation dialog says in words that the
  device leaves every list, that its sessions end, that it can never connect again under this identity, that nothing is
  deleted, and what stays owed for its kind; it asks for the reason (one line of 1-200 characters, the hub's rule) and a
  confirmation box ("I understand that this cannot be undone"), and only both enable "Retire for good".
  The request is
  `POST /v1/platform/devices/{device}/retire` with `confirm` = the ID of the device the page shows.
  After it the page
  goes to `/platform/fleet` with a notice that names the hub's `owed`: for a platform device that the platform root
  must still decertify it (the command in a copyable code block next to that sentence, C11), for an org device that an
  admin of its organization must still remove it.
  A refusal is a catalog sentence (`403`, `404`, `409` `device_online`,
  `400`), its code a detail on request.
  A retired device is in none of the three pages (the hub lists it no more).
- No ID is on any of these pages: an organization the admin cannot name is "a private organization of another
  person" or "an organization without a readable name", a workgroup "Workgroup without a readable name", the session
  of a work VM "one session", each with the copy control of its ID.
  A failed read is a sentence; its code is a detail
  on request.
  Plurals come from the catalogs.

The data behind these three pages, as the hub delivers it (where each value stands is said above):

- Every device of the platform, platform and org devices of every org, newest enrolment first: name (the decrypted
  label where the admin reads the device's org, else the runner's hardware name, else "Device without a readable
  name" with the copy control of its ID), kind, the one state with its reasons (`status`), the free capacity with the
  resource that binds (`load_use`), version, uptime, last seen, CPU as cores used of the CPUs present (with the hub's `free_shares`), memory and
  disk as used of present, network (the hub's rate of the newest sample, else totals), the owning org of an org device
  or the orgs a platform device serves.
  A device whose name is missing, or whose name more than one listed device shows without regard to case, carries its number among the listed devices of that name in the order of their enrolment, the oldest first: "Mac mini M4 · no. 2" (never a part of its ID, C9).
  A device enrolled later takes the next number, so the numbers of the others stay; only a device that leaves the list moves the numbers of the devices of its name enrolled after it.
  The hub's `summary`: devices, the devices per state (`states`), the usable devices (`usable`), VMs of the whole platform, counted
  before any cap; its figures stand at the top of `/platform/fleet`.
  The series of the platform and of each device (`GET /v1/platform/fleet/series`, `GET /v1/platform/fleet/{device}/series`) are the hub's per step; the page computes no step and no figure of its own.
  The summary also counts the paused devices and the active VMs and sessions, and each device carries its active work (`active`) and its `pause`; an older hub without them shows a dash, never a zero.
- Per device its VMs in the groups the hub gives them (`group`, with the hub's `group_counts`): agent VMs, reserve /
  pool, work VMs, CI VMs (empty until a runner reports them), stopped, set aside (`runner.vm_broken`).
  Each group is a
  disclosure on the device page, closed unless it needs attention (above).
  Per VM: its kind in words with the copy
  control of its ID, state, size (vCPU / memory / disk), actual CPU and memory (the host footprint against the
  configured memory), uptime, org, workgroup, occupying sessions or, for a work VM, "one session" with the copy control
  of its session ID.
- Memory inside each workgroup VM and work VM (`08-monitoring.md` §1.1): the light "Enough reserve" / "Memory tight" /
  "Memory at the limit" with its reasons, MemAvailable as number and share of the RAM the VM's kernel sees (`MemTotal`, a little below the allocated RAM),
  the reserve, the memory
  pressure (PSI `some` / `full` over 60 s), the processes ended for lack of memory and whether swap is set up; the host
  footprint only as an extra, labelled "Host (VM process)".
  A VM without these values says "Memory in the VM not
  measured".
  These values and the light stand only in the VM lines of the page of one device.
  The hub's count of the VMs whose sample is not stale and has an alarm (below the reserve, memory pressure, a process ended; `summary.memory_alarms`) is served for VM monitoring and is shown on neither the landing page nor the full list.
  The host values of a device never judge the memory inside its VMs, nor the reverse (`08-monitoring.md` §1.2).
- Every share is the hub's (`cpu_share`, a VM's `memory_share`, a sample's `mem_share`/`disk_share`/
  `guest_mem_available_share`), given only between values that fit together (`08-monitoring.md` §1): a VM's footprint
  a little above its RAM shows both values without a percentage.
  The client computes none of them.
- Names are end-to-end encrypted and the hub sends none.
  The client shows a name only where the admin decrypts it
  itself: for every org of the admin (`GET /v1/me`) it verifies the log and pulls the org scope's `org.profile`,
  `wg.profile`, `member.profile`, `member.name` and `device.profile` events once.
  An org the admin is not a member of
  reads "a private organization of another person" or "an organization without a readable name", with the copy
  control of its ID (no ID as visible text, ADR-796 C9); the private org of a member the admin knows from a shared org
  reads "Private – <name>" (the hub names the founder of a private org).
  No task, no title and no text of another org
  is read.
- Every cut of the hub (ADR-086 §2) is said: a note for `devices_truncated`, `vms_truncated` and `orgs_truncated` (an
  org the hub did not describe reads "an organization without a readable name", with the copy control of its ID), and
  "… and more" under a device's orgs for `org_ids_truncated`.
  The three notes stand above the devices of the landing
  page and of the full list; the page of one device, the only place that lists the VMs and the organizations, shows
  the notes for `vms_truncated` and `orgs_truncated` above the device's values (not the one about the device list).
- Live like the monitoring: the overview is read again every 15 s while the page is visible (and when it becomes
  visible); a value is greyed once the client clock is past the hub's `stale_at` of its sample (60 s after it), with its
  age counted every second in its own cell.

### 7.6a Alert rules of the platform (`/platform/alerts`, `platform:admin`)

[ADR-4754](../adr/4754-the-hub-evaluates-and-shows-the-alert-rules.md): one list page (`FullListPage`, list `platform.alerts`) with every alert rule of the platform as the hub evaluated it last (`GET /v1/platform/alerts`, `08-monitoring.md` §6.5).
The hub sends no alert, and the page says so behind its "(i)".

- A row is a rule, or one thing of it that is not in order: its name, what it is about (the device by its name; the ID of a VM only behind its copy control), its state in words with the ring of its tone, how long ago that state began (the exact time on demand), and for "No data" the reason in words.
- The order is the hub's: firing critical, firing warning, pending, no data, in order; the reader can also order by the newest change or by name, search, and filter by state (`?state=`).
- The tones: firing critical is bad, firing warning and pending are a warning, "In order" is good, "No data" is neutral.
- The time of the evaluation stands once above the list: that of the oldest row, because one pass evaluates all rules and the rule about the connections is also judged between two of them.
- From the `stale_at` of its row on a state is shown as not known, in the neutral tone, with the last one it had; the page needs no answer of the hub for that.
  The evaluation as a whole counts as out of date with the oldest row, so the fresh state of a device stays readable beside rules that were not evaluated yet.
- The frame `platform_alerts` reports every evaluation of all rules, and one of the rule about the connections alone when it changed the list or renewed a row that had ended; one that did neither stores nothing, so the page shows each state as long as the hub does.
  The page reads the list again when the frame names a change, and otherwise only moves the time of the evaluation.
  It asks for nothing by an interval ([E-105](../KONZEPT.md#e-105)).
- When the list cannot be read, the page shows no row and says why.
- Without the right the page is the neutral "not available" page, asks for nothing and has no entry in the navigation.

### 7.7 Operations sources (`/platform/operations/sources`, `platform:admin`, ADR-4755)

Shown to platform admins as §7.6; anyone else gets the neutral "not available" page, and no read is made for them.
The page lists every result of every registered source in one list: the source, what was measured, its state as a colour with a word, the measured values and when it was measured.
It reads `GET /v1/platform/ops-sources` when it opens, on each frame `platform_ops_sources`, after a reconnect of the live channel and when it is shown again; a hidden page reads nothing, and no timer reads.
The hub sends that frame for every result it stores, also an unchanged one, so the new `measured_at` and `stale_at` arrive by the event.
From the moment `stale_at` passes a result is grey and "Out of date", whatever colour the hub stored; a timer in the browser redraws it then and makes no request.
That moment is counted by the hub's clock (`as_of`) from when the answer was asked for, so a wrong clock of the browser keeps no result in its colour, also while every further read fails.
A failed read says so above the rows it keeps; a `401` or `403` takes the rows away, since the reader may no longer see them.
The value of a backup is the age of the last good one, with the exact time on demand (§12.3c C7), counted in the browser from the stored time.
The single tests a run of the live tests named are rows of the same list, directly below their result: the failed ones always, the passed ones once the button of the result asks for them.
Such a row has the group and the name of the test, its state and how long it took; once the result is out of date the row is grey like it.
An environment without a log store has no row for the log access.
A retired source is not on the page; `agent-platform platform source list` names it.
Without a source the page says so.
It has no form: a visible sentence says that sources are registered and retired with a command of the agent tool and links the guide (§12.3c C11, [hub-operation.md](../runbooks/hub-operation.md#27-the-operations-sources-adr-4755) section 2.7).

### 7.8 Operations page (`/platform/operations`, `platform:admin`)

The page shows at a glance what works and what does not: one row per item the hub stored (`GET /v1/platform/operations`, `08-monitoring.md` §8, ADR-4753).

- **Figures**: how many items are red, yellow, green and grey, as the hub counted them (`summary`).
  They show a dash while the hub holds no current count, and the page never counts itself.
- **The ten worst items** follow, red first, and "Show all {n}" leads to the full list `/platform/operations/all` (`FullListPage`, list `platform-operations`).
  The full list stands by kind, or with the worst first (`?sort=`); both orders are the hub's.
  It has a search, which the hub makes among all its items (`POST /v1/platform/operations/search`): by name, by the number the page shows beside equal names, and by the kinds, states and alert rules whose words on the page hold the text.
  An older hub does not know it; the page then shows the whole list and offers no search.
  The hub answers at most 500 items; beyond them the page says that it shows the first 500 of all items, with the hub's number of them while that is current.
- **A row** names the item, its kind, its state in words, its colour as a badge with a word, and the age of the value.
  A colour never stands alone.
  A kind or a state the client does not know gets a neutral word, never the raw code.
  Every age on the page is counted on the hub's clock (`as_of`), so a wrong clock in the browser changes none; the exact time on demand is the one the hub stored.
- **Old or missing data is grey, never green.**
  A shown row turns grey at its `stale_at` on the hub's clock and then says "No current data" with the last known state; a source whose result has ended says "Out of date".
- **Live without polling**: the page reads when it opens, on the frame `platform_operations` and after a reconnect.
  The hub sends the frame for a change and for a renewed measurement (`08-monitoring.md` §8.4), so no timer of the page sends a request.
  Its one timer turns a row grey at its `stale_at`.
- **One place** (E-61): a device's name leads to its own page `/platform/fleet/:device`, where its values and the reasons of its state stand.
  A registered operations source has one line with its worst state, the result that decided it in words and the age of the value; its name leads to `/platform/operations/sources` (§7.7), where every result stands.
  A firing alert has one line with the name of its rule, what it is about in the words of the page of the rules, since when it fires and the age of the evaluation; where more of its rule fire than the hub lists, the line says so.
  While none fires, the line "Alert rules" says that, and that nothing is known once the hub stopped evaluating.
  In the state `not_judged` it is grey and says how many of the rules the hub measures have no data, so it gives no all-clear (`08-monitoring.md` §8.2).
  In every state it carries a note with the number of further rules the hub does not measure itself, also when it is green; the note is no state and changes no colour.
  Each of these lines leads to `/platform/alerts` (§7.6a), where every rule stands.
  That these states stand here as well is the exception recorded at [E-61](../KONZEPT.md#e-61).
- **Empty and refused**: without a row the page says that there is no item yet.
  Anyone but a platform admin gets the neutral "not available" page (§12.6) and the client asks for nothing; a refusal of the hub drops what the page read before.

## 8. Integrations and settings

### 8.0 Rights profiles and merge rules (KOR-51, ADR-094)

- The workgroup settings list the rights profiles usable in the workgroup (built-in roles, the organization's and
  the workgroup's own, each with its types and read reach); writers add or delete a workgroup profile, admins an
  organization profile (`GET/PUT/DELETE …/agent-profiles`, 03-api.md §4.13).
  The section shows the first ten by name and "Show all {n}" with the hub's total to `/o/:org/w/:wg/settings/profiles`, where they are searched, filtered by where they are defined, and deleted.
- The settings form has the optional merge rules (passed verdicts of review sessions and their profile, approving
  GitHub reviews, green checks) and "separate duties"; all off by default, saved in `settings.workgroup`.
- The task page shows the task's rights profile ("Every right (no profile)" without one); writers change or clear it
  (`PUT /v1/tasks/{task}/agent-profile`; `409 peer_outdated` names the devices to update first).
  The choices leave out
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
  the GitHub login, or the error.
  Hint to allow the organisations or repositories the agents need.
  "Connect GitHub"
  is offered only while an eligible device can run a sign-in (`can` of `GET /v1/me/devices`, which the hub computes:
  `github.device_flow` or `github.operator`, or no GitHub ways at all from an older runner; KOR-65), and the flow lists
  only such devices; otherwise the section says the sign-in is not set up and offers the token alone.
- **Release (ADR-636, KONZEPT E-72 point 1B):** a connected account shows checkboxes of the workgroups of the user's
  organizations with explicit access (and those it is released to already); "Save the release" opens the primary
  record, replaces its sealed `use {wgs}` and stores it again as the user with `expected_version` (one retry after a
  concurrent write; `core/github/release.ts`).
  The agents of the user's tasks act with the account only in the checked
  workgroups.
  A connect from a task's waiting card sends `release_wg` (the task's workgroup) and the card says so before
  anything is connected, so that connection acts there at once.
- **Store an existing token (KOR-25):** paste field for an existing GitHub token (GitHub CLI login, personal access
  token); it leaves the browser only HPKE-encrypted to the device in the device request `github.connect` `{token}`;
  the device checks and stores it (`05-runner.md` §11.4; target of [ADR-538](../adr/538-a-runner-is-only-hardware.md),
  rule [E-62](../KONZEPT.md#e-62), step P4: the device is the central executor, never a runner device of the
  platform).
  Afterwards "Connected as `<login>`" with the origin (device
  flow / token) and the scopes; fine-grained tokens are recommended, not enforced.
  A link opens GitHub's form for a
  classic token pre-filled with `repo,workflow` (KOR-65).
- **Composer hint:** a prompt with an obvious GitHub reference (`owner/name`, a GitHub URL, "issue", "pull request")
  while GitHub is not connected offers Connect next to the composer; the task is sent anyway.
- **Disconnect:** `DELETE /v1/me/credentials/github` + link to the GitHub settings page to revoke the app
  authorization.
- Workgroup settings (`/o/:org/w/:wg/settings`, `wg:write`): optional repository allow-list (`owner/name`, validated
  with the regex of `03-api.md` §9; empty = every repository of the GitHub connection, ADR-054), protected branch patterns (defaults prefilled), PR draft default; saved as
  `settings.workgroup` event (latest wins; concurrent edit warning when a newer event arrived meanwhile).
- While the hub has `merge_requests` on, the card "Merge grants" of the same page shows the newest ten open grants of the workgroup and the newest ten merge managers of the organization, each with the hub's total.
  "Show all {n}" leads to the list page of the open or present ones, a second link to the revoked grants or the former managers (`/o/:org/w/:wg/settings/merge-grants`, `/o/:org/w/:wg/settings/merge-managers`; lists `merge.grants` and `merge.managers`, filter `?state=`).
  The hub counts each of these lists up to 10,000; above that the link says "Show all, more than 10,000".
  A revoked grant and an ended right leave the card; on the list page the row says so in its place.
- The card of the deploy targets beside it shows the first ten with the hub's total (`?total=true`) and leads to their list page `/o/:org/w/:wg/settings/deploy-targets` (list `deploy.targets`).
  The hub counts the targets up to 200; above that the link says "Show all, more than 200".
  A target whose sealed record does not open is named in words, with its ID on demand (C9).
  A target names the first ten people a session may ask; the link with their number leads to `/o/:org/w/:wg/settings/deploy-targets/:target/people` (list `deploy.people`).

**Several accounts, company accounts, defaults (KOR-47, ADR-078).**
Below the primary connection the section lists the
user's further GitHub accounts (`GET /v1/me/github-identities`, every own record opened and checked like the primary
one; login, source, scopes, signing key yes/no – never the token): "make primary", "reconnect" (`github.connect` with
`identity_id`), "disconnect", "add another account" (device flow or existing token) and the option "also create a
signing key" (`signing_key:true`, outcome shown).
It asks the hub for the first ten of the user's own (`owner` and `limit=10`) and reads no other record; "Show all {n}", with the hub's total, leads to the list page `/settings/connections/github` (list `settings.github`) with a search and an order.
The list page reads page by page.
Workgroups whose release did not follow a change of the primary account are named in a message, the first ten with "Show all {n}" to their list page `/settings/connections/github?list=release-again`; the message stays until the next change of an account or a saved release.
When a later read fails, the accounts read before stay and the failure stands above them with "Try again".
The screen **GitHub** of an organization (`/o/:org/github`) lists
its company accounts by metadata only – no browser opens them (key model KM-35): "Company account of <org> ·
connected <date>" (a GitHub App: below, ADR-681).
A company account is a GitHub App of the organization's GitHub
organization (ADR-681); a person's token is none, and the browser connects or reconnects no company account.
Admins
see instead how to register one – the agent-tool command `agent-platform github connect --org <org> --app-id <app_id>
--private-key <file>` and a link to the setup guide (`docs/github-app-company-identity.md` on GitHub) – remove an
account and set or clear the organization's default.
The screen asks the hub for the first ten of the organization's (`owner` and `limit=10`); "Show all {n}", with the hub's total, leads to the list page `/o/:org/github/all` (list `github.company`) with a search, an order and the same row menu.
The list page reads page by page; the ten are ordered by a column only where they are all.
One whose newest version a revoked agent wrote (its header's
author, ADR-082 §9.14) stays listed and says "not verifiable (author_not_writer)": the devices refuse it, so no task,
workgroup default or organization default offers it (a default it already is can be cleared, and the workgroup
settings and the task's GitHub account say the same), until an admin connects it again with the agent tool (a GitHub
App with its App ID and key, the operator's account as before).
The workgroup settings offer the workgroup's default (company accounts of its organization; admins and writers).
The
composer offers "GitHub account" (Automatic, own accounts, company accounts of the task's organization; `github_identity` of
`POST /v1/tasks`); the card "Agent" of the task page (§5.2b) shows the task's account and lets a writer change or clear it.
The operations tab
shows "as <login>, triggered by <member>" (or "a company account of <org>", "another account").
`409 peer_outdated`
reads "some devices of this organization must be updated first".
A job re-seals own non-primary records under the
newest `CK` after a rotation.

**Which account writes (ADR-113).**
On the screen **GitHub** of an organization each company account shows the
workgroups it is enabled for ("Enabled for", "Every workgroup (set by an older hub)" while the hub sends no enablement);
admins choose them ("Choose workgroups", checkboxes of the organization's active workgroups, `PUT
/v1/github-identities/{id}/workgroups`).
A private organization shows instead that every GitHub action uses the own
account of the task owner (where the owner released it to the workgroup, ADR-636), and offers no company account.
The
workgroup's default and the composer's "GitHub account" offer only company accounts enabled for the workgroup, none in a
private organization, where the (i) beside the composer's choice says that commits, pushes, pull requests and comments always use the task owner's
released own account.
With a company account chosen, the composer says in the open below the choice who is named as co-author: the person who gives the instruction (when that person has an own GitHub account), for text typed into the task's window the task owner.
The card "Agent" of the task page names the account that acts – the chosen one or, for "Automatic", the enabled
workgroup or organization default, else "the task owner's own GitHub account (where released to this workgroup)" – and,
behind the (i) of its title (no sentence below the value, the DFX Work design), for a company account that it commits and opens the pull requests (GitHub signs a GitHub App's commits, ADR-681) and
names the person who gave the instruction as co-author (when that person has an own GitHub account; the task owner for a
typed turn, ADR-636).
Which accounts a workgroup offers and which account "Automatic" names the hub computes per
workgroup (`choices` of `GET /v1/me/github-identities`, rule E-58; a task of another owner takes `usable_others`, which holds no
own account of the viewer, ADR-628); the browser only leaves out an own record it could not verify, a company account a
revoked agent wrote and, while the verified log does not name a team organization, every company account.
Each row of the pull-request list says which GitHub account opened it ("Opened by the GitHub account
<login>", the `author` of the hub's row).
German and English.

**A GitHub App as company account (ADR-681).**
A company account whose metadata names a GitHub App (`app {app_id,
slug}` of `GET /v1/me/github-identities`) is named in one line "GitHub App <slug>[bot] of <org> · connected <date>"
on the screen **GitHub** of the organization, in the workgroup's default and in the composer's "GitHub account" (one
presentation per page, section 12.3b: the kind and the bot are part of that label, not a second rendering).
The task
header, the operations tab and the session views name it by its bot login ("<slug>[bot], a company account of <org>").
The browser cannot connect an App or replace its key: admins see for each App the command of the agent tool that gives
it a new key, `agent-platform github connect --org <org> --app-id <app_id> --private-key <file> --identity <record>`;
enabling it for workgroups, the default and "Remove" stay as for every company account.
German and English.

### 8.2 Model access

The sections of this part are the page "Model access" (`/subscriptions/access`) of the category "AI subscriptions",
the section "Claude and ChatGPT subscriptions" is its page "Manage subscriptions" (`/subscriptions/manage`)
([ADR-642](../adr/642-every-view-in-one-place.md); before, all were sections of `/settings`, whose former anchors lead
there).

**"Manage subscriptions" is a calm page** ([ADR-796](../adr/796-calm-pages.md), §12.3c).
The landing page
`/subscriptions/manage` opens with "Add a subscription" and "Add several subscriptions", then two figures of the hub: the subscriptions of the list and how many wait for a login (`total` and `waiting_total`).
Below them stand at most ten subscriptions (seven beside the section of an organization, below), and the page reads no more than these ten (`GET /v1/me/subscriptions?list=one&part=subscriptions&sort=attention&limit=10`).
They stand in the hub's order `attention`: what waits for a person first, then what the platform settles by itself, then the rest, each the newest change first.
The hub cannot tell a subscription that was never logged in or does not verify, since only the opened record says it; a line below the ten says "The full list is ordered by status." / "Die ganze Liste ist nach Status geordnet."
"Show all {n}" leads to the full list `/subscriptions/manage/all` (`FullListPage`, list `subscriptions.manage`), which alone reads every record.
It has a search (name, address, note, mailbox), the orders "needs attention first" (a login the provider asks for, one never logged in, then the ones not verifiable or not checked yet, then the logged-in ones with the most room first), name and "most room", and the filters provider, use and state.
From a hub that has no pages of the one list the page takes the first ten of the whole list, and the number of the waiting ones reads "–".
The list and every count cover the own subscriptions of both providers (owner order of 2026-12-27): one list of the hub (`GET /v1/me/subscriptions?list=one`), which holds the ChatGPT login of the person while the hub has `multi_agent` on (`core/subscriptions/ownmanage.ts`).
Whether a login has to be renewed is the hub's answer (`need` of the row in that list), and a login has a row once its first measurement has an outcome (ADR-1892 section 6d).
Until then the page says that the platform reads it now; the note ends once the hub lists the login, also when it is not among the rows shown (`unlisted` of the page's answer).
The check of the record comes before that need, for either provider: one that does not verify is "Not verifiable" and is not named by what it claims.
The records are read side by side and each row appears as soon as it is read, so none waits for another; a record that cannot be read is a row "Not checked yet", never "Logged in", beside the others, with "Try again" above the list as soon as that failure is known, also while another read still runs.
When the list itself cannot be read again, the rows shown before stay below "Not all subscriptions could be loaded" with "Try again".
Until every row that the page asked for is read, and after such a failure, the figures read "–" and the full list states no number.
The same holds while the list is read again after a change: its rows stay, and the numbers come back when every row is read again.
All of this holds for the list of an organization as well: its rows stay while it is read again and beside a failure, and no number of it is stated until it is read.
A subscription is one line: its name and address, its provider, its state in one word
with a tone (the long explanation, the code of a record that does not verify, the note and the own mailbox are a
detail that opens below the line on request) and its use in one word (own sessions, own sessions and shared, shared with sessions, only
measured).
Its actions are one group: one primary button "Log in now" where a login is needed; "Log in again", "Name
and note", "Use" and "Mailbox" in a quiet menu ("Actions for <name>"); "Log out" and "Remove" as the menu's last
group, below a divider and in red.
The line of the subscription of the person's own sessions, of either provider, has the link "Model access" to the page where it is logged in.
It has the actions of every other subscription on its line as well (ADR-1882 as amended on 2026-12-29).
"Remove" asks for confirmation as before.
Every form opens below the line and works
as before; while one is open the actions are away.
A subscription with an open form stays among the rows of the landing page until the form is closed, also when others come before it meanwhile; the last row without an open form makes way.
The page remembers the IDs of the open forms alone: one the hub's first ten no longer name is read again by its ID with every read of the list, stands last, and goes away once the hub holds it no more.
That answer names no need, so while more wait for a login than the ten name, its state is "Not checked yet".
In the full list it stays as well when a read changes its name, its state, its use or its place in the order, and when the person searches, filters or scrolls: only such a row is rendered beside the window (`kept`, §12.4), so the rows in the document stay bounded by the window and the open forms.
"Name and note" opens with what the record holds now, or with what was just written until the record is read again.
Saving writes a field that differs from what its form opened with; a field the person did not touch is never written.
A field typed back to what its form opened with is written only when an own save of it, sent in this browser, may have changed it since: one that runs or waits, one that ended since the form opened, or one nobody knew the end of when it opened.
A save that was refused changed nothing and does not count.
In every other case the field is left out, whatever a newer record says, so what somebody else stored meanwhile stays; the lock of "Save" for an empty name follows the same decision.
Name and note are one write: both are stored, or neither is.
A save whose form was closed goes on and changes no form opened after it; the same holds for a mailbox that is stored.
The saves of one subscription's name and note, use and mailbox run one after the other, so an older one never writes over a later one; while its save runs or waits, a form is locked but for its way out, so nothing typed there is lost with it.
That order and what failed belong to the subscription and its owner, not to the row on the screen (`ui/subscriptions/writes.ts`): both hold when a search, a filter or another page took the row away meanwhile, until the browser is locked.
Only that is kept: once no row shows the subscription, none of its saves runs or waits and none has failed, nothing of it is left but, while a list of its owner is shown, what its last write left.
Once the keys change nothing at all is left: the save that runs is aborted and the ones that wait end with it, at once.
An opened subscription is never kept beside the list it stands in.
A save that is not done within 45 s, the time after which the client counts the hub's connection as gone, is aborted and has failed as "unavailable", so it never holds the later ones back; the hub may have stored it all the same, and the next save reads the record anew.
A save that was given up changes nothing any more, however late its answer is checked: no name or note the form opens with, no open form and no message.
A logout and a removal have the same time.
After every write that was done, and after every one that ended without an answer that verifies (given up, or the connection was dropped), the lists that are shown and hold the subscriptions of its owner are read again, also when no row shows the subscription any more; a list that is gone is neither read nor kept.
A record says something about a write only when its read was started after that write had ended (`core/subscriptions/order.ts`): the list read after a write can hang or fail, and the row then still shows the record of before; the refresh of the page every minute is such a later read as well.
Until such a record is there, the forms start from what the last write left and the message of a write that failed stays, also when no row showed the subscription as it failed.
A write that got no answer but whose name, note or logout such a record holds is no failure: nothing says that it failed, and after a logout the row says where to revoke the token; the name and the note are judged each by itself, and only the one that is not stored is named.
A name or note whose save got no answer is written again when it is typed back in the same form, or in one opened before a record says what the hub holds.
What a save has to write is decided once, when it is sent, from what its form opened with and the own saves since.
At its turn it leaves nothing out and reads no row, because the row it was sent from may be gone or show an older record than another one.
An organization's primary subscription of the second provider logs in without its ID only when it surely has no name, no note and no mailbox: while a save of one of them runs, waits or got no answer, it logs in by its ID.
Without the ID a device keeps the name, the note and the mailbox of the stored record when it can open it, and none of them when the record does not open; an older device, which keeps none of them, gets no login of a stored record.
A save with nothing to write closes its form, sends nothing and leaves the messages of what failed before.
A choice of the form "Use" that an own save may have changed after what the form shows was read is in doubt, until the list the form stands in is read again; a read of another list of the same subscription ends no doubt here.
In an open form a choice is in doubt as well while another save of it runs or waits, and once that save was stored or got no answer; when that save ends with nothing sent, the form names it no longer.
The form follows this while it is open and keeps every choice as it is shown and what the person toggled.
The form names it, with its check box also when the person is no member of the organization or no operator any more, as long as the person did not toggle it there.
An access is given or withdrawn only by a choice the person toggled in the open form, or by "Only measure" when that is the choice saved.
A choice the person toggled, also there and back, is always written as the form shows it, whatever the hub holds by then and whether or not the form names it in doubt: a release the form did not know of is withdrawn when the person toggled it on and off again.
The doubt decides only what the form names, never what of these choices is written, because no browser knows every save.
"Only measure" withdraws every one the form shows or names in doubt; when its save got no answer and the person goes back to "For sessions of…", every choice they did not toggle is in doubt again.
One the person left alone stays as the hub's record holds it: a release that was withdrawn is not given again, and one that was given is not withdrawn.
When several saves of the use got no answer, this holds for the choices of all of them, also of the ones another form of the subscription sent since this one opened; a save that failed before anything was sent leaves none in doubt.
A save that still waits when the browser is locked or unlocked with other keys is not sent.
After a save that failed, the focus is where it was when the save was sent.
A failure names what was not done, of a save the name and the note that are not stored, because it can appear below a form opened after it.
A mailbox that could not be stored or removed is said in its form, and on the row when that form was closed before, each failed write in a line of its own.
The form "Use" stays open with what the person chose there when the record cannot be read again; the row says "Not checked yet" until it is read.
Every own subscription has it, the one of the own sessions too, of either provider (ADR-1882 as amended on 2026-12-28): there the form opens with the place "Your own sessions" chosen and saves nothing before another place or "Only measure" is chosen.
It says that the own sessions use the subscription now only while the record on the screen does and no other save of the use may have changed it since; why it cannot be saved stays visible all the same.
A place that is added there leaves the own sessions as they are, and after that save it is a subscription like any other; its form stays open too when the record cannot be read or opened again.
"Your own sessions" is a place of every own subscription, beside the pool and the organizations, and any number of them can have it (ADR-1882, "Built: the own sessions as a use"); the form never shows the person as an organization, and only the person's own choice there ends it.
The card and the lists name such a use "own sessions", and with other places "own sessions and shared".
Saving it writes only what the person toggled there onto the use the record holds then: a release another device withdrew meanwhile is not given again, and one it added stays, unless the person toggled that choice; the form then shows the result.
"Only measure" is refused with its reason when another device released the subscription further meanwhile; nothing is written, and the form shows the current use.
A save that would release it to more than 50 organizations, because another device added one meanwhile, is refused with that reason; nothing is written, the choices stay, and the form opens with the current use the next time.
A use that could not be saved is said in its form, and on the row when that form was closed before.
German addresses the person as "du" and says "Session".

- Preference (`auto`, `subscription`, `api_key`, `platform`) and model choice (`PUT /v1/me/settings`).
  Allowed model
  IDs per access kind come only from `GET /v1/config` (`models`); there is no build-time list.
  `platform` explains it is available only on DFX devices.
  This model is the person's default: a task that chooses a model of its own (§4.1 and §5.2b, ADR-641) runs on that
  one instead; "Default (settings)" there means this setting.
  While `task_handling` is on, a new task without a model
  takes the model of its workgroup's default agent or the organization's role model first (§4.1, ADR-1012 §7), and
  this setting only when neither applies.
- **Main agent and subagents** ([ADR-1032](../adr/1032-a-personal-model-for-subagents.md)): the model stands in one
  group "Model" with two rows, "Main agent" - the model above, unchanged - and directly under it "Subagents"
  (`settings.subagent_model_id`): the model of the child sessions a main agent starts without naming one.
  Its first
  option is "Like the main agent", selected by default; the others are exactly the choices of the main agent's model
  for the chosen preference, and a model the new preference does not allow falls back to "Like the main agent" as
  the main agent's falls back to the default.
  A stored model that is not in that list (set with the agent tool, or
  kept by the hub after a change of the preference) is shown as it is, as one more option, because the hub holds and
  runs it; choosing "Like the main agent" clears it.
  Behind the (i) of its label: "Applies to every subagent for which the
  main agent names no model of its own at the start."
  (The hub does not use it on a task handled by an orchestrator session, ADR-1032 §2; the text does not say so while
  that owner decision is open.)
  Saved with the same button and the same message; the request
  names `subagent_model_id` only when the person changed it (`null` for "Like the main agent"), so a hub of an older
  release keeps taking every other save.
  No page and no section of its own.
- **Fallback** (KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §1), saved with the same button: "Use DFX access when my own subscription is used
  up" (`fallback.own_to_dfx`, default off; charged) and "Use DFX access over OpenRouter when the organization's
  subscriptions are used up" (`fallback.operator_to_platform`, default on).
  Not shown for a hub whose settings carry
  no `fallback` (an older release).
- **Model access of the organization** (section `model-quotas`, ADR-081 §6; titled "Model access and quotas" before
  KOR-68): `GET /v1/orgs/{org}/quotas` of the
  active organization, named and chosen in place (below) – first the link "Go to your AI subscriptions" to the list
  `/subscriptions/all`, the one place of the single subscriptions with what is left, the own one included (ADR-642: the card
  and the own subscription's windows that stood here are gone; the answer has no count of its own), then for each
  provider of `own.providers` "Your Claude subscription" or "Your ChatGPT subscription" with the last observed limit of
  the own subscription there when there is one (shown here only; its windows are
  on that list; a hub of an older release sends no `providers`: one part "Your subscription" with `own.limited`), then "The operator's pool": whether the organization may use the operator's pool (`operator.granted`, the permission alone, which says nothing of a released subscription); the list shows which are released, this section none –
  and whether DFX access over OpenRouter is available.
  The section reads again while it is open.
- **Anthropic API key:** paste field (password type), stored as `anthropic_api_key` credential (encrypt with `CK`,
  `PUT /v1/me/credentials/anthropic_api_key`); optional "Check key" device request `credential.check`.
- Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), step P2): the
  device requests `claude.login`, `credential.check` and `mailbox.check` below go to the central executor, never to
  a runner device of the platform.
- **Claude subscription (setup-token relay):** the account's e-mail address (required: this login names no account, and no subscription is stored without its address, ADR-1892 §6e; the start stays off until it is valid) → device request `claude.login` → response shows the authorize link →
  user authorizes in a new tab and pastes the displayed code into the field → follow-up device request message with
  the code → success shows the subscription e-mail; the token never appears in the UI.
  The login names no record, so the device choice offers only devices that run the login and keep the name, note, use and mailbox of the record it replaces, by one rule for both subscriptions, which is the one of the agent tool's login (`primaryLoginDevices`; ADR-1882 as amended on 2026-12-29).
  For Claude that is `GET /v1/me/devices?purpose=subscription_parallel` and a device that announced `subscriptions.own_words`; the purpose alone does not leave out an older runner, which would store the login without them.
  The rule holds while no login is stored as well, because the record may get a name or a mailbox while the login runs.
  When the hub's preferred device lacks the feature, the first online one in the hub's order is preselected; the start asks once more and sends nothing to a device that lacks it (`no_device_available`).
  A device whose login program is missing is never offered (it announced `login.cli_missing`, 05-runner.md §11.2; 2026-12-07); when none can run the login, the section says so and names that cause when a device of the user announced it, else that a newer release is needed.
  A login keeps the record's use.
  When that use does not name the person, or the first provider's record has a name or a note and no use, the section says after the login, and as long as it is so, that the own sessions do not run on it and that the person chooses its use again on "My subscriptions" (`credentials.login.choose-use`), for either provider.
  Alternatively its long-lived token (`claude setup-token`) is pasted (password type) with the address of its account, a required field, because this token does not name it; the (i) of that field says so.
  The browser stores it as `setup_token`, without an expiry, in the same form as the token of a ChatGPT login (`ProgramSubscription.tsx`).
- **Mailbox automation:** form for IMAP host/port/user/password/e-mail stored as `mailbox` credential, or the own
  mailbox of the subscription's record, for either provider; then
  `claude.login` with "automatic" mode (a check for humans waits for the person, `extended`); progress responses are displayed; fallback to the manual relay on
  `login_automation_failed`.
- **ChatGPT subscription** (only while the hub has `multi_agent` on; the owner decision of
  2026-12-14): "Connect subscription" ("Connect again" once connected) offers only devices by the same rule (`primaryLoginDevices`:
  `GET /v1/me/devices?purpose=program_parallel`, a device that announced `login.program`, `login.program_options` and
  `subscriptions.addresses`; when the user's devices can't,
  the section names the cause as for the Claude login) and sends the device request
  `program.login {kind: "openai_subscription"}`; the response `authorize` shows the address (opened in a new tab) and,
  where the program shows one, the code to confirm there; the device stores the `openai_subscription` record under
  `CK` itself and answers `done`, and the credentials list reads it again - the token never appears in the UI.
  It is the dialog of the Claude login (`LoginFlow`): on a device that announced `login.program_options` (`purpose=program_parallel`) it offers the automatic login with its progress, its check for humans in the picture and its fallback, too.
  Both logins use the same words, and the (i) beside the link to the login page says that the device stores the login encrypted and that it never reaches the page.
  Only the code differs, as the providers do it: the one of Claude is pasted here, the one of ChatGPT is shown here and entered there.
  A finished login of either closes the dialog, and the section names the connected address: the one the device answered, else the one of the record it stored, once the list is read again.
  That address comes from the first successful read begun after the end of that login: after a failed read a retry or the next background read names it, and a read begun before that end never does.
  Of reads that overlap, the one begun last that succeeds decides what the section shows of every credential, whichever ends last: an overtaken read changes nothing (`setCredentials`).
  Its late failure changes nothing either: the credentials stay shown, with an open login and a key typed so far.
  The next login ends that message.
  A device that announced `login.cli_missing` runs neither login, so the section names the missing login program for both; one that announced `login.program_options` without `login.program` lacks the login program of ChatGPT, and the section names it there; a device that announced nothing of it needs a newer release.
  Alternatively a login's token is pasted (password type, optional expiry) and stored by the browser with the address the token names.
  A token that names none is not stored: the field says so and points to the login on a device.
  Both keep the name, the note and the use of the record they replace (PR-3381), and so does a pasted Claude token; the address of a pasted token replaces the stored one.
  When a pasted token of either provider replaced a login that renewed itself, the section says so after the save and names the login on a device as the way back (`credentials.program-subscription.replaced`), by the body the save opened to replace it (ADR-1882).
- **Active organization of the settings** (KOR-68): a page outside `/o/:org` opened directly (no active org yet) makes
  the landing org active – the last one used on this browser, else the first that is not private, else the first
  (`AppSession.landingOrg`; also the target of `/app`).
  The sections of the active org ("Model access of the
  organization", "Credit and usage") name it and let the user choose another in place (it becomes the active and the
  last used one; on the page `/o/:org/billing` the address follows the choice); without any org they say so instead of
  loading.
  No section waits for an org that never comes.
- The section "My own subscription" (`quotas`, `GET /v1/me/quotas`) is gone (ADR-642): the own subscription is a row
  of the page "My subscriptions" with its windows on the third level; `/settings#quotas` leads there.
  OpenRouter/API-key
  spend is in monitoring (§9).
- Credentials list with version, the time of the last change and "Delete".
  Every row says "Version {version}, changed {time}" with the kit's time label (`TimeSentence`, ADR-796 C7: a relative time, the exact local time on demand).
  A record of either provider (`claude_subscription`, `openai_subscription`) shows its origin ("Long-lived token" for `setup_token`, "From the Claude Code login" for `login_token`, ADR-056; "Login on an execution device" for `oauth_login`; "Stored login token" for a token whose record names no origin) and, where the record states one, its expiry (an expired one highlighted).
  A logged-out login whose record keeps no origin shows none.
  Either also shows its account's address: the one its body names by the rule of its provider (`bodyEmail`: the stored address of a Claude login, the address in the token of a ChatGPT login before the stored one), else the one the hub holds sealed for its owner.
  A record without any address is not listed (ADR-1892 section 6e); while the hub's address cannot be read, nothing stands in its place.
  A login of either provider that has ended also says why: the reason its record names (the provider refused the renewal, or it was logged out), else what its origin says of a renewal; for a login on an execution device that the platform renews it by itself when it can be renewed, since a record without a refresh token cannot be.
  The one control of each subscription login is named alike for both providers (`loginLabel`): "Connect subscription", "Connect again" once one is stored, "Log in again" once the stored one has expired.
  A link with `?renew=1` (the action of "My subscriptions" for the own subscription and the notification `subscription.attention` of it) opens that login at once; the mark is taken once and the section's anchor stays.
  `?renew=openai` does the same for the own ChatGPT subscription; a login of it that is already running stays.
  A `telegram_bot` record is named only, with a link to the section "Telegram" (§8.4)
  instead of "Delete".
  The link names the section's anchor (`/settings/connections#settings-telegram`, the ID of its
  heading); a settings page opened with the anchor of a section scrolls that section into view once it is on the page,
  and again while the page's lazy sections render, until the user scrolls, touches, clicks or types
  (`settings/useHashScroll.ts`).
- A user's own `kas` record from before ([ADR-418](../adr/418-subscription-mailboxes-from-kas.md) as amended on 2026-12-23), while the hub has the organization's KAS login on: its row says "Login {login}" and that it must move (`KasMove` of `OrgKas.tsx`).
  - The organization's KAS login is on exactly while both `org_kas` and `org_subscriptions` are on (`orgKasOn`, the one rule of hub, agent tool and web); with either off the row is the one of before, without a notice or a move.
  - The notice (catalog `credentials.list.kas.*`): `move-needed` while the user is an active admin of an organization ("This KAS login belongs to the organization now: move it there.", and that until then only the user reads and deletes it).
  - `no-admin` without such an organization: only an admin of the organization moves it, after storing it for the organization; the user then deletes the own one.
  - A record that does not open here cannot be moved from here, because the move opens it with the user's key; deleting it is never the only step named.
    `resign-first` for `author_not_writer` (the code of the row goes into `KasMove`): an earlier, replaced agent of the user may have written it, so `agent-platform credentials rotate --force` signs it again first and the move follows here.
    That is the error catalog's repair beside it and the tool's `kas_resign_first`; only when no agent of the user wrote it is it deleted and an admin stores the organization's KAS login.
    `unopened` for any other code: it moves with `agent-platform credentials move-kas` on a computer of the user where it opens; only otherwise is it deleted and an admin stores the organization's KAS login.
    Both only while the user is an active admin of an organization (a move target); without one the user moves nothing, here or with the agent tool.
    Then `resign-first-no-admin` for `author_not_writer` (the repair first, then the path of `no-admin`) and `no-admin` for any other code.
  - "Move to the organization" moves it without the password being typed again (`moveKasToOrg`).
    The browser opens it with the user's `CK` and seals the same body again under the organization's newest key epoch, with the same record ID and the version + 1 (`POST /v1/orgs/{org}/kas/move`).
  - The targets are the organizations the user is an active admin of (`kasMoveTargets`).
    Only a team organization the user joined by its own act is preselected (not by `admit`, ADR-060, and not waiting for the person's confirmation, ADR-082 section 9.1; the agent tool's rule).
    None is preselected while the log of any organization of the user, a private one too, is missing or blocked: that log may hold the revocation of the agent that joined the target.
    When it is the only target no choice is shown.
    Any other organization stays an explicit choice.
    Among several team organizations the user joined itself the choice "Organization" - one radio per organization in the shared searchable `Picker` (`ui/lists/Picker.tsx`, at most `PICKER_LIMIT` rows, a search field beyond that, "Search organizations") - starts with none chosen, and "Move to the organization" waits for the choice.
    The names of every target are read (the profiles of all of them, as the task dashboard names all organizations, `useDirectories`), not only of the rows shown, so the search reaches each target.
    A private organization is listed, marked as the user's private one, only as an explicit choice and never preselected.
    A chosen organization that stops being a target before "Move to the organization" (a refreshed membership) is no fallback to the preselected one: the choice is shown again with none chosen, and the move waits for a new choice.
    The target is named beside "Move to the organization" at all times (`credentials.list.kas.move.target`, "Moves to: {org}", a private organization marked), also while a search of the choice hides its radio or no row matches, so the move never goes to an organization the page does not show.
    A preselected organization that was shown and then changes or disappears with a refreshed membership is never replaced silently: the choice is shown with none chosen, `credentials.list.kas.move.changed` says that the organization changed, and the move waits for an explicit choice.
  - A refusal: `move-exists` for `409 conflict` `exists` ("This organization held a KAS login of its own when you moved yours, so nothing was moved.", in the past tense, so it stays true once that login is deleted; the user's own record stays), `move-conflict` for `version_conflict` (nothing was moved; reload and try again), else "Moving failed: {reason}".
    A refusal belongs to the organization the move was tried for: it and its rotation command (below) show only while that organization is the target.
    Another choice, or another organization preselected by a refreshed membership, ends both, choosing it again does not bring them back, and an answer that arrives after another organization became the target shows nothing; without any target left (the user lost the role it was tried with) the words stay and the command does not.
    After a move the list and the organization's cards are read again.

**The organization's KAS login ([ADR-418](../adr/418-subscription-mailboxes-from-kas.md) and [ADR-1892](../adr/1892-subscriptions-owned-by-an-organization.md) as amended on 2026-12-23).**
Below the credentials list, "KAS login of your organizations" lists the organizations the user is an active admin of (`OrgKas.tsx`, core `core/credentials/orgkas.ts`).
It is the shared overview of a calm landing page (`Overview` with `OverviewList`, calm rules C2 to C4): a compact row per organization for the first `OVERVIEW_LIMIT` (ten), each with its name and "Open" ("Close" while open).
"Open" shows its card "KAS login of the organization – {organization}" below the row; a card reads its record only while it is open, and a user's only organization is its card alone, shown directly without "Open" or "Close" (a control that could not close the only card would do nothing).
With more organizations "Show all {n}" leads to the full list `/subscriptions/access/kas` (`OrgKasAllPage`, the shared `FullListPage` with the windowed list `settings.kas`, the way back "Model access").
It has the same rows in a window of 50 that shows the further ones while scrolling, and "Search organizations" over the names: every organization is reachable in the window and by its name, since the names of every organization are read, not only of the rows shown.
It shows only while the hub has `org_kas` and `org_subscriptions` on (`kasAdminOrgs`); nobody else sees anything of it.
The full list is a route only then: `/subscriptions/access/kas` is a route of `org_subscriptions` whose one page names `org_kas` (`ORG_SUBSCRIPTIONS_ROUTE`, `ORG_KAS_ROUTE` of `core/work/features.ts`), and the router leaves out a route without an element of its own whose children were all left out (`servedRoutes`),
so with either switch off its address is the not-found page and its chunk is never loaded.
The open cards join the section's refresh (`useFreshReload`: the interval of the subscription list, the return to the page and every reconnect of the live channel) and read their record again; the full list refreshes its open cards alike.
The organization is named from its verified log, a private organization marked as the user's private one.
The card says that every active admin can store, show and delete the login; its explanation stands behind the (i) beside its heading (ADR-796 C6).
- Status (`GET /v1/orgs/{org}/kas`, opened with the organization's key by `openOrgKas` with the rule of a former author, `orgKasAuthorKey` of `orgkeys.ts`), never the password:
  - "Loading the KAS login…";
  - "No KAS login is stored.";
  - "Login {login}, version {version}, changed {time}" with the kit's time label (ADR-796 C7) and the version in the locale's format (C10: "12,345", German "12.345");
  - a record that does not open: "The stored KAS login cannot be opened here ({reason})." with "Replace or delete it.";
  - a record under an epoch above every one this admin holds (`ORG_KEY_MISSING`): "The KAS login could not be loaded:" with the text `credentials.orgkas.key-missing` (below), not "Replace or delete it.";
  - a failed read: "The KAS login could not be loaded: {reason}" with "Reload", which reads the card again; a failed request of the hub after the record was read (its key wraps or the log not answered, or a key answer without its list of wraps, `HubError` `unavailable`) is such a failed read, never a record that does not open, and a store or delete after it sends nothing.
    So is a context the opening cannot have (`kasTrust`, `kasLogCurrent` of `orgkeys.ts`): no verified log of the organization, a platform device without a verified platform log, a context that changed during the read.
    And a verified log behind the head of the hub's `GET /v1/me`, read again at every opening since the page's profile can predate a promotion or a rotation: a record of an admin the page's log does not know yet is never deleted or called unreadable.
- Actions (ADR-796 C13, the menu "More actions for the KAS login"): without a login the primary action "Store KAS login"; with one "Show password" (or "Hide password" while it is shown), "Replace KAS login" in the menu and "Delete" apart in red.
- "Store KAS login" and "Replace KAS login" open a form of "Login" and "Password", the password never prefilled.
  A malformed entry is `credentials.orgkas.invalid` (the login's characters and length, the password's length).
  It sends `PUT /v1/orgs/{org}/kas`: sealed under the organization's newest epoch, author the user, the stored record ID kept, one retry after a concurrent write.
  A reservation of a running takeover of the agent tool in the stored record (`takeover`, ADR-418 as amended) is kept while its `until` lies ahead and dropped once it passed; it is never shown.
  A record that does not open here keeps none; a failed request of the hub while the stored record is opened fails the store, which then sends nothing.
  A failure is "Storing failed: {reason}", a success "The KAS login is stored for the organization." only when the card's first read after the store shows the record and version just written, and only while the card shows them (it ends with another one, as the note of a refused delete).
  A first read that finds no login, another record or version, or fails drops the note unshown, and a later read does not bring it back.
- An organization without a credential key yet gets its first key epoch from the admin's store or move (`ensureOrgKey`, as the agent tool's `ensure_key`).
- "Show password": the reveal is bound to the record the card shows (its ID and version): when the stored record is another one or another version it is refused before any report, and the card reads the record again; when a refresh reads another record or version, a password shown or on its way is hidden, so the login, version and password on the card always belong to one record.
  The revealed password carries the ID and version it was asked for, and a password of another record or version is left out of the very render that shows the replacement (and its "Copy password" with it), not only by the effect that ends the reveal afterwards.
  The browser first reports the reveal (`POST /v1/orgs/{org}/kas/reveal` with the ID and version of the record it opened; the hub writes `credential.reveal` without the value).
  Only after that answered does it show the password, on this page alone: "Password (hidden again after {seconds} seconds and when you leave the page):", the password (wrapping, ADR-796 C12, with every space, tab and line break kept: `whitespace-pre-wrap`, as the vault's `VaultReveal`) and "Copy password".
  It is hidden again after 30 s, when the page is hidden, when the user leaves the page, and before "Replace KAS login" or "Delete"; an answer that arrives after that shows nothing.
  A refused or failed reveal says "The password could not be shown: {reason}" and reads the card again.
- "Delete" asks with "Cancel" and "Delete" (`credentials.orgkas.delete.body`: it is deleted for every admin, and the agent tool can no longer take mailboxes over with it), titled "Delete the organization's KAS login?"
  It deletes the record the card showed when the dialog opened, by its ID and version (`DELETE /v1/orgs/{org}/kas?record_id=…&version=…`; also a record that does not open here, by the ID and version its header names).
  Another record or version stored meanwhile is refused before anything is sent (and by the hub): the card reads the record again and the dialog closes.
  When the card's first read after it shows a record (stored, or one that does not open here), the card says `credentials.orgkas.delete.conflict` (another admin changed the login meanwhile, so it was not deleted; the card now shows the stored login, and "Delete" again deletes it).
  A first read that shows none or fails says `credentials.orgkas.delete.conflict-unread` instead, true in every state (it was not deleted; check what the card shows before deleting again).
  A record that holds a live reservation of a takeover of the agent tool is not deleted: the card reads the record again, the dialog closes and the card says `credentials.orgkas.delete.running` with the time of `until` as the kit's time label.
  Its text says that the login was not deleted because the agent tool was taking subscription mailboxes over with it when "Delete" was chosen, that its reservation currently runs until that time and a running takeover extends it (`Reservation.renew`; the renewals and the release write new versions), and to delete the login again once the run has ended, if it is still stored.
  So the dialog never sends a record it was opened for again after such a refusal; "Delete" opened anew names the record the card shows then.
  `404` counts as done; any other failure is "Deleting failed: {reason}" in the open dialog, which deletes the same record on another try, and its note closes with the dialog.
  The card's note of such a refusal shows from the card's first read after it and only while the card shows that read's record, version and state: it ends once a later read shows another one (a replacement, a deletion or a newer version), and with "Delete" or "Replace".
  The takeover's note also ends once the card's clock reaches `until`, as the reservation no longer holds then (a run that ended without its release leaves the version unchanged), and "Delete" deletes that version.
- The failure texts name their cases:
  - `credentials.orgkas.conflict` for a version or epoch written meanwhile (`version_conflict`, and `epoch_stale` when a newer epoch reached the admin meanwhile): "another admin changed the KAS login meanwhile.";
  - `credentials.orgkas.delete.conflict` beside it for a delete refused for that reason (`version_conflict`): "Another admin changed the KAS login meanwhile, so it was not deleted.", with the card's stored login and "Delete" again (above);
  - `credentials.orgkas.key-missing` for a key that exists but that this admin does not hold, also when it still holds an older epoch: no epoch at all, a record under an epoch above every held one (load, show), or the hub's `epoch_stale` for a store or move while a fresh read of the wraps holds no newer epoch (`orgkas.ts`).
    Either it has not reached the admin yet (a device or another admin's browser passes it on), or the admin who made the current epoch was removed or demoted, so every admin's key of that epoch is refused and nothing passes it on (ADR-1892, open questions).
    The text names both and the safe order in words (calm rule C11): "an admin who stays rotates the organization's key with the agent tool before another admin is removed or loses the admin role; the command is behind "Copy the rotation command"."
    Beside the failure (load, show, store and the move of an own record), the card offers the command `agent-platform subscriptions org-rotate --org <org>` only behind the shared copy control `CopyButton` ("Copy the rotation command", `subscription-login.org.rotation-copy`), as "My subscriptions" offers it for a rotation that is due (`RotateCommand` in `OrgKas.tsx`);
  - `credentials.orgkas.readers-unknown` when the members cannot be verified in this browser, so the first epoch was not made;
  - every other code the text of the error catalog.
- The password lives only in the card's state (never a store, the address, a log or an error).
  The reveal is the shared hook `useReveal` (`ui/hooks/useReveal.ts`) with a time limit and the page's visibility; the vault's "Show a value" (§8.5) uses it without them.

**Claude and ChatGPT subscriptions (KOR-69, [ADR-090](../adr/090-every-subscription-logged-in-centrally.md)).**
Settings section
"Claude and ChatGPT subscriptions" (`settings/subscription-logins`, components `ui/subscriptions/`): every own subscription of both providers
(`core/subscriptions/ownmanage.ts` over `core/credentials/subscriptions.ts`: the one list, each record verified and opened in the browser; never the token) as a card
with provider, status, address and note, which the full list filters by provider, use and state; "Add a subscription" (name, note, optionally "sign in through my mailbox" with an
address) and "Log in now"/"Log in again" start `claude.login` with the subscription's ID on the device the hub prefers
for it (`GET /v1/me/devices?purpose=subscription_login`, for a stored subscription `purpose=subscription_parallel`:
online, able to run the login by its announced features, rule E-58) – no device choice; without such a device the flow says so and names a missing login
program of either provider (`noDeviceCause`, as "Add several" and the check of a
subscription's own mailbox do) – and continue as the relay of the credentials section (link in a new
tab, paste the code); "Name and note", "Use" (only measure, for sessions of the user's organizations, "The shared
pool of DFX" for the role `operator`; an organization or the pool already chosen stays visible to be switched off), "Log out"
(with the place to revoke the token at the provider) and "Remove" (with a confirmation; also for a record that does
not verify).
A record that does not verify says "Nicht prüfbar" with its code and the error catalog's text of it and
offers only "Remove"; one whose author the logs do not name while a log of the user's organizations, or the platform
log one of them needs, is missing is "Noch nicht geprüft" and offers nothing until it is checked (ADR-091 §1, ADR-082
§9.14).
The own mailbox of a stored subscription of either provider may be any body of `contracts/credentials/mailbox.json` (a name, a purpose, a release, an SMTP server or the provider's sign-in), and a field that no contract names yet keeps no record from being read (`readableBody`, as `readable` of the agent tool).
The client writes only what the contract of the subscription allows, and never drops the rest: a change, a logout, a pasted token or a move of such a record is refused and nothing is sent; the rotation of the credential key seals the body again as it is.
Where the own mailbox alone holds more, the refusal is `not_written_whole` and says that this mailbox can be removed first; else it is `newer_record` and says that a newer version saved the subscription.
A device signs in only with an own mailbox that has a password (`mailboxSignsIn`): one with the provider's sign-in is shown and can be removed, but the login of its subscription is by link and code, keeps the mailbox, and "Check mailbox" is not offered.
A subscription of the second provider logs in with its link and code, or automatically with its own mailbox, a further one by its ID; every one of the user's own offers "Use" like one of the first provider.
Every login of a stored subscription of either provider goes only to a device that keeps its mailbox (`can` `subscription_parallel` or `program_parallel`), else it is refused with `no_device_available` and nothing is sent: what the browser reads of the record may be older than a mailbox another session has just set, or the record may not open here.
The login of either provider in the credentials section offers and preselects only devices that keep what the record holds as well, also while no record is stored; it names no ID, so the device of a Claude login must also have announced `subscriptions.own_words` (§8.2, "Claude subscription").
A login the device did not store (`token_invalid`) says that nothing was stored and what to do; only the automatic login of a stored subscription, which alone is compared with the account it had, names another confirmed account as the likely reason (`login-check.not-stored`), any other one, also a manual one of a stored subscription, `login-check.not-stored.new`.
Its own mailbox and its automatic login are those of the first provider, and "Add a subscription" asks for the provider while the hub has the second one.
"Add a subscription" and "Add several" are on this page only; "Add subscription" of the page "My
subscriptions" (KOR-68) leads here (ADR-642), and its "Log in now" of a further subscription that is not logged in or
not readable opens the same login dialog.
A login is started once per attempt; closing the dialog while it starts
sends nothing more.

**The address of a subscription ([ADR-1892](../adr/1892-subscriptions-owned-by-an-organization.md) §6e).**
No subscription of either agent program is stored without the e-mail address of its account (contracts/changes/SUBSCRIPTION-ADDRESS-REQUIRED.md).

- Every request of the client that creates, uploads or moves a record carries the address sealed for its owner (`address`) and for the organizations whose members may see it (`addresses`, `core/credentials/address.ts`): the owning organization or the ones it is released to, and every further organization of the user whose key the browser holds.
  A change of a stored record (name, note, mailbox, use) keeps its account, so it names only `addresses`, among them each organization the record is newly released to; with `address` the hub would take it as another account and end the addresses the request leaves out.
  The logout of the primary record names `address` as well, because a hub from before `logout` takes it for a new login.
  A rotation of the user's key seals the records anew and names no address; the hub keeps the stored ones.
- The first name or note of the person's own login of the first provider is refused (`own_words_device_outdated`) while a device of the person did not announce `subscriptions.own_words`; an older runner would take it for a further subscription (ADR-1882 as amended on 2026-12-29).
- Without an address, or without the key of an organization that must read it, the client sends nothing and says why: `address_required` (the address is missing) and `address_key_missing` (the current key of an organization is not here yet), in the words of `subscription-login.refusal.*` in German and English; the hub's own refusal (`detail.reason` `address_required`) reads the same.
- The client writes no record before its login is complete, and the device stores the record with the address the account itself has, never one somebody typed.
  The one exception is the setup-token login of the own first subscription: it names no account, so the device stores the address entered for it.
  The own mailbox of a new subscription goes with the login request (`mailbox` of `claude.login`, exactly the fields of `contracts/credentials/mailbox.json`, only with the mode `automatic` and `subscription_id`), sealed to the device, which signs in with it and stores it with the login; the client never stores, logs or shows it.
  The use for organizations is set once the login is done (`setSubscriptionUse`, `ui/subscriptions/CompleteSubscription.tsx`), with the address sealed for each of them; when that write fails the page says why and offers to try again, and the login stays.
  A dialog closed before the login ended sets no use: a login that still completes is a subscription without a use, listed as only measured.
  A login that fails or is given up leaves nothing behind, and a new attempt names the same record ID; this holds for both programs and for an organization's subscriptions.
  An address is entered for an automatic login, to sign in with, and for that setup-token login, to be stored.
  The form of a pasted token takes only a token that names the address of its account and says so otherwise.
- A login is offered only on a device that stores the address with it (it announced `subscriptions.addresses`; the hub names no login in `can` of any other one).
  Without such a device the page says that a newer release of the device is needed; a login the hub refuses with `409 peer_outdated` shows the text of that code.
- No visit of a page stores an address.
  What a new key epoch or a new membership leaves due is stored by the device that measures the subscription.
- The title of a subscription is its address on every page (`subscriptionNames` of `ui/subscriptions/texts.ts`): an own record by the address its body names, else by the one stored for its owner, opened with the credential key (`own_addresses`, `addresses`, `storedAddress`); one of another owner by the address its row carries, opened with the member key (`openAddressOf`).
  An entry of "Who used how much" for a subscription of another owner carries it as well (`address` of `GET /v1/me/subscriptions/usage`), so it is titled also when the reader's list no longer holds the subscription.
  The landing page, whose answer (`people`) holds no entry, finds it with the subscriptions of the people; one the hub names no address for and the reader's list does not hold is left out, never shown by its ID.
  The hub names no row of another owner without a stored address.
- No row is shown without its address, of an own, an organization's or a shared subscription of either program, on no page that lists subscriptions ("My subscriptions", "Manage subscriptions", "Credentials", the organization's section, usage, sessions, consumption and AI value), and no count of the client holds one.
  The hub leaves them out of its lists; the client checks it as well (`holdsNone`): a record that names no address and for which the hub's list holds none, and a row of another owner without `address`.
  An own subscription that a session or the usage names and that the reader's list does not hold is left out as well.
  An answer without the list of addresses says nothing about them, so its rows stay.
- No text stands in place of the address: a subscription whose address is only not readable yet - the list is still read or its read failed, a key is not here yet, the record does not verify - is titled with its record ID alone.
- A record from before whose login works and whose account nobody can name is in no list until its owner logs it in, no answer of the hub names a need of it, and no change or move of it is sent.
  Its owner gets the notification `subscription.attention` with the cause `address_unknown`: "A subscription is missing from your lists until its e-mail address is known – log it in now".
  Its link `/subscriptions/all?login=<record ID>` opens the login although no list names the record (`core/subscriptions/unlisted.ts`, `ui/subscriptions/UnlistedLogin.tsx`).
  The client reads it by its ID (`GET /v1/subscriptions/{id}`): a further one and an organization's log in right there under their own name, the own subscription and the own login of the second program on the page "Model access".
  An ID with nothing to log in opens nothing.

**The subscriptions of an organization ([ADR-1892](../adr/1892-subscriptions-owned-by-an-organization.md), [ADR-1882](../adr/1882-review-2-prefers-the-accepted-second-program-model.md) as amended on 2026-12-25).**
Below the own subscriptions, "Manage subscriptions" shows an active admin the section "Subscriptions of the organization" while the hub has `org_subscriptions` on (`ui/subscriptions/OrgManager.tsx`, core `core/subscriptions/orgmanage.ts`).

- One list holds the organization's subscriptions of both providers in one shape.
  It is read with one request (`GET /v1/orgs/{org}/subscriptions?records=sealed&list=one`; from an older hub without `list`, mapped by `core/subscriptions/onelist.ts`), and every record is verified and opened in the browser with the organization's key; a token is never shown.
  The landing page reads its first ten alone (`sort=attention&limit=10`), with the records of these rows; "Show all {n}" takes the hub's `subscriptions_total`, and the line below the rows names the ones that wait for a login (`waiting_total`) and that the full list is ordered by status.
  "Show all {n}" leads to `/subscriptions/manage/all?org=<id>` (list `subscriptions.manage.org`) with search, order and the filters provider and state.
  With several organizations the admin chooses one first, in a line that opens on request, and only that one is read.
- The landing page stays a calm page with both lists (ADR-796 C2): beside this section they show at most seven rows together, the own ones first, each the ones that need attention first.
  The organization's list gets its rows as soon as the own list has all of its own, also while an older hub's summary is still to come.
  Where the own list leaves no row, "Add a subscription" and "Show all {n}" of the organization stay.
- A row is the row of an own subscription (`SubscriptionCard`), which names its provider in both lists ("Provider not reported" for one the web does not know, whose record does not open here).
  It is titled with its address, its own name the second line; a second login of one account says whose quota it shares ("Same account as {title}"), among the rows the page has read: the landing page compares its ten, the full list every one.
- "Add a subscription" asks for the provider, an optional name and a note, and logs it in on an online device that holds the organization's key.
  Its card then offers the own mailbox and the automatic login, for both providers alike.
  Every new one is logged in by its new record ID, also the first one of either provider without a name and note: a login without an ID would replace a subscription this page does not know yet, after a failed read of the list or when another admin added one meanwhile.
  A device that does not keep the records of the provider by their ID is refused with its reason before anybody signs in.
  After a login, once its record is listed, the page checks whether the organization already has that account at the same provider (`refuseSameAccount`).
  If so it takes the login back and names the other subscription and the place to end the login; a check that failed is said, with "Try again" and never as a success (ADR-1882).
  An older hub that refuses the way back (`signature_hub_outdated`) leaves the second login stored: the page says that the organization already has the account, and not that it could not check.
  Subscriptions that do not open in this browser, or of which one of the two logins names no address, were not compared: the page names the first ten with their short ID, provider and reason, and the number of all when there are more, after the login, until the admin closes the message.
  A login without an address is never taken for a second one and never refused.
  A move of a subscription of either provider to the organization compares the account before it starts and says the same, also of one that names no address, or of all of them when the moved one names none.
  When the login was renewed before the write, the move compares the account again before its second write.
- The actions are the same for both programs: "Log in now" or "Log in again", "Mailbox", "Name and note", "Log out" (with the place to end the login at the provider), "Move back to me" and "Remove".
  "Use" is there for none: whom an organization's subscription serves is what its use mirror names, by default the organization, and an admin changes it with `subscriptions use` of the agent tool.
  A record that does not verify offers only "Remove".
- "Move to an organization" is an action on the card of every own subscription, the one of the own sessions included, on this page alone (rule E-61).
  It asks for the organization, says what changes, and moves the record without a new login (`core/subscriptions/transfer.ts`, `POST /v1/orgs/{org}/subscription-transfers`).
  "Move back to me" is the way back, for the person whose move brought the subscription to the organization.
  A subscription with a name or a note then holds the person's permission for the own sessions in its sealed use, but not one that stays beside a login of the own sessions or, for the first provider, one that an older device would misread.
  When it leaves the person's own sessions without a login of the provider (`own_sessions` false), the page says so and what to do, until the person closes the message.
  A move that ended half-way goes on with the same job when the button is pressed again.
- A refusal says what to do in words of its own (`core/subscriptions/refusals.ts`, catalog `subscription-login.refusal.*`): the same account is there already, the login is renewed in the next minutes, the program's limit is reached, further subscriptions are not switched on here,
  the devices cannot store one by its ID yet, another move or a login is running, another person moved it, or the record holds more than the page can write back whole.
- A change of a stored subscription, by its ID or by its kind, and a move replace only the record the page read, by its signature (`expected_sig`).
  A hub that does not know the field stores nothing; the page never asks again without it and says that the platform must be updated first (`signature_hub_outdated`), because a record created again under the same ID could be another login.
  So at such a hub a person's own login that is written by its kind can be neither changed nor logged out until the hub is updated.
  A first login, where no record is stored, names no signature and is stored there as before.
  A stored subscription without a signature the hub can compare is never replaced by a pasted login (`signature_invalid`), and nothing is sent.
- After a concurrent write the page tries once more, and only over a continuation of the login it read first (`core/subscriptions/replaced.ts`), for both programs alike: the unchanged record, or a later version of the same kind with the same login or of the same account.
  The same account is the same address and no two different accounts, as the opened records name them; the agent tool decides by the same rule (`continues` of `agent_platform/subscriptions.py`).
  An equal version with another signature, a lower version, a later one with neither the login nor the account, a record with another ID, one that does not open and a login stored where there was none are a replacement.
  Then nothing is written, and the page says that the subscription was replaced meanwhile and nothing was changed (`subscription_replaced`); a subscription removed meanwhile is not created again (`not_found`).

**Mailboxes (KOR-74, [ADR-099](../adr/099-mailboxes-read-by-the-platform.md)).**
Settings section "Mailboxes"
(`settings/mailboxes`, core `core/credentials/mailboxes.ts`): the ten own mailboxes changed last
(`GET /v1/me/mailboxes?limit=10`, each record opened in the browser), each with name, address, purpose, the workgroups it is released to and "for the automatic
login" on the primary one; "Add a mailbox" (name, purpose, address, IMAP host, port 993, user, password), "Change"
(the password field stays empty to keep the stored one), "Release" (checkboxes of the workgroups the user has access
to; the sealed `use {wgs}` and its plaintext mirror), "Check" (device request `mailbox.check` with the mailbox body,
sealed to the device) and "Remove" (one confirmation).
"Show all {n}" with the hub's total leads to `/settings/connections/mailboxes`, which reads 25 a page from the hub while it is scrolled and searches the ones read.
It also has an order by name, made in the browser, because the hub holds the names only sealed (E-101): while it is chosen the page reads on to the last page, keeps the hub's order until then, and says so.
Of a release it names the first ten workgroups; "Show all" leads to `/settings/connections/mailboxes/workgroups`, in the order of the release or by name.
A new name is compared with the mailboxes shown while it is typed and, when there are more, with every one before it is saved, because the names are sealed.
Sessions of a released workgroup read the mailbox with
`mail.find`; the password never leaves the record and the device.
The view and its texts (area `mailbox`) are a chunk
of their own loaded when the settings show the section, so the first load keeps its budget.
A mailbox with the
provider's own sign-in (ADR-904 stage S2c, body `oauth`, made with `agent-platform mailbox signin`) shows "Signs in at
its provider" with the command that signs it in again, and offers "Release" and "Remove" only: there is no sign-in
form in the web, no "Change" and no "Check" (`startMailboxCheck` refuses it); no token or client secret reaches the
DOM.

**Subscriptions side by side (KOR-73, [ADR-100](../adr/100-parallel-subscription-logins.md)).**
When the preselected
device can run logins side by side (`can` `subscription_parallel`: it announced `subscriptions.parallel`;
`subscriptionDevices().parallel`; otherwise everything above stays):
- "Add a subscription" also takes the subscription's **own mailbox** (IMAP host, port 993, user, password, address –
  `MailboxFields`), the **organizations** that may use it (`use.orgs`, E-31) and, for the automatic login through the user's own
  mailbox (a checkbox), the address to sign in with and the data of a **new account** (full name, date of birth, and three consents – terms, minimum age, product
  e-mails – each unticked and worded as given by the account holder, the person whose address it is).
  Both providers take all of this; for the second one the device needs `can` `program_parallel`, with a screen `program_screen`.
  Nothing is written before the login: `claude.login` or `program.login` goes out with `extended: true`, the name, the note and the subscription as plaintext `slot`; an automatic one
  may carry `account`.
  A new subscription with its own mailbox always logs in automatically: the request carries `mailbox`.
  The device stores the record with it; the use for the organizations follows ("The address of a subscription" above), and closing the page before that says that it is not saved (`CloseLogin`).
- "Add several subscriptions" (`AddSeveral`, shown only with such a device): at most `MAX_BATCH` (200) rows (provider, label,
  automatic login with address and new account, own mailbox) and one choice of organizations for all; "Log them all in" starts the logins one
  after another, `START_SPACING_MS` (2 s: five requests a start with the row's first read, 150 a minute, a quarter of
  the hub's limit per browser session) apart (`addSubscriptions`, one request and slot each; a start refused
  for the rate waits its `Retry-After`, 1 s without one, and is tried again, three attempts in all), shows each row
  as soon as its login started with the progress of that subscription (stages, the check for humans, link and code,
  done or failed; "again" restarts that row's login) and starts no further login once the dialog is closed.
  Each row chooses its provider while the hub has both, and names it in its progress (`subbatch.provider`); its login
  goes to the device of its provider, and none starts while one of the chosen providers has no such device.
  The rows'
  fallback reads together stay within 150 a minute (`watchRequest`, `tickEvery`; a read refused for the rate shows
  "read failed" and is read again on the row's next tick); after finished rows the list is read again at most every
  5 s, and at once when the dialog closes with such a read due.
- **Check for humans** (`HumanCheck`): a `verify {frame}` response shows the picture of that frame of the login
  sandbox, which the hub only relays (`picture` of `GET /v1/device-requests/{id}`, checked and opened like a response
  with `seq` = its frame; ADR-100 amendment of 2026-12-12: the hub stores no pictures) – until it is there the check
  says the picture is on its way and offers only the relay; the owner's
  click into it goes out as the follow-up `{click: {x, y}}` (fractions of the picture), "Sign in myself in my own
  browser" sends `{relay: true}`.
  The text says the owner does the check and the platform only carries the click.
  To a device with `can` `subscription_screen` (`program_screen` for the second provider) an automatic login says `vnc: true`; while its check waits and its newest `needs_human` says `vnc_available: true`, the button "Take over the screen" of §5.4b stands below the picture (`LoginTakeOver`).
  It sends `vnc.open {kind: "login", id}` with the login's request to the login's device (ADR-106 section 3a); while the person works on the screen no picture comes, and the login goes on by itself.
  The login of one subscription closes by itself once it is done; when its screen was taken over it stays with the reason of the connection's end until the person closes it, and the list is read again then.
  While a login of either provider still has to give its new subscription the chosen use, "Close" first says that the use is not saved yet and where to set it, with "Close anyway" and "Keep open" (`CloseLogin`, also in "Add several").
  The organizations' list reads itself again also when another action takes the login's place; `/subscriptions/all` has its own refresh for that.
  A
  fallback names its `reason`.
- The subscription card shows the address of the own mailbox (never its password) and offers "Mailbox": set or
  replace it (the password is entered anew), remove it, and "Check mailbox" (`mailbox.check {subscription_id}`).
  "Log
  in now/again" of a subscription with an own mailbox that has a password is automatic and goes only to such a device
  (`no_device_available` otherwise).

### 8.2a Personal rules (ADR-344, rule E-48)

Settings section "Personal rules" (`settings/personal-rules`, the first section of the page "Preferences",
`/settings/preferences`): one Markdown field with a character count (at most 20 000 characters, the count turns red
above), "Save rules" and "Remove rules".
The rules
are the user's credential record `personal_rules` (`core/credentials/rules.ts`), sealed in the browser under the
user's `CK` like every credential (§8.2); saving stores a new version without trailing white space, removing deletes
the record.
A record that does not open or holds a body outside the contract is named with its code and never shown;
saving new rules replaces it.
Every new session of the user reads the rules; running sessions keep theirs.
The list of
stored credentials (§8.2) shows the record with its length.

### 8.2b Organization skills (ADR-433, rule E-68)

The page "Organization skills" of the category "Organization" (`/o/:org/skills`, ADR-642; settings section
`settings/org-skills`, page `skills` of `settings/pages.ts`; the former `/settings#org-skills` leads there) of the
active organization
(`ActiveOrg`): the organization's source of the team's Claude Code skills (repository, branch or commit, manifest
path, or "No source"), for each workgroup the source its sessions use (its own override, the organization's, or none)
and a link to the starts in the audit of the organization (`/o/:org/audit?action=session.skills`: the commit and the
number of skills, or the error; the audit is their one place, E-61).
Admins
choose the organization or a workgroup, enter repository, branch or commit and manifest path and "Save source" (a
`settings.skills` event of the org scope, sealed in the browser, `core/org-skills/skills.ts`) or "Remove source"; a
field outside the rules is named before anything is sent.
Members read the section; there is no default source.
A
start that could not use the source is a notification `skills.failed` to the admins that opens this section of its own organization (the click makes that
organization the active one, `notificationOrg`), and the
task's chat names the source and the commit of every start (`session.status` `skills`; a setting the device could not
read names no source and says so).

### 8.3 Connected agents (KOR-24, `11-agent-access.md`)

- `/settings` → "Connected agents": `GET /v1/me/agents`, each with name and computer (opened from the sealed label),
  created, last used and state; "Disconnect" (`DELETE /v1/me/agents/{id}`) after a dialog that says the agent loses
  all access at once and keeps what it has already read.
  The notice after a pairing (`?agent=connected|failed`) is
  only a hint; the state shown is always the hub's list.
  The card shows the newest ten orchestrators and the newest ten earlier agents (`state=live`, `state=ended`, `limit=10`), each with "Show all {n}" and the hub's total to `/settings/agents`, which keeps that half as its filter `state`.
  The list page has the orders newest and oldest first, both by the hub (`sort`), also of one half.
  It also has an order by name and a search over the name and the computer of an agent, both made in the browser, because the hub holds them only sealed (E-58).
  Both are of the whole list: while one is chosen the page reads on to the last page, and until then it keeps the hub's order, shows no result of a search, never says that nothing matches, and names what it waits for.
  Card and list page read again as soon as the client learns that the live agents changed, for example by "Disconnect" of the shell's banner.
- "Confirm full access" (ADR-4749 group C): the menu of an agent the hub lists with `full_access` offers it while one of the person's verified logs names no kind of access for the agent.
  Its dialog says what the agent may then do and how to end it; its confirm button alone appends `agent_access` with `full` to each of these logs with the person's own key.
  One confirmation covers every agent of the person that waits for it: the dialog names them all, and the button states the access of each, agent by agent and log by log (`grantFullAccess`).
  The person states the full access of an agent once at most, and never again per step or per later event.
  An agent connected at `/connect` and a hosted orchestrator the page starts get the statement with that confirmation; the dialog is for an agent connected without it.
  One line above the list names the agents that wait for the confirmation and opens the dialog (`agents.full.notice`); it is the one place that says so.
  The browser remembers the agents the person confirmed (`Prefs.statedFull`), on `/connect`, at the start of the hosted orchestrator and in the dialog; neither the line nor a menu offers a remembered agent again.
  The job `agents` states the full access by itself in every log that names such an agent without a kind (`carryFullAccess`): an organization the person joined or founded later, in the run that adds the agent there; an organization that refused the statement (`peer_outdated`), named once by the dialog, which then has only "Close"; an agent that had not claimed its pairing yet.
  It does so only for an agent the hub lists as active with `full_access` and a key of its own, that no log calls revoked, and that this browser remembers or another verified log of the person states `full` for.
  An agent that holds the person's identity is never offered it and needs none.
  It never changes a kind a log already names, and refuses an agent that any verified log calls revoked.
  An organization whose devices do not know the entry yet refuses it (`peer_outdated`); the others keep theirs, and asking again goes on with the rest.
- An agent that runs in a session on DFX hardware (`session_id`) is shown "On DFX hardware, in a session of one of your
  tasks"; it is revoked with the reason `session_ended` when the session ends (`11-agent-access.md` §11).
- "Organizations to confirm" (ADR-082 §9.1 as amended, `core/org/trust.ts`): the orgs an agent the user replaced or
  disconnected had joined for the user (`unconfirmed` over the verified logs), each by its verified name; "Confirm"
  opens a dialog that names the org again, and only its confirm button appends the user's `trust` entry.
  Until then
  the org's devices are no readers of the user's credential key; the catch-up job then wraps it to them.
- The audit view (§9.2) marks rows with `agent_id` "by agent <name>" ("by agent" when the name is not the user's).
- "Confirmations" (ADR-1750, feature `step_confirmation`, `11-agent-access.md`) shows the ten newest open requests of the user's agents on a step of the person (`GET /v1/me/step-confirmations?limit=10`), each with "Confirm" and "Decline".
  "Show all {n}" with the hub's total leads to its list page `/settings/confirmations` (§12.3c C3); both read again every 5 seconds while they are visible, where a live frame belongs (a defect against [E-105](../KONZEPT.md#e-105)).
  The list page has the orders newest and oldest first and a search in the method, the route and the target of the step, both the hub's (§12.3c C4).
- "Security activity" (`GET /v1/me/audit`) shows the newest ten rows, and "Show all {n}" with the hub's total leads to its list page `/settings/activity` (§12.3c C3), which reads on by the hub's cursor while it is scrolled.
  The list page has the orders newest and oldest first, both the hub's (§12.3c C4); it has no search, because no index holds the actions of an account.

### 8.4 Telegram (ADR-706)

One settings section "Telegram" on the page Connections (`/settings/connections`), the one place of the user's
Telegram bot of the hosted orchestrator.
It is registered like every section by its `settings/sections/telegram/index.tsx`
and loaded lazily inside its own `ChunkBoundary` (`LazyTelegramSection`):

- **Notice first.**
  Before a bot is connected the section shows, in English and German whatever the language of the
  interface, that Telegram bot chats are not end-to-end encrypted (Telegram sees every text of the conversation with
  the orchestrator), with the confirmation and its button ("Continue / Weiter") in both languages; the token form appears only after the user confirms it,
  and the time is kept in the record (`notice_confirmed_at`).
- **Token.**
  A password-type field for the token BotFather gave and an optional bot username for the deep link; the
  browser takes `bot_id` from the token's numeric prefix, seals the record `telegram_bot` under the user's `CK` and
  stores it with `PUT /v1/me/credentials/telegram_bot` (`bot_id` in plaintext beside it).
  The hub's `409 id_conflict`
  with `detail.reason` `bot_in_use` (a reason, not an error code of its own) means the bot is connected to another
  account; the section shows it in the credential views' failure line of a write (`credentials.save-failed`, "Saving
  failed: {reason}") with its own reason sentence, as every other failed write.
  The field is cleared after every attempt and the token is never shown again.
  A new token of the same bot
  (the same `bot_id`) keeps the linked accounts of the stored record when it opens; another bot, or a record that does
  not open, starts without accounts (the agent tool's `telegram connect` applies the same rule).
- **Bot.**
  A connected bot shows its ID, its username and when the notice was confirmed.
  "Disconnect the bot" (disabled
  while the section reads again, as "Remove") asks one
  confirmation and deletes the record (`deleteCredential`, `DELETE /v1/me/credentials/telegram_bot`).
  A record that
  does not open is shown as not verifiable with its code, in the text the list of credentials shows for it
  (`credentials.unverifiable.why`; for `author_not_writer` the repair of the error catalog; for every other code the
  sentence `telegram-bot.unverifiable.action` follows, to connect the bot again or disconnect it), next to the form to connect the bot again and "Disconnect
  the bot"; the same form is shown while the status is `token_revoked` or `mismatch`, whose texts ask to connect the
  bot again.
  In the list of credentials an unverifiable `telegram_bot` record points to this section, where it is
  managed, instead of asking to delete and store it again.
- **Link code.**
  "Link a Telegram account" draws a code (8 Crockford base-32 characters) and sends `telegram.link`
  with its hash to the device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`,
  also when closed) while it is running, connecting or paused (its `status` of `GET /v1/me/orchestrator`, `03-api.md`
  §4.6; the request `telegram.link`, §4.10); otherwise the section says that linking needs the
  orchestrator and links to the page "Orchestrator".
  It shows the code, the deep link `https://t.me/<bot>?start=<code>`
  and the expiry the hub keeps for the request (`expires_at` of the request, once read).
  The record's username is what
  the user typed, not checked by `getMe`: the deep link is offered only while the status (below) is `ok`; without a
  username or in any other state the section asks to send the code to the bot by hand.
  The request ends when the code
  matches, it expires (the device counts wrong codes per Telegram sender) or the user closes the flow: "Close" of a
  request that is still open sends its follow-up `{cancel: true}` (best effort, a refusal is ignored), so the device
  drops the code (ADR-706 §3), then leads back to the button.
  Its answer says whether the account was linked, the code
  expired (the countdown's own text `countdown.code.expired`, §12.3), or another failure with its reason.
- **Linked accounts.**
  Each with its Telegram user ID and when it was linked (from the opened record); "Remove" writes
  the record's next version without it (nothing when the stored record no longer names it; not while the section
  reads the record again).
  At most 10 accounts; then "Link a Telegram account" is not offered.
- **Status.**
  `GET /v1/me/telegram`: the state the device reports (`unchecked`, `ok`, `token_revoked`, `conflict`,
  `unreachable`, `mismatch`) with its time and the counters of refused messages and of answers refused because an
  account blocked the bot, each state in the words of the catalogs (English and German; `unchecked` reads "waiting for
  the check", also right after a new token of the same bot, which the hub sets `unchecked`); the client derives
  nothing.
  While the state is `unchecked` the section reads it again every 5 s (the state only, not the record) and
  stops at any other state or answer and when the section goes; a failed read keeps the shown state.

The chat marks prompts that came over Telegram (§5.2).
The stored credentials (§8.2) name the bot only, with a link to
this section instead of "Delete".
Nothing else of the app shows the bot.
The user's agent does the same with
`agent-platform telegram status|connect|link|unlink|disconnect`, on a command line or through the connector, the token
on stdin (11-agent-access.md §8.4).

### 8.5 Agent vault (ADR-101 decision 5, ADR-904 stage S1e)

One settings section "Agent vault" on the page Connections (`/settings/connections`), the one place of the agent
vault in the web client (`settings/sections/vault/index.tsx`, loaded lazily inside its own `ChunkBoundary`; its texts
are the lazily added area `vault-view`, its title the area `vault` of the first load).
The core is
`core/vault/items.ts` with the record format `core/crypto/vault.ts` (04-crypto.md §4.4a, vectors `vault.json`).

- **Collections.**
  A choice by name: "Personal" (sealed under the user's `CK`), each organization of `GET /v1/me` with
  a verified log ("Organization <name>", its `OK`) and each workgroup of it the user reads ("Workgroup <name>", its
  `WK`).
  A visible sentence says who can use or open the items: personal (only the user's own tasks can use them), shared (everyone who reads the collection can open them) or read-only (only its writers can change it).
  Behind the i symbol beside the heading (C15) stands the rest: that a personal collection is sealed under the user's own key and works only in workgroups of the private organization where only the user writes, and that the policy of a shared item decides which sessions may use it.
- **Items.**
  `GET /v1/vault/items` page by page (200 per page, along `next_before`), each record opened and checked in
  the browser (ADR-101 section S1e).
  A card per item: name, kind, version, expiry (relative, the exact time on demand),
  revocation, purpose and tags; behind "Details" the policy and the VM release (the IDs of the named tasks and of
  the confirmed sessions only on demand through the shared copy control, C9 - never a count of them).
  The section is
  a calm overview
  (ADR-796; it shares the page with three sections, and ten cards would exceed C2): two figures, the hub's `counts` of
  the list answer - every item of the collection and the revoked ones among them, counted by the hub over the whole
  collection on every page, never by the browser (C14; the VM release of an item stays in its "Details", no figure
  counts it), and its ten newest items, the only ones it reads (`limit`), then "Show all {n}" ({n} the hub's `counts.items`) to the full list
  `/settings/connections/vault?collection=<scope>:<id>` (`FullListPage`: the windowed list `settings.vault`, a search
  over name, purpose and tags, the collection named in words above it; an unknown or missing `collection` is the
  personal one).
  The items shown always belong to the collection they were read for: a chosen collection that leaves the
  user's collections falls back to the personal one, which is read anew.
  An item that does not open is "not
  verifiable" with its code.
  "Details" names the first ten workgroups of the policy; "Show all" leads to
  `/settings/connections/vault/workgroups?item=<id>`, the list of all of them, with a search and two orders in the address (`?sort=`): the policy's (the default) and by name.
  There an item that does not open says "not verifiable" with its code above its workgroups, and is read again once the log or the keys of its organization arrive.
  Its way back leads to the full list of the item's collection, and to the vault's page while the item is not known.
  The volume gate measures the section and the full list with the 24 items of the volume
  user's personal collection (`counts.vault_items`).
- **Actions** (where the user writes the collection; one primary action, the others in the card's menu, "Revoke" apart
  in red, ADR-796 C13): "Add an item" (kind, name, purpose, tags, expiry date and the kind's fields; single-line secrets
  in password fields, keys, certificates and notes in text areas; `PUT /v1/vault/items/{id}` with `expected_version`
  0); "Change" (new values - an empty field keeps the stored one - and a new expiry - an emptied date keeps the stored
  one, as the tool; version + 1); "Who may use it"
  (workgroups as checkboxes by name, every task or task IDs, every tool or chosen tools, the VM tools marked; `PUT
  …/policy`; a personal item names the rule of ADR-904 decision 13, which the hub enforces); "Release into VMs" (a task
  ID, 1 to 480 minutes, for an SSH key the confirmation per session; "End the release"; `PUT …/vm`); "Confirm a
  session" (`PUT …/vm/sessions/{session}`); "Revoke" (asked once; `POST …/revoke`).
  A refusal of the hub is shown with
  its reason.
- **Show a value.**
  Only for an item of the personal collection: the user chooses one field and presses "Show"; the
  browser opens the item and shows that value until "Hide", another field or closing the panel.
  The value lives only in
  the panel's state; it is never stored, logged, put into the address or sent.
  The panel uses the shared reveal hook `useReveal` (`ui/hooks/useReveal.ts`, also the KAS login's of §8.2) without a time limit: choosing another field, "Hide" or closing the panel ends a reveal, so an answer still on its way shows nothing.
  No other view shows a value of an item.

The user's agent does the same with `agent-platform vault list|add|rotate --merge|revoke|policy|vm|confirm`; "Show a
value" has no command (no plain value in the tool's output, ADR-101 decision 5).

### 8.6 Task handling (ADR-1012, rule E-82; feature switch `task_handling`)

Shown only while `features.task_handling` of `GET /v1/config` is true; with it off (or a hub that does not name it)
the client shows nothing of this section and sends no `handling`.

- **The dialog "New task" / "Task erfassen"** (§4.1, and the capture dialog of the task overview): one group of three
  options above the prompt field - "To-do only" / "Nur To-do" (just the task, nothing starts), "One session" / "Eine
  Session" (one session works on it), "Orchestrator session" / "Orchestrator-Session" (coordinates subagents, reviews
  and merges, writes no code itself) - what each does behind the one i symbol beside the name of the group (C15), preselected with the organization's
  `default_handling` (`GET /v1/orgs/{org}/task-handling`).
  Before it is read, and when it cannot be read, no option is
  chosen and the task goes with its prompt and without `handling`, so the hub applies the organization's preselection;
  the capture dialog captures a plain to-do (only `task.meta`, no `handling`) while no option is chosen, so no agent
  starts.
  A failed read is said below the options with "Try again", which reads it again.
  The same read names the preselected working modes (`default_modes`): "New task" ticks `coordinator` where it is named; before the read and after a failed one none is ticked, and the failure says so.
  A choice of the person
  always wins and is sent.
  "To-do only" (once chosen or preselected) sends the captured task (only `task.meta`), the
  other two the task with its prompt and `handling`; a request repeated after a lost answer keeps its `handling`, or
  its lack of one, until the person chooses.
  The model select (§4.1)
  stays; without a chosen model the hub applies the organization's role model, a preference the session prefers (not a
  required model: the owner's access fallback still applies, and any device may run the task, ADR-1012 §4).
- **The task.**
  The task page (tab "Details", §5.2b) shows the handling in the card "Agent": a writer chooses it in the select "Task
  handling", saved at once (`PUT /v1/tasks/{task}/handling`; a reader sees its label and value; the hub's `409 conflict` is shown as "only
  while no session runs"; its `409 conflict` with reason `started`, "To-do only" for a task that already had a main
  session, as "a task whose agent has started cannot become a to-do again"; its `409 combination_unavailable` with reason `profile` -
  a task pinned to the third agent program never becomes an orchestrator task, ADR-1012 §7 - as "The agent program of
  this task cannot run an orchestrator session." / "Das Agentenprogramm dieses Tasks kann keine Orchestrator-Session
  ausführen."; for such a task, pinned while `multi_agent` is on, the option "Orchestrator
  session" is shown but cannot be chosen, with that sentence).
  The task overview (§5.1a) shows the handling in its table as the column "Handling" and
  filters by it (one filter with the three values; the filter is applied to the hub's rows like the other ticket
  filters).
- **The settings page "Task handling"** (`/o/:org/settings/task-handling`, linked from the organization's settings):
  five fields - orchestrator model, executor model, single-session model (selects from `GET /v1/orgs/{org}/models`),
  preselected handling (the three options) and preselected working modes (none or the coordinator, by the title of `GET /v1/modes`; not shown for a hub that does not answer them) -, each with where it applies behind the i symbol beside it (C15; ADR-1012 §4 and §7: a role
  model only when nobody chose a model and the workgroup's default agent names none, and only where the task's agent
  runs that model) and the default next to it, a model by its label from the hub's model list ("Default: Claude Fable 5.2"; the model
  ID only while that list cannot name it); "Save" for an admin (`PUT`), read-only for a member; "Back to the
  defaults" fills the defaults the hub answered.
  A calm page (§12.3c): five fields, no list.

## 9. Monitoring and audit

### 9.1 Monitoring (`/o/:org/monitoring`)

- Overview (`GET /v1/monitoring/overview?org=`, live via SSE with `monitoring=1`).
  The devices are not shown here
  (ADR-760): each device is shown once, as its card on the page "Devices" (§7.3), which holds its measured values,
  the drill-down to the VMs of own workgroups, then sessions (CPU, memory, tasks, workspace size, state, usage: tokens,
  cost, context %), below a session its work VMs (KOR-29: CPU, memory, disk, network, runtime, charts), and the charts
  of each.
  The page shows a warning with the hub's count of the VMs and work VMs with a memory alarm in a sample that
  is not stale, also while their device is closed (`summary.memory_alarms` of the overview, refreshed with every read
  of it), one with the hub's count of the devices with low capacity (`summary.capacity_low`; the badge of each device
  on "Devices" names what is short), "No warnings: …" while both are 0, and a link to "Devices".
  The two warnings stay apart: the first is about VMs and work VMs, the second about the hosts, and neither counts into the other (`08-monitoring.md` §1.2).
  A workgroup VM and a
  work VM show the memory inside them like §7.6 (light with reasons, available memory and share, reserve, pressure,
  OOM kills, swap; `08-monitoring.md` §1.1); their host memory is then labelled "Host (VM process)"; a VM of a device
  names the hub's session limit of the device in its toggle ("Sessions (3 of 16)").
  The network shows the hub's rates
  of the newest sample (`net_rx_rate`/`net_tx_rate`),
  else the totals; memory and disk the hub's shares of the sample (`mem_share`, `disk_share`), the context % the hub's
  `context_share` of the session; the cost is the hub's `cost_micro_usd` shown in USD (presentation only).
  A value is
  greyed with its age once the client clock is past the hub's `stale_at` of its sample.
  Their charts add "Memory in
  the VM" (`guest_mem_available_bytes` against `guest_mem_total_bytes` over the chosen range, raw or rollups;
  `08-monitoring.md` §1.1): the row shows the newest value inside, the chart its course, the "Memory" chart stays the
  host's footprint.
- CPU health of a VM and a work VM (CPU-HEALTH, 08-monitoring.md §1 and §6): on its row the badge of the hub's
  `cpu_state` ("CPU: Enough reserve", "tight", "full"), the CPU pressure, the load and, for a work VM, the busy share of
  its vCPUs and of its job limit (vCPUs − 1); a workgroup VM's busy time stands once, in its "CPU" cell (a work VM's
  "CPU" cell is the host's cost of the VM, another figure); a probe that failed reads "not measured", like the memory
  inside the VM.
  Where the runner cannot read a work VM's host process (slot accounts), its "CPU" cell and chart show the cores of the hub's rule instead, the busy share of its vCPUs times its vCPUs (`08-monitoring.md` §6.3a).
  The badge is a judgement of the sample: a row whose sample turned stale shows none.
  The charts add the
  CPU pressure ("CPU pressure", PSI some avg10) and the load and, for a work VM only, "CPU busy" (the busy share of its
  vCPUs and of its job limit); a workgroup VM's busy time is its "CPU" chart, so it has no second one.
  The stall counter
  (`cpu_psi_some_total_usec`) is stored and selectable but has no chart of its own: the CPU pressure is charted once.
- Unassigned entries (`/o/:org/monitoring/unassigned`): VMs whose device the overview does not list and sessions
  without a listed VM (their row's `vm_id`: mostly paused sessions without a VM and sessions being continued) are not
  shown on the monitoring page.
  They have a subpage of their own, headed "Sessions and VMs without a running VM or
  without a listed device", with the same rows, charts and live values and a link back.
  It is a list page (`monitoring.tree`) that reads these entries alone, a page of 100 at a time while it is scrolled
  (`GET /v1/monitoring/overview?part=unassigned`), and again every minute; the `metrics` frames reach the loaded entries.
  When the hub cut the sessions of a page's VMs (`truncated`), it says "Not every session of these VMs is shown."
  Its orders are the hub's (C4 of §12.3c): newest or oldest first, the VMs before the sessions in both.
  It states no number of its rows: a VM stands with the rows of its sessions.
  The monitoring page reaches it through one quiet link with the hub's number of them (`summary.unassigned`,
  counted before the session cap), "Not assigned (N)", absent while N = 0.
  View type of the UI health report:
  `monitoring.unassigned`.
- Volume (ADR-086 §1): the tree is flattened into rows.
  On "Devices" the VMs of an open card and their sessions while
  opened, each session's work VM rows right after it, follow the card in the device list `devices` (§7.3; its labels
  count entries, a card and each row below it, and while older pages of devices exist its total is every device of the
  log plus the rows of the open cards).
  An open card shows the first ten of these rows, and "Show all {n}" leads to their list page (§12.3c C3).
  Rows are memoized on their
  content.
  The ages ("Updated 5 s ago") count in their
  own cells on one shared one-second clock; the tree re-renders only when its data changes or an entity turns stale.
  Task titles come from one selector for the whole list.
  When the hub cut the overview (at most 2 000 sessions,
  `truncated`, ADR-086 §2) "Devices" says "Showing the 2,000 most recently active of N sessions"; when it
  cut the devices at 10 000 (`devices_truncated`) it says "Showing the first N devices; the hub has more".
- Charts (uPlot) via `GET /v1/monitoring/series?range=`: ranges 15 min, 1 h, 6 h, 24 h, 7 d, 30 d, 90 d; the hub
  answers each range's window and whether it read raw samples or rollups, which the line under the range switch names
  once the first chart is loaded; a chart with two metrics reads the second with the window (`from`, `to`, `step`)
  the hub answered for the first, so both have the same buckets; the network chart shows the hub's rate metrics;
  legend and tooltips; values with units; accessible data table toggle.
  Below 861 px every chart is drawn across the content width of its card, with its value range and its time range (§12.1, ADR-3670).
  The data table shows at most the bucket count of the
  longest range (360 rows, newest first) and says how many points it shows when a series has more.
- Device capacity charts (`08-monitoring.md` §6.3, feature `device_capacity_charts`): only while `features` of `GET /v1/config` has the switch on, the page shows below its link to "Devices" two charts in the form of "My subscriptions", each closed until asked for (ADR-796 C6).
  The open state and the range of each stand in the address (`capacity`, `capacity_range`, `runners`, `runners_range`), and each reads its answer only while it is open, for the chosen range, again every minute and on "Load again".
  Both have the range switch of "My subscriptions" (1 h, 5 h, 24 h, 7 d, 30 d, 90 d; default 24 h).
  "Net free over time" (`GET /v1/monitoring/capacity`) draws the hub's free device capacity in percent 0 to 100: the total line and, for at most three devices, one line per device named by its `name_hint` (else "Device n"), with legend, tooltip and data table; a step the hub answers as null is a gap.
  The total line and its column of the data table are named "All devices (weighted by cores)" ("Alle Geräte (nach Kernen gewichtet)"): the hub's average of the devices weighted by their CPU cores (`08-monitoring.md` §6.3).
  The i symbol of the chart (`monitoring.capacity.info`) says how the figure is formed and that it is measured headroom, not schedulable capacity (`monitoring.capacity.headroom`, C15); on the start page the chart has the same symbol (ADR-1291).
  With more devices the chart shows the total line only and says so; a cut device list (`devices_truncated`) is named in one sentence.
  When the hub's `total_missing` says that no step of the window has a total although devices were measured (`all` true), the chart says why in one sentence (`monitoring.capacity.total-missing`).
  That sentence names the first device of the hub's list by its `name_hint` (else "a device without a name", never its ID), its reason (`no_cores` or `no_measurement`) and, with `devices_total` above 1, how many devices give no figure.
  The sentence stands in place of "No data in this time range" when the chart has nothing to draw, and once below the chart when device lines are drawn.
  With `all` false the total line shows its gaps without a sentence; with `total_missing` null or absent (an older hub) nothing changes, and "No data in this time range" stays for a window without any available device.
  The client counts no step and judges no point: it formats the hub's field, and a malformed one makes the answer unavailable.
  "Who used how much" (`GET /v1/monitoring/runner-usage`) shows the hub's total as figures (people, core hours, mean cores, sessions, work VMs, who used most), then the ten people who used most in the hub's order (`?limit=10`), each named by the member list ("you" for oneself) with the hub's `share` as a bar, the core hours and the sessions and work VMs.
  "Show all n" leads to the full list `/o/:org/monitoring/runner-usage` (list page `monitoring.runners`, read on while it is scrolled, search by name, order "used most" or by name, for which everybody is read, the range kept in the address, a link back to the opened chart).
  A span the hub names as `pending` is said in one sentence above the figures and above the full list: its use is still being computed and not yet in these figures (`monitoring.runners.pending`), as the hourly charts say theirs.
  View type of the UI health report: `monitoring.runners`.
  The client computes no figure: core hours are the hub's core-seconds shown in hours.
- Used device capacity per hour (`08-monitoring.md` §6.3a, feature `start_device_capacity`, ADR-1291): while the switch is on, the page shows below the two charts "Used device capacity per hour", closed until asked for like them (`hours`, its range `hours_range`).
  Opened, one range switch (as above) and two stacked bar charts of `GET /v1/monitoring/runner-hours`, one bar per UTC hour in core hours: "Per hour by person" (each person named by the member list, "you" for oneself; beyond four people the three who used most and "n further people") and "Per hour by kind" ("Agent sessions", "Ubuntu VMs", "CI").
  No figure of their own stands above them (C14); the tooltip and the data table name each part and the hub's total of the hour; an hour the hub has not computed yet is a gap, and one sentence names from when the hours are complete.
  The same component stands open on the start page of net free, there in the one period of that page (§4.0, ADR-1291, ADR-3861).

### 9.2 Audit

- `/o/:org/audit`: filters action, actor, workgroup, task, session, time; the hub applies every filter, the time
  window too (`from`/`to`, both inclusive; rule E-58 – the client computes no filter of its own and shows the rows the
  hub sends); newest or oldest first, both the hub's (§12.3c C4); rows show actor display
  name, action, result, target names (decrypted where available), link to the referenced event.
  The hub names no number of the rows, so the page states none, and its live region says each changed filter or order or that no entry matches (`narrowedBy`).
  Admin: "Verify chain"
  (`GET /v1/orgs/{org}/audit/verify`) with result.
  The result shows what the hub's job `audit.verify` stored (ADR-1191), from the answer's fields only.
  Its statement is the hub's `state`, each with its catalog text and colour: `intact` (the chain is intact), `pending` (no broken row found so far, not every row verified yet), `broken` (the chain is broken) and `broken_row` (broken at the row of `broken_seq`).
  An answer without `state` (an older hub) shows what `ok` says, as before.
  Below that it shows the last verified row with the time of `verified.at`, the number of rows not verified yet, and the newest complete re-check from row 1 (`swept`) or that there was none yet.
  When `proof` is `from_anchor` (ADR-063 §6), it says that the chain is provable without a gap from the signed anchor (its `seq` and `published_at`) on and before it only up to the anchor.
  Its re-check line then names the anchor's row as where re-checks start instead of row 1, next to the newest complete re-check as stored (which may have started before the anchor).
  An answer with an unknown `proof`, a `from_anchor` without a well-formed anchor or an anchor next to `full` is unavailable.
- The page is the list page of the audit: its filters, "Verify chain" (an action on its own list) and every row the hub finds.
- Task tab Audit: the newest ten rows of the task under the same filters, and "Show all" to `/o/:org/audit?task=…`, which keeps the filters; the hub's answer names no number of these rows, so the link has none.
- Volume (ADR-086 §1): on the list page the rows are a windowed list (list `audit`): 100 rows at first, 50 more per
  move or loaded page, at most 100 rendered; the next page (hub cursor) is read while scrolling, when the window reaches
  the loaded end.
  An audit row is a heavy row (about 30 elements: the result's ring, the time with its exact-time control, the actor,
  the target with its short ID and copy control, the task, the device, the workgroup and "Details"), so the window is
  two pages of 50 (`MAX_ROWS` of `AuditView.tsx`, ADR-086 §1 "Weight, not only rows"): with 200 rendered the volume gate
  measured 6 718 to 7 133 elements on `/o/:org/audit` and the task's former full tab "Audit", over the page budget of 6 000 (KOR-35).
  Task titles are pulled once per distinct task of
  the loaded rows and read, like agent names, with one selector per list; rows are memoized and never subscribe to
  the store themselves.

### 9.3 Cost monitoring (`/o/:org/costs`)

**(new, [ADR-1010](../adr/1010-cost-monitoring.md); feature `cost_monitoring`.)**
Who causes which costs, and of what
kind, for the organization.
Every figure, share, order and bucket is the hub's (`GET /v1/orgs/{org}/costs`, `GET
/v1/orgs/{org}/costs/people/{user}`, 03-api.md §4.11b); the client sums, divides and orders nothing, keeps no copy of
an answer across loads and reads it on every visit and period change, then again as every page that reads once on
mount (`useFreshReload` of `web/src/ui/hooks/`): every 60 s while the page is visible - the interval of the credit
badge, which reads the balance the real costs are charged from -, when the page becomes visible again and after the
live channel reconnects; a full list is not read again by itself while a further page of it is
on its way or more than the first page is shown.
An answer is applied only if it is the newest of the current request
(period, order) since its last "Reload": late answers and failures of earlier reads - a former period or order, before
"Reload", an older re-read, a first page asked before the further page the viewer scrolled to - are dropped, and a further page only
continues the first page it was asked for (`web/src/ui/screens/costs/useCosts.ts`).
Every applied success clears the
failure shown before it: a further page that arrives ends the failure line of a further page that failed and that of an
earlier failed re-read alike, as the list then holds current data of the hub.
Money is
shown in USD from the hub's micro-USD (presentation only), people by the organization's member list (`NameWithId`), a
task by its number and, where the caller reads it, its title.

- **Feature switch.**
  The seven routes (`web/src/ui/screens/costs/routes.tsx`: `/o/:org/costs`, `/o/:org/costs/people`,
  `/o/:org/costs/tasks`, `/o/:org/costs/models`, `/o/:org/costs/people/:user`, `/o/:org/costs/people/:user/tasks` and
  `/o/:org/costs/people/:user/models`)
  carry `handle: { feature: 'cost_monitoring' }` (`web/src/core/work/features.ts`,
  `COST_ROUTE`); the router leaves them out and the navigation entry "Costs" (below "Monitoring") is hidden while the
  hub has the feature off.
- **Period.**
  The shared range switch of the charts (`web/src/ui/charts/RangeSwitch.tsx`: a radio group, the arrow
  keys move the choice and the focus, one tab stop; not the `FilterBar` of the lists: the page has no filter, only the
  period) Today (the default) / 7 days / 30 days / Custom (two date-time fields, sent as `from`/`to`; before the viewer
  chose a span they propose the last seven days up to now; while one of them holds no date-time nothing is asked and
  one line under the fields says so), and for every period but 30 days - Today, 7 days and every Custom span, also one
  longer than 7 days - a second group Hour / Day, checked by the address's `bucket` or else by the bucket the hub
  answered with; the hub refuses Hour for a Custom span longer than 7 days (pointer `/bucket`, below); the choice is
  part of the address (`?period=&from=&to=&bucket=`) so a link reopens the same view and the sub-pages keep it; the
  viewer's time zone goes as `tz`.
  The hub sums the span `[from, to)`, `from` widened down to its hour, and
  names the span it summed.
  A refused period (`400 request_invalid`) is shown where the hub's pointer names it: `/from`
  and `/to` at that date-time field (marked `aria-invalid`, described by the message), `/bucket` at the Hour / Day
  group, `/period` at the period switch - then no general failure line; another pointer is a failure like any other.
  Where the span reaches back before `recorded_since` (its `from` lies before it; a span that begins exactly at
  `recorded_since` has nothing spread) the i symbol of the figures (`costs.figures.info`) says "Before <time> the course is spread evenly over each
  session's lifetime"; `recorded_since` and `egress_through` may be null (no sentence then, and without the first no symbol).
  Up to when the network egress is in the figures stands visibly below the figures (`costs.egress-through`).
  Every time of the page is
  in the answer's `time_zone`: the times of the lines and of the rates (the spread sentence, the egress line) as the app writes an exact time (`exactTime` of `web/src/core/calm/time.ts`, "12/08/2026,
  05:30"); the time labels of the course chart (tooltip and data table) with the chart's own `Intl.DateTimeFormat` of
  the locale - `dateStyle: 'medium'` per day bucket ("Dec 10, 2026"), with `timeStyle: 'short'` per hour bucket ("Dec
  10, 2026, 5:30 AM") - because no helper of `web/src/core` writes a bucket's date alone in a given zone.
- **Overview** (`/o/:org/costs`, calm building blocks of `web/src/ui/calm/`, criteria C1–C15 of §12.3c), compact:
  the headline figures, the top people and the top tasks (1, 4, 5 below) are open; "By cost type" (2) and "Course" (3)
  stand below them, each in a `Disclosure` closed by default (C6; `?types=1`, `?course=1` open them for a link).
  From
  top to bottom: 1 over the whole width, then 4 and 5 side by side where there is room, then 2 and 3.
  Where the course and the models stand as cards of their own (`CostsScreen.tsx`), they stand above 4 and 5, and the models card shows the first three rows like 4 and 5 (`OVERVIEW_ROWS`).
  The course card, which holds the charts, fills the full width at every width and the models card stands below it, never beside it ([ADR-3757](../adr/3757-every-chart-fills-the-full-width.md)).
  Before that rule the two cards stood side by side from `lg`, because stacked in the full width the volume gate had measured 2 160 px on the desktop, over C2.
  With the models below the course the overview is about 1 584 px high on the desktop (1 302 px before, both in the measuring rig of #3758), so it is an accepted exception of C2 on the desktop by ADR-3757 point 9 (`C2_ACCEPTED` of `web/e2e/volume/calm.ts`); on the phone it keeps C2.
  Closing the course card by default is the one means that would keep C2; fewer rows do not reach it, since even one row per list instead of the three of `OVERVIEW_ROWS` would save about 170 px.
  That means is not taken: the course is the page's only chart, open as the chart card of the prototype's page "Costs" (the DFX Work design, §12.3a), and ADR-3757 point 9 puts the rule before C2.
  No owner's decision beyond the prototype names the open course card; a decision to close it would let the page keep C2 and end this exception.
  The exception holds on the desktop only: the volume gate still checks the phone limit of 2 532 px for this page and for `/platform/fleet` (`C2_ACCEPTED` with `only: 'desktop'`).
  The parts:
  1. Two headline figures side by side, never added: "Real costs (charged)" and "Computed costs (equivalent at market
     prices)", each with an (i) that opens the shared `Explain` sheet (`web/src/ui/responsive/Explain`, not
     `ChartInfo`: one explanation pattern on every screen) naming its formula and rates (below), and the hub's
     `without_task.real_micro_usd` once, as one quiet line under the real figure when it is not 0 ("Charged without a
     task") - never as a person and never in the person lists.
     Under the computed figure one quiet line names the
     hub's `totals.tokens` ("{tokens} tokens", `formatCompact`).
  2. "By cost type": two lists, "Computed costs" (tokens, vCPU, memory, disk, Mac, egress) and "Real costs" (tokens,
     runtime), each with one row per type the hub lists: the type's name - the resources in the words of the price list
     (`billing.market.resource.*`: "Dedicated Mac", "Network egress"), the tokens and the runtime in the page's own -
     with an (i) of its formula and rates (below), its own `UsageBar` of the hub's `share` with the percent, and its
     amount.
     The hub lists only the types with a quantity or an amount in the span (`by_type`); a type it leaves out is
     not shown.
     Below them two `Disclosure`s, closed by default: "Tokens by model" (`?models=1`; the hub's `models`
     in a `ResponsiveTable` - model, computed amount, the hub's share as a `UsageBar`, real amount, tokens - the first
     five rows, then "Show all {n}" with n = the hub's `models_count`, the models with tokens or a charge in the span
     before the hub's cut, to `/o/:org/costs/models`; on the page of one person the same with the person's
     `models_count`, to `/o/:org/costs/people/:user/models`) and "Quantities" (`?quantities=1`; a `ResponsiveTable`
     of every type of both kinds with the columns type - "{type} (computed)" / "{type} (real)" -, amount and quantity
     with its unit, under it "{quantity} {unit} without a price" where `unpriced_quantity` is above 0; no share).
  3. "Course": one stacked bar chart of the computed costs per bucket, one series per type in the type colours (the
     chart series tokens `chart-series-1` to `chart-series-6` of §12.3a, never a status colour), and below it one of the real costs (tokens, runtime), each with the (i) of its headline figure - the chart
     conventions of the subscription charts (`Chart` with legend, tooltip, data table toggle and below 861 px the drawing across the card of §12.1,
     `formatCompact` value axis, the hub's buckets as the time axis; `HoursChart` of `web/src/ui/subscriptions/` is the
     model, ADR-103, ADR-896); the period is the page's switch above.
  4. "By person": the first three of the hub's `by_person` (`OVERVIEW_ROWS`, the `limit` of the request; three keep the
     overview within the calm page height on the phone, criterion C2 of §12.3c - with five the volume gate measured 2 882 px on the
     phone, over its 2 532; on the desktop the page is an accepted exception of C2 by ADR-3757 point 9, above), each with name, the number of tasks, real and computed amount and the
     hub's share of the computed costs (`computed_share`) as a `UsageBar`; the name opens the person's page.
     "Show all
     {n}" (n = the hub's `totals.people`) leads to `/o/:org/costs/people` (`FullListPage`).
  5. "Most expensive tasks": the first three of the hub's `top_tasks` (C2 as above), each with number, title where
     readable, the responsible person, real and computed amount, linking to the task's tab Consumption
     (`/o/:org/t/:task?tab=consumption`) when `readable`; a task with `readable: false` is shown as "Task #N · not
     readable for you", without a title and without a link.
     "Show all {n}" (n = the hub's `totals.tasks`) leads to
     `/o/:org/costs/tasks`.
  The models, people and tasks stand in the hub's order; a head of 4, 5 or the models orders the rows only while they are
  the whole list, because an order of a part says nothing of the rest (the full lists order by the hub).
  The cards of 4 and 5 stand side by side from `lg` and leave out their columns of kind `extra` at every width - the
  person's share and the task's responsible person, which the tables leave out up to 1 180 px anyway - so the names
  keep their room at half the width; both stand on the full lists one link away.
- **Search, order and pages of the full lists** (C4 of §12.3c).
  Each full list reads one list alone, 50 rows per page (`?part=people`, `tasks` or `models`, 03-api.md §4.11b "Short
  lists and pages"): scrolling sends the hub's `next_before` back as `before` with the same order - an opaque cursor the
  client never builds or reads - and with `period=range` and the `from` and `to` of the first page, so every page sums the
  same span; a row that moved between two pages and comes a second time is shown once (`web/src/core/costs/pages.ts`,
  `useCostList`).
  While a further page exists the page names no number of entries, as every full list.
  The order is the hub's: the `FullListPage` order control
  (`?sort=` in the address) offers the hub's orders (03-api.md §4.11b: `people_sort` - computed or real costs, number of
  tasks; `tasks_sort` and `sort` of one person - computed or real costs, the task's number; `models_sort` of the
  overview and of one person - computed or real costs, tokens; each descending or ascending), sends the chosen one to
  the hub (the default `computed_desc` is not sent) and shows the rows as the hub answers them; the client orders
  nothing.
  The search (`#q=`) filters the rows the page holds, as every full list does: the hub reads no name and no
  title - people by their name, tasks by "Task #N" and the responsible person's name, models by their name.
- **Every person** (`/o/:org/costs/people`): `FullListPage` with the same columns as 4, the period of the
  overview kept in the address, the hub's order.
- **One person** (`/o/:org/costs/people/:user`): the person's two headline figures, the course open in its card, the
  split by type (in a `Disclosure` closed by default as on the overview, C6; `?types=1`) and the
  person's first three tasks as on the overview (with ten the page was higher than C2 allows), with "Show all {n}" (n =
  the hub's `totals.tasks`) to `/o/:org/costs/people/:user/tasks`
  (§12.3c C3), also when the three are all, because the search and the order stand there (an earlier address with
  `?sort=` or `#q=` leads there), each linking to the task's tab Consumption when `readable` ("Task #N · not
  readable for you" otherwise, without state, title or link) and naming the task's state as the task list does (its
  words `tasks.state.*` as a `StateLabel`, the states of `TASK_STATES` in `web/src/core/tasks/countdown.ts`; a state
  the client has no word for is left out); this is the drill-down person -> tasks -> task consumption.
  A person
  without costs in the span shows the figures at 0.
- **Every task of one person** (`/o/:org/costs/people/:user/tasks`): `FullListPage` of the same tasks by cost, its order
  sent as the person route's `sort`, back to the person's page with the period kept.
- **Every task** (`/o/:org/costs/tasks`): `FullListPage` of the tasks of the period by cost.
- **Every model** (`/o/:org/costs/models`): `FullListPage` of the hub's `models` of the period in its order (the most
  computed first, the model not known last), each with the computed and the real amount, the hub's share as a
  `UsageBar` and the tokens; a search by the model's name; the period of the overview kept in the address; the order control as on the other full lists,
  sent as `models_sort` (computed or real costs, tokens).
- **Every model of one person** (`/o/:org/costs/people/:user/models`): the same list of the person route's `models`,
  its order sent as the person route's `models_sort`, back to the person's page with the period kept.
- **Who sees it.**
  Every active member of the organization; for anyone else, and while the feature is off, the hub
  answers `404 not_found` and the page shows "not found" like any unknown address.
- **The formulas** (the (i) of each headline figure and of each type, texts of the client, figures of the hub's
  `rates`): computed tokens - the comparison value of the usage counters with its bases (`token_bases`, in the words
  of the task's tab Consumption, `consumption.basis.*`); vCPU, memory,
  disk, Mac - reserved capacity x the time it was held x the market price in force then; egress - bytes x the GiB price;
  real tokens - tokens x the price list's price per million tokens x the factor of the access kind; real runtime - VM
  hours x the price per hour of its size (`price_list_versions`).
  The market prices themselves are not listed a second
  time: the hub sends `rates.market_prices` to an admin only (ADR-477 §7, ADR-1010 §5), and an admin's (i) links to
  the one place of that list with its sources, the market prices of the section "Credit and usage"
  (`/o/:org/billing#billing-market`), or says "No market price was in force in this period" where the span had none;
  the (i) of every other member shows the formula alone.
  Only the overview's answer names `rates`: on the page of one
  person each (i) shows the formula alone, without bases, market prices or price list versions.
- **Empty, loading, failure** as the subscription charts show them; a period without costs shows "No costs in this
  period" and the headline figures at 0.
  Each of the seven pages shows every state of its read: "Loading" until the first
  answer, a failure with its reason and "Reload" in place of the rows while nothing was read, and a failed re-read (the
  interval, visible again, a reconnect) or a failed further page with its reason and "Reload" beside the rows it keeps
  (`StaleFailure` of `web/src/ui/screens/costs/parts.tsx`), so kept rows never look current.
  The failure is the shared calm read state (`ReadState` of `web/src/ui/calm/ReadState.tsx`), which the AI value
  overview (§9.3a), the open pull requests and the monitoring page (§9.1) use as well: once a "Reload" pressed in it
  read successfully, the focus moves to the heading of the page, never to the body (WM-18, also with the switch
  `work_management` off, §12.1a).
- Volume: the overview and one person's page ask for the rows they show (`limit`, three and ten); the full lists are read page by page and windowed like the task list
  (100 rows at first, 50 per move, at most 200 rendered).
  View types of the UI health report: `costs`,
  `costs.people`, `costs.person` (with the list of the person's tasks), `costs.tasks`, `costs.models`,
  `costs.person-models`.

### 9.3a AI value overview (`/o/:org/costs/value`)

**(new, [ADR-1164](../adr/1164-ai-value-overview.md); feature `ai_value`.)**
What the tokens of the organization are worth, valued twice: as the subscription value and as the API value.
Both are comparison values: nothing is charged, and every page of the overview says so behind the i symbol of its title (`value.info`, C15: "Both are comparison values: nothing is charged.").
Every figure, share, count and order is the hub's (`GET /v1/orgs/{org}/costs/value`, 03-api.md §4.11b); the client sums, divides and orders nothing.
The answer carries both views at once; the view switch only chooses which of the hub's figures and which of the hub's orders a page shows.
The pages read their answer as the pages of the cost monitoring do (`useReads` of `web/src/ui/screens/costs/useCosts.ts`, `useFreshReload`): on every visit and change, then again as every page that reads once on mount, an answer only for the request it was read for, nothing kept between two visits.
The code is `web/src/core/costs/value.ts` and `web/src/ui/screens/costs/value/`, its texts the lazily loaded area `value` (`web/src/core/i18n/lazy/value.*.json`, German and English).

- **Feature switch.**
  The six routes (`/o/:org/costs/value`, `/o/:org/costs/value/tasks`, `/o/:org/costs/value/people`, `/o/:org/costs/value/models`, `/o/:org/costs/value/assumptions`, `/o/:org/costs/value/subscriptions`) stand in `web/src/ui/screens/costs/routes.tsx` with `handle: { feature: 'ai_value' }` (`AI_VALUE_ROUTE` of `web/src/core/work/features.ts`).
  The router leaves them out while the hub has the feature off.
  They do not depend on `cost_monitoring`: either feature is served alone.
- **Navigation.**
  An entry of its own, "AI value" ("KI-Gegenwert"), in the category "Monitoring and audit" right after "Costs", hidden while the hub has the feature off (`web/src/ui/screens/costs/nav.ts`).
  It is no link of the costs pages, because the costs pages are gone while `cost_monitoring` is off and the overview must still be reachable.
  It is the current page on its own sub-pages; "Costs" names its own sub-pages one by one (`also`) instead of every page below its path, so it is not the current page on the AI value overview.
- **View.**
  The shared range switch of the charts (`RangeSwitch`) with "Subscription value" (the default) and "API value".
  The view is part of the address (`?view=api`; the default view leaves the address as it is), kept beside the period of §9.3, so a link and a reload open the same view and every sub-page keeps both.
- **Period.**
  The period switch, its address, its refusals and the spread sentence are those of §9.3 (`PeriodBar`, `useCostPeriod`).
- **Overview** (`/o/:org/costs/value`, a calm landing page of §12.3c):
  1. Four headline figures of the chosen view (`Overview` figures): the value in the period, the price per million tokens ("none" while the period has no tokens), the tokens consumed and the number of tasks.
  2. Behind the i symbol beside the view switch (`value.view.info`, C15): what each view's value is.
  3. One line that compares both prices per million tokens, shown while the hub names both.
  4. One line with the hub's `factor` ("The API value is {factor} times the subscription value."); while it is null the line says the hub's reason `factor_reason` (`no_subscriptions`, `no_priced_subscription`, `subscription_cost_zero`, `no_tokens`), a code the client has no sentence for, or a missing reason, as "No factor for this period."; the client works out no reason of its own.
  5. Behind the i symbol of the title, the spread sentence ("Before {time} the tokens are spread evenly over each session's lifetime.") while the hub names `recorded_since` and the code `spread_before_recorded_since`, the time in the answer's time zone.
  6. Side by side where there is room: the people and the tasks with the highest value of the chosen view, the first five rows of the hub's lists (ordered by the view: `people_sort` and `tasks_sort` `subscription_desc`, the API view the hub's default), each with "Show all {n}" (n = `totals.people`, `totals.tasks`) to its full list.
  7. A person row names the person by the member list (`NameWithId`), the number of tasks, the chosen view's value, the tokens and the hub's share as a `UsageBar` (`api_share` in the API view, `tokens_share` in the subscription view, which is the share of the subscription value).
  8. A task row names the task with the costs pages' own `TaskName` (its number and, where readable, its title with the link to its tab Consumption; "Task #N · not readable for you" otherwise), its responsible person, the chosen view's value and the tokens.
  9. Closed until asked for (C6): "By model" (`?models=1`; the first five of the hub's `models`, "Show all {n}" with n = `models_count`) and "Course" (`?course=1`; one bar chart of the chosen view's `series` over the hub's buckets, in a chart series token of §12.3a).
  10. The link "Every assumption and the prices per tier" to the assumptions page, the one place of the tiers and the assumptions of the period (the overview shows neither).
- **Full lists** (`/o/:org/costs/value/tasks`, `/o/:org/costs/value/people`, `/o/:org/costs/value/models`, each read page by page with `?part=` as the full lists of §9.3; `FullListPage`, list ids `value.tasks`, `value.people`, `value.models`).
  The rows as on the overview, the period and the view switch above them.
  The order control (`?sort=`) offers the hub's orders of the chosen view, its default first: the view's value descending and ascending, in the API view also the tokens, for tasks also the task's number, for people also the number of tasks.
  The subscription view offers no order by tokens, because the hub's subscription value gives the same order.
  The search filters the rows the page holds (tasks by "Task #N" and the responsible person, people by name, models by name).
- **Assumptions and prices** (`/o/:org/costs/value/assumptions`, a calm landing page).
  The subscription cost of the period ("{cost}, from {priced} of {count} counted subscriptions"), then the hub's `tiers`.
  They stand in one card table (`ResponsiveTable`) per provider under its name (`PLANS` of `core/costs/value.ts` in the order of `PROGRAMS`); a provider without a tier in the answer has no group.
  The columns are the tier, its subscriptions, its active days, its monthly price at the end of the period, its cost and the hub's share as a `UsageBar`.
  The price says "No price" while null, with "{n} other prices in the period" beside it while `price_changes` is above 0.
  On a phone a tier is its name and its subscriptions, price and cost with their names beside each other, which keeps the page within its height with every plan of both providers priced (C2).
  Every plan of a provider is shown, in the tables as in the price fields, because no provider has more than ten (C3); a test fails with the eleventh.
  With the eleventh plan of a provider comes the page of all its plans with a route of its own, a search and a sort (C4).
  One line names the counted subscriptions without a tier (`unassigned`) while there are some.
  The tiers are the closed list of the contract, translated by the client ("Pro", "Max 5x", "Max 20x", "Team Standard", "Team Premium", "Enterprise" of the one provider, "ChatGPT Plus", "ChatGPT Pro 100", "ChatGPT Pro 200", "ChatGPT Pro 500", "ChatGPT Business Standard", "ChatGPT Business Premium", "ChatGPT Enterprise", "ChatGPT Edu" of the other).
  "What applies to this period" lists every code of `assumptions` that is not one of the method as a sentence; "How the values are computed" (`?method=1`, closed by default) lists the eleven codes of the method.
  Every one of the 18 codes has a sentence in German and English, `view_only_not_counted` among them (a subscription only shared to look at - not assigned to the organization by an active member or through the operator pool, and not serving one of its sessions in the period - is not counted).
- **Stored settings.**
  For an organization admin (the organization's log) the assumptions page and the subscriptions page read the stored settings (`GET /v1/orgs/{org}/costs/value/settings`): the newest price of every tier and the newest tier of every subscription.
  They read them on every visit and again after every save, keeping the settings shown until the new ones are read; until they are read the page says so, and a failed read names its reason with "Reload".
  A member who is no admin never asks for them (the hub refuses them with `403 forbidden`, and anyone who is no member of the organization with `404 not_found`).
- **Prices per tier.**
  An admin gets one field per tier in US dollars, prefilled with the stored price, not with the price of a period (an empty field: no price), one group of fields per provider under its name as in the tables of the tiers.
  The fields are closed until asked for (`?prices=1`, C6); what was typed stays while they are closed.
  The assumptions page and the subscriptions page belong to one organization: a change of the organization in the address starts them anew, so nothing typed, saved or refused for one is shown or sent for the next.
  "Save prices" sends the tiers whose field changed (`PUT /v1/orgs/{org}/costs/value/settings`, `prices`), says "Saved" or "Saved: nothing changed" from the hub's `written`, and reads the stored settings and the answer again; the page shows no figure computed from the change.
  A field that holds no price is marked and stops the save; a refused save names its reason.
  Every other member reads the prices in the tables of the tiers and one line says that an admin sets them.
- **Counted subscriptions** (`/o/:org/costs/value/subscriptions`, `FullListPage`, list id `value.subscriptions`).
  The hub's `subscriptions` (`?part=subscriptions`, page by page; the hub refuses it to every other member, so only an admin's page asks for it) are each titled by the e-mail address of its account ([ADR-1892](../adr/1892-subscriptions-owned-by-an-organization.md) §6e): by the reader's own list, else by the address the row carries, and by the record ID while that address does not open here.
  One without an address is no row, while its cost stays in the sums.
  Below the title stands its owner.
  For a record the organization itself holds (`owner_id` is the organization of the page) that is the organization's name, "Organization" while the name is not known, for either kind of record.
  Otherwise it is the owner from the organization's member list (`owner_id`), as "Operator pool" (`pool`), or as "No active member of the organization" while it has neither (`owner_id` null and `pool` false: its owner is no active member, also an operator whose pool no longer reaches the organization).
  The copy control of `NameWithId` gives the ID on request.
  Each row also shows its provider, its stored tier, when its record was created, its active days, its cost and why it is counted.
  The search filters by the title, the owner and the provider.
  An admin chooses the tier in a select, which waits until the stored settings are read; the choice is saved at once (`assignments`) and the page reads the stored settings and the answer again.
  The select offers the plans of the subscription's provider only (`offered_tiers`); an older hub names none and counts subscriptions of the first provider only, so its six plans are offered.
  The client suggests no tier: the plan of a subscription is sealed in its record, and the client does not read it for this page.
  A member is told that only an admin sees the single subscriptions.
- **Overlap with the cost monitoring.**
  The headline API value repeats the computed token costs of `/o/:org/costs`, and `/o/:org/costs/value/models` in the API view shows the per-model token value and tokens of `/o/:org/costs/models`.
  The AI value pages keep both figures: the owner's order of 2026-12-14 for this overview asks for the API value under one view switch with the subscription value, applied to every figure, the chart, the ranking and the breakdown by model, and the pages must work while `cost_monitoring` is off.
  The overlap is a kept one of [ADR-642](../adr/642-every-view-in-one-place.md) §6 ("Kept, with the reason"), which quotes the order; `KEPT` of `web/tests/ui/one-place.test.tsx` points there (`ValueHeadline`, `ValueModelsScreen`).
  While the hub has `cost_monitoring` on, the overview links below its headline to `/o/:org/costs` and the models page to `/o/:org/costs/models`, each with the period kept.
- **Who sees it.**
  Every active member of the organization; for anyone else, and while the feature is off, the hub answers `404 not_found` and the page shows "not found" like any unknown address.
- **Empty, loading, failure.**
  Each page shows every state of its read as the pages of §9.3 do, with their `ReadState` and `StaleFailure` in the words of the area `value` (the stored settings in those of `value.settings`): "Loading" until the first answer, a failure with its reason and "Reload" while nothing was read, and a failed re-read with its reason beside the figures or rows it keeps.
  A period without tokens says "No tokens in this period." and shows the figures at 0.
- Volume: the overview asks for the five rows of each list it shows (`limit`); the full lists are read page by page and windowed (`e2e/volume/value.spec.ts`).
  View types of the UI health report: `costs.value`, `costs.value-tasks`, `costs.value-people`, `costs.value-models`, `costs.value-assumptions`, `costs.value-subscriptions`.

## 10. Build, reproducibility, CSP, SRI, security page

### 10.1 Build output

`npm run build` (Vite) writes to `src/agent_hub/static/`: `index.html`, `assets/<name>-<hash>.js|css`,
fonts, icons, `build-manifest.json`, and `agents.md`, the exact bytes of the guide for AI agents read from its one
source `src/agent_platform/guide.md` at build time (ADR-492; the build therefore needs `web/` together with that file,
and fails without it; it is written after the copy of `public/`, which holds the files of §10.6).
All asset names are
content-hashed; `index.html`, `agents.md` and the files of §10.6 are unhashed; `index.html` and `agents.md` are served
with `Cache-Control: no-cache`; assets with `immutable, max-age=31536000`.
The hub serves `index.html` for all SPA
routes (§2.4), `/assets/…` statically and `agents.md` as `/agents.md`.

### 10.2 CSP and SRI

- The CSP of `03-api.md` §1 applies to every response; therefore: no inline `<script>`/`<style>`, no `style`
  attributes in `index.html`, no `eval`/`new Function`, Tailwind compiled to a file, fonts self-hosted.
- Every `<script>` and `<link rel="stylesheet">`/`modulepreload` in `index.html` carries `integrity="sha384-…"` and
  `crossorigin="anonymous"` (Vite plugin in-repo, tested).
- **Every script the hub delivers is integrity-checked, including the lazily loaded chunks of §12.2** (screens,
  terminal, charts, markdown): the integrity of every chunk is fixed in `index.html`, so the browser refuses a chunk whose bytes
  differ.
  Built variant (KOR-04): `<meta name="asset-integrity">` in `index.html` holds the `sha384` of every script
  and stylesheet under `/assets/`; the in-repo preload helper (`web/src/core/assets/integrity.ts`) loads every file a
  dynamic `import()` needs through `modulepreload`/`stylesheet` links with `integrity` before the import, always
  including the chunk itself, and rejects a file without a known or matching hash (fail closed); preload links precede
  the entry script (checked by the build).
  `npm run build` fails when a chunk can be loaded without an integrity value.
  This settles the former
  conflict between `04-crypto.md` §9 ("SRI for all assets") and this section (only `index.html` tags) in favour of
  §9 (AUD-01 A-08, DOC-01 decision 4); browser test with a manipulated chunk: `web/e2e/lazy-integrity.spec.ts`
  (Chromium; Safari and Firefox on the manual checklist, §12.7).
- Libraries that inject `<style>` elements at runtime are forbidden; xterm.js and uPlot styles are imported as
  static CSS files.
  The terminal uses `@xterm/addon-webgl` (fallback `@xterm/addon-canvas`), not the DOM renderer,
  which injects `<style>` elements.
  M0 verifies that no runtime `<style>` injection remains; if one does, the only
  permitted relaxation is `style-src-elem 'self' 'unsafe-inline'` through an amendment of ADR-019 (script policy
  stays strict).
  A Playwright test fails on any CSP violation report (`securitypolicyviolation` listener).

### 10.3 Reproducible build

Pinned `package-lock.json`, `npm ci`, Node version in `.nvmrc`, `SOURCE_DATE_EPOCH` = commit time, no timestamps or
absolute paths in output.
Two builds from the same commit MUST be byte-identical (CI job compares), whatever the
operating system, the checkout directory and the time: the rules that assign modules to chunks look only at paths
relative to `web/`, never at absolute module ids (HOT-18), and `make platform-ci-linux` builds on the runner device and in the Linux VM below another
directory and fails unless the build hashes are equal.
The
`build-manifest.json` lists `{version, commit, files:[{path, sha256, size}], root_key_fingerprint}`; its sha256 is the
**build hash**, published with each release.
A release build (`npm run build -- --release`) refuses the test key
and a dirty tree and then runs `npm run build:check` itself, so the check of a pull request (`make platform-web`) runs
exactly the checks of a release: reproducibility, the CSP/SRI rules with every lazily loaded chunk, the budget of
section 12.2 and the manifest (HOT-47).

### 10.4 Compiled configuration

`VITE_PLATFORM_ROOT_KEY` (b64u Ed25519 public key) is compiled in.
At startup the client fetches `GET /v1/config` and
compares `platform_root_key`; mismatch → blocking error `platform_root_mismatch`.
The RP ID/origin from the config
must equal `location.origin`.

**Feature switches** (ADR-906 §11).
The same answer carries `features` (03-api.md §4.1): the switches of the hub's
environment.
The client holds no switch of its own – nothing in the build, in the browser's storage or in a setting
(E-50) – and reads a feature as on only where the hub says `true`; an older hub that names none has every feature
off (`core/work/features.ts`).
While the hub has a feature off the client shows none of its entry points: a route
that names the feature in its `handle` (`handle: WORK_ROUTE`) is left out when the app builds its router
(`servedRoutes` of `ui/router.tsx`), so its address shows the not-found screen (§2.4, route `*`) and its chunk is
never requested.
A route without an element of its own whose children were all left out is left out too, so its address is the
not-found screen rather than an empty page; a route with an element of its own stays with the children that remain
(also none), and so does a route registered with an empty list of children.
The one registered route without an element of its own is the full list of the KAS logins (`/subscriptions/access/kas`,
"The organization's KAS login" above), so this rule changes no other route; the router test pins the list.
A navigation entry of a switched-off feature is hidden through its own `hidden` (`workManagementOff`; `NavEntry.hidden`
of `ui/nav.ts`); a header action or another control asks `workManagementOn`.
Work management is the first such
feature; this package adds no route and no entry of it yet.

### 10.5 Security page (`/security`)

Shows build hash, commit, platform root key fingerprint (SHA-256, grouped hex), hub key ID, and a plain explanation:
what the hub sees (`04-crypto.md` §7) and what it cannot see; that web E2EE depends on the delivered JavaScript and
how to compare the build hash with the published one; that execution devices process plaintext of their workgroups.
The page is reached by its address, from the "More" sheet, from the section security of the landing page (§2.4a) and from the notice of the community composer.
No page has a footer link to it: the app shell has no footer, and the footer of the landing page holds only the entries of dfx.swiss.

### 10.6 Installable app and push notifications

- The website can be installed on a phone and on a desktop (request of 2026-12-02).
  The build writes
  `manifest.webmanifest` (name, start URL `/app` – the way into the app, §2.4 –, scope `/`, `display: standalone`, theme colour, icons), `icons/*.png`
  (192, 512, a maskable 512 and the 180 px Apple touch icon) and the service worker `sw.js` next to `index.html`; all of
  them are listed in `build-manifest.json`.
  `index.html` links the manifest and the Apple touch icon and carries the
  meta lines of an installed app.
  The hub delivers the manifest and the worker revalidated (`no-cache`) and the icons
  for a day (`agent_hub.static_routes`); the CSP admits them with `manifest-src 'self'; worker-src 'self'`.
- The service worker handles push only: it has no `fetch` handler and keeps no cache of the app, so it can never serve
  or keep code - every script still comes from the hub, integrity-checked (§10.2).
  It is registered at `/` with
  `updateViaCache: 'none'` only when the person switches push on; at every start of an app that has one, the client
  asks it to update and renews the subscription (`skipWaiting` and `clients.claim`: a new build takes over at once).
  The push code and the settings section load on demand, outside the first load (§12.2).
- Push notifications (03-api.md §4.9): switched on per browser in Settings → Push notifications, which asks the
  browser's permission only on the person's click; the section lists the ten newest push subscriptions of the account from the
  hub (`limit=10` with `endpoint_sha256`, by which the hub names this browser's own row; rule E-50: the subscriptions are stored on agent.dfx.swiss, only the browser's consent is given on
  the device), and "Show all {n}" with the hub's total leads to every one of them, `/settings/preferences/push`, newest or oldest first
  by the hub (`sort`); any of them is removed in both places.
  On an iPhone, push works only in the app added to the home screen; the section says so in
  Safari.
  The worker turns the content-free payload into a fixed sentence in German or English, opens the task's page
  on a click (same origin only) and sets the app badge to the unread count.

## 11. Background jobs (`core/jobs`)

Run while signed in and unlocked; serialized per org; status visible in a small "Sync" indicator.
The long-task monitor
(§12.9) is not one of these jobs: it runs from the start of the page, signed in or not.

1. **Log verification** (`log/`): on login, on SSE `log` frames and on events with `lh` > verified head.
   Rollback
   (`log_rollback`) or fork (`log_fork`) → **blocking error screen** for that org ("The server presented an
   inconsistent membership history"), no further reads or writes in that org, with the evidence (heads) for support.
   The first run of a page load compares the answer with the head stored before its request, a later run extends the log this tab verified.
   A stored head at or below the verified one must lie on the verified log; a newer one, which another tab of the browser stored meanwhile, is no rollback and is kept.
   A save replaces only the stored head that was compared, in one transaction; one that another tab stored meanwhile is compared first, and the log is used only after that.
   A run that fails with a transient hub error (`unavailable`, including an unreachable hub, or `rate_limited`) fires
   its trigger again after a backoff of 1 s → 30 s with jitter until a run succeeds; a refusal still blocks the org
   (KOR-05).
2. **Wrap verification:** every fetched wrap is checked (signature, W1–W2); violations are ignored and counted
   (`wrap_unauthorized`).
3. **Catch-up wrapping:** after every log change and every 10 minutes: `GET /v1/orgs/{org}/catch-up`, create the
   wraps the user may create, `POST /v1/wraps`.
   The browser confirms exactly the slots `catchUpEpochs` gives (the
   current epoch; every epoch of a workgroup for an admin reading it by inheritance, ADR-058 §2) and, until every
   runner verifies ADR-058, never wraps a workgroup key for a device when the user reads that workgroup only by
   inheritance and did not create the epoch (`compatSkip`).
   An admin's browser also wraps the organization's own credential key, in every epoch it opens, for the admins
   of the verified log and their agents without one, never for a device (`orgCredWraps`, ADR-1892, KM-35).
   The wraps go out one request after another, at most 20 each, so the hub answers each within its maximum (ADR-4525).
   Right before each request, a run checks that the identity, the organization's verified log and the platform log are
   still the ones it confirmed the wraps with; when one changed meanwhile it sends no more of them and starts again with
   a new offer, at most three runs in all.
   The logs of the user's other organizations start no run again: they count for the user's own `cred` slots alone, which
   are confirmed once more with the logs of that moment.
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
   5a.
   **Vault re-seal** (`vault-reseal`, ADR-904 S1e): on login and on the interval, in the queue of the first verified
   org and serialized with the credential re-wrap, every personal vault item that is not revoked, is sealed under an
   older epoch than the newest own `CK` and was written by the user or a current agent of the user is sealed again by
   the user under the newest `CK` (version + 1, same ID, kind, body and expiry).
   An item a former agent of the user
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
  a category are a bar above each of its pages (in the look of the light tab bar).
  The settings are the category
  "Account", reached from the one account entry of the header (an icon named "Account and settings", on every width);
  the header holds no other navigation ([ADR-765](../adr/765-header-without-navigation.md)); the tree with every page
  is ADR-642 §2.
  While the hub has work management on, the category "Tasks" also holds the topics with the views of an open topic,
  and the header the two actions search and "Create" (§12.1a).
  The entry Home carries the number of Home's tile "Waiting for you" in both states of the feature `start_net_free`; while the feature is on, the entry Tasks also carries the badge of the decisions on the user's own tasks (`needs_decision_mine`, §4.0, §5.1a, ADR-1189 §6).
  The sub-pages `/o/:org/situation` and `/o/:org/people` belong to the entry Home, which is their current item in both states of that feature (the fixed list `also` of `screens/home/nav.ts`; `isCurrent` reads no switch of the hub).
  While it is on, the sub-page of a situation leads back to Home, and the one of every person leads back to "Tasks" (open decision D-1189-4 of ADR-1189).
  Pages outside the tree are reached from the page they belong to, each named with how it is reached in the list of
  pages outside the main navigation of `one-place.test.tsx`; among them the page "Monitors" and its full list (§5.1d),
  reached from the link "All monitors" of a task's monitor block.
- Mobile-first Tailwind; breakpoints `sm` 640, `md` 861, `lg` 1101 px (the widths of the DFX Work design: the phone layout up to 860 px, the icon rail from 861 px up to 1100 px inclusive, the full sidebar from 1101 px).
  Below `md`: a white bottom navigation with a
  24 px icon above each label (Home, Orchestrator (the hosted orchestrator, ADR-320), Tasks (the overview of §5.1a, the
  category "Tasks"), Notifications, More); the other top-level items – AI subscriptions, Community, Organization,
  Monitoring and audit, Platform – and the security page are full-width rows in the More sheet; settings stays in the
  header account entry.
  From `md` to `lg` the main navigation is a 72 px full-height white icon rail at the left, below
  the header, that never wraps: one column with one entry per row, each its 20 px icon centred in a target of at least
  44 × 44 px, the label as the link's accessible name, exactly (visually hidden), and as its tooltip (`title`, as the
  account entry of the header), a badge as its count on the icon's top-right corner (the number hidden from screen
  readers, a phrase such as "3 new" the link's description), the current item marked (`aria-current="page"`);
  the workgroups are left out there.
  The content column (notices, banners, the sub-navigation of a category and the
  screen) stands next to the rail.
  From `lg` the same column is a 240 px full-height white sidebar with a 64 px brand
  row, 20 px icons with their labels, the top level and then the active org's workgroups; the content column has its
  own exactly 64 px white header with the discovered header items right-aligned and its bottom border directly below
  the action bar.
  Notices never sit in that bar: they take a full-width row below it, across the shell below `md` and
  across the content column from `md`.
  Below `sm`, every header action stays reachable
  as a 44 px icon control; its full accessible name remains, while textual labels are hidden to keep the bar bounded.
- Touch targets ≥ 44 × 44 px; no hover-only functions; composer stays above the on-screen keyboard
  (`visualViewport`).
- Terminal on phones: horizontal scroll at fixed geometry, pinch-zoom allowed on the terminal container only,
  "Follow" toggle reachable with the thumb.
- Every chart spans its card ([ADR-3670](../adr/3670-every-chart-spans-its-card.md), CONTRIBUTING.md "Every chart spans its card").
  Every chart of a time series is drawn with the shared `Chart` (`web/src/ui/charts`) or the line chart `LineChart` (`web/src/ui/calm`), and at every viewport width it spans the content width of its card or container, at a height that makes its course readable.
  A small drawing beside a label is never the only drawing of a chart that has a card of its own.
  From 861 px the shared chart is the uPlot chart of §9.1, its plot 200 px high and at least 80 px where a caller gives it a `height` (the compact cards of §7.6), named by its title with its data table as the accessible alternative.
  A chart that a row of a table opens stands in a row of its own across every column of the table at every width, never in a cell beside other cells (ADR-3757 point 6).
  The rest of this item up to the line chart holds for the shared chart below 861 px.
  Below 861 px the shared chart is an SVG drawing across the content width of its card, 128 px high, 64 px in a compact card (the only form of the drawing).
  A row above the drawing names its value range from 0 to the top of its scale, written as the value axis of the wide chart writes it, with a unit both ends share written once at the end (`0–100 %`, `0.00–4.50 core hours`).
  A row below the drawing names the start of its time axis at the left and its end at the right, written as the ticks of the wide chart's time axis; an axis longer than 12 hours names the date of both ends, so a day back from now never reads as `11:05 – 11:00`.
  An axis shorter than 5 minutes (a short job) names the seconds, here and on the axis of the wide chart, so its ends never read alike (`SHORT_AXIS` of `units.tick`).
  These are the real ends of the scale: the top is the fixed top of the chart or else its largest value (the highest stack of a bar chart), and the time axis is the one the chart shares with the chart above it, else the span of its preview, else up to the end of its last bar, else from its first to its last point.
  Every point stands at its time on that axis, so charts that share an axis begin and end at the same x; an axis of one point puts it in the middle and names its one time once.
  Hairlines mark the top and 0; there is no gutter at the left.
  A point without a neighbour with a value is a dot in every line, so a line with one value stays visible; on the wide chart only `isolated` asks for such dots.
  The names of the series with their newest values (with a preview their values at now and its caption) stand below the drawing, each beside its colour.
  A compact card (the platform overview, §7.6) draws its chart 64 px high and names the newest value of its line at the right of the value range instead (the name of the line repeats the card's title; the drawing's name for a screen reader keeps it); where both do not fit one line, the value wraps below the range and is never cut off.
  Its two rows stand directly against the drawing, and below 861 px the card keeps 8 px of room above and below instead of 12 px, so the platform overview stays within the height of C2 on a phone (measured in ADR-3670).
  A screen reader hears the drawing's name once: the names with their values, the value range and the time range; the visible rows are hidden from it.
  The line chart `LineChart` has one form at every width (§12.3a "Charts"): it spans the content width of its card body less the card's inset of 16 px left and right, 220 px high and 180 px below `md`, and at least 180 px where a caller gives it a `height`, with its largest value and its unit and 0 in a gutter at its left and its first, middle and last x label below it.
  Its accessible name is its title alone, its axis texts are hidden from a screen reader, and the table of its figures in a disclosure of the same card is its accessible alternative.
  At every width a place inside a card that is narrower than the card (a cell of a table, a column of a grid) gives the chart the width of the card: the open memory and CPU timeline of the CI checks takes a row of its own across every column of the table at every width (`below` of `ResponsiveTable`), so the page does not scroll sideways (C12).
  `web/tests/ui/charts-span-their-card.test.ts` reads the text of `web/src` and fails on uPlot or a part of the shared chart imported outside `web/src/ui/charts` (also lazily and with `.tsx`) and on another chart library anywhere.
  Outside the shared charts it fails on a polyline, a polygon, `points={…}`, a `<rect>` sized from values, a `Path2D`, a 2D canvas and the commands of an SVG path built from values (the forms of ADR-3670 point 11).
  From the parsed tree of each file, with every value it may have (an expression it cannot judge so is reported),
  it also fails on a `<Chart>` or `<LineChart>` given a lower `height` than above or standing in an element of the same file with a fixed width or a maximum width below 18 rem in one of its class strings or its styles (ADR-3670 point 13);
  `w-0` beside `flex-1`, `grow` or `flex-grow` of the same variant in the same class string fills the rest of its line and passes.
  ADR-3670 points 11 and 13 hold the complete lists of what it fails on; every other form is for the review, among them a relative path command alone in its template, bars of `<div>`s sized in a style and a path built by a helper of another name;
  the two arrows of the timeline screen are accepted by their exact code, not by their file.
- Every chart fills the full width ([ADR-3757](../adr/3757-every-chart-fills-the-full-width.md), CONTRIBUTING.md "Every chart fills the full width").
  At every viewport width every chart (every use of the shared `Chart` or `LineChart`, every component that renders one, and anything else that draws a series of values) fills the full width of its content area: the content box of the page's content column, or of the innermost container it stands in that itself spans the full width up to the content column.
  Such a container is a card, a section, the panel of a disclosure, a dialog, a drawer, a popover or a row of a table across every column (ADR-3757 point 3).
  Two charts never stand side by side: their boxes never share a horizontal line of the page, and several charts stand one below the other, each in the full width.
  For this one chart is one distinct rendered drawing: a component that renders a `Chart` or `LineChart` (such as `HoursChart`) is no second chart beside the drawing it renders, and it must still fill the full width.
  No element between a chart and the content column is a grid with more than one column at any breakpoint, CSS columns, a flex row with other content beside the chart, a table cell or column shared with other content, a fraction or percentage of the width below the full, a maximum width other than the page's own, or a width that does not stretch (ADR-3757 point 6).
  Only horizontal spacing counts, and vertical spacing (`mt-2`, `pb-2`, `gap-y-…`) is allowed; the shorthands for all sides (`m-…`, `p-…`, `margin` or `padding` on all sides in a style) count for their left and right part.
  No element between a chart and the content column has a horizontal margin (such as `ml-4 sm:ml-8` of an indented row of a chat), and no plain wrapper inside a container has a horizontal padding.
  The own horizontal padding of a container is allowed: the card's inset (also its own `p-4`, as the card of `web/src/ui/charts/Chart.tsx`), the page's padding, `pl-6` of the panel of `Disclosure`, `md:px-4` of a row of a table.
  The chart's own header line (title, i symbol, value, range switch, switch "Preview", the control of its data table), its legend, its range rows, one row of controls shared by charts one below the other, and text above or below it stay allowed.
  The heights above stay as they are, and the rule has no exception by page, breakpoint or feature; it takes precedence over the height of C2 (§12.3c) as ADR-3757 point 9 says.
- `web/tests/ui/charts-fill-the-full-width.test.ts` enforces that every chart fills the full width ([ADR-3757](../adr/3757-every-chart-fills-the-full-width.md), CONTRIBUTING.md "Every chart fills the full width").
  From the parsed tree of each file of `web/src` it fails on a `<Chart>` or `<LineChart>`, or a component of the same file that renders one, that stands in an element of the same file which places it against the rule at any width, with or without a variant such as `lg:`.
  Those places are a grid of more than one column (`grid-cols-<n>` with n > 1, a template of several tracks, `grid-cols-subgrid`, `grid-flow-col`, `auto-cols-…`, `gridTemplateColumns` in a style; a span over every column such as `col-span-full` exempts nothing) and CSS columns (`columns-…`, `columnCount` in a style).
  They are also a row (`flex-row`, or `flex` or `inline-flex` without `flex-col`) that holds it beside a sibling, also one given as a plain expression such as `{note}`, or repeats it, a cell of a table (`<td>`, `<th>`, `role="cell"`) and a fractional width (`w-1/2`, `basis-1/3`, `w-[50%]`, a style in percent).
  They are also an alignment that does not stretch it (`items-start` or `self-center` in a flex column or a grid, `justify-items-center` in a grid, unless its child is `w-full`) and a width that does not stretch (a maximum width other than `max-w-full` and `max-w-none`, `w-fit`, `w-min`, `w-max`, a float).
  A width that does not stretch is also an inline box that takes the width of its content (`inline-block`, `inline-flex`, also `inline-flex flex-col`, and `inline-grid`, which with several columns is named for its columns as well) and a fixed flex basis (`basis-64`, `basis-px`, `basis-[20rem]`; `basis-full`, `basis-auto`, `basis-0` and `basis-[100%]` pass).
  They are also a horizontal margin on any element around it (`ml-4`, `sm:ml-8`, `mx-4`, `space-x-4`, `m-4` and a style's `margin` for their left and right part, `marginLeft`), while `mx-auto` is no margin finding but centres a width below the full.
  A row of the chat timeline whose item can show a chart (`ChatItem.charts`, the memory timeline of a run) is never indented, also a subagent's, and two charts side by side are one finding of their row.
  A wrapper in another file, a class from a prop or a function, a width in `calc(…)` and whether a chart in a dialog or drawer fills the dialog's content width are for the review.
  Horizontal padding is for the review too: it is allowed as the own padding of a container that spans the full width (a card with its `p-4`, a section, the `Disclosure` panel's `pl-6`, a dialog, a table row across every column) and forbidden on a plain wrapper.
  The topic timeline (`TimelineScreen.tsx`) is no chart under this rule.

### 12.1a The navigation of work management (WM-18; [ADR-906](../adr/906-work-management.md) §§2, 10)

Everything of this section exists only while the hub has the feature `work_management` on; off, and on a hub from
before it, its routes are the not-found page, its navigation entry, sidebar section and header actions do not render,
and nothing of it is read.
Three changes hold with the switch off as well.
Two are of the one capture form (the form of the task overview and of a workgroup's task list): its guard against a
second submit, and its handling of a lost answer (the error line and the question before a changed input, below).
The third is of the shared read state of §9.3 (`ReadState`), which the topics use: once a "Reload" pressed in it read
successfully, the focus moves to the heading of the page, never to the body - also on the cost monitoring, AI value,
open pull request and monitoring pages that already use it.
No other change holds with the switch off: the capture form of the overview and of a workgroup's list, left during its
submit, goes on as before at every await, also before its POST; only the form in the dialog of "Create" (below) stops
there.

- **Topics.**
  The word is "Topic" / "Thema" (open decision D-906-1 of ADR-906, whose statements about a project level change only
  if the owner decides for a project).
  `/o/:org/topics` is a page of the category "Tasks" (navigation entry `topics`, current on every page below it): the
  first ten topics of the organization by name (code-point order, as the agent tool), each its name with its key prefix
  as a link to its shell, and with more than ten "Show all {n}" (C3, the calm overview's link) to `/o/:org/topics/all`,
  the full list in the sub-page shell (list id `topics`) with a search over key prefix and name and an order by name
  (the default, which leaves the address as it is) or by key prefix, a topic without one last (C4).
  A topic is the newest verified `topic.profile` of the organization's scope, its prefix the newest `topic.key`; both
  are opened by the reader's client; the list, its full list and the shell of a topic read both again at every visit,
  side by side, and are held to the page budget (§12.2a), while the sidebar reads them once per sign-in like the
  topics of the capture form; "Show all {n}" and the full list count and search what the reader opened (D-906-11,
  cases 2 and 5, recommendation (a)).
  A reader whose verified log gives no right on the organization's scope (a support person of a released workgroup)
  has no topic and reads none (invariant 16): the list and its full list show the empty state, the shell says that the
  organization has no such topic - never "loading" -, and the navigation entry and the sidebar section are hidden for
  that reader; a log not verified yet is still loading.
  A failed read is said by the shared read state of §9 (`ReadState`): its reason and "Reload", which reads the topics
  anew - the failure goes at once, the page loads, and once a read is back the focus of "Reload" moves to the heading
  of the page that replaced it.
  A read of a visit that fails while topics of an earlier read are shown is said above them the same way
  (`StaleFailure`); they stay and are never presented as the current state, and the page is not marked read until a
  read is back.
  A new topic is created in the capture form ("New topic"), as before.
- **The shell of a topic.**
  `/o/:org/topics/:topic` with the views of the topic as its child routes.
  The views are one registry (`web/src/ui/work/topicViews.tsx`): a package adds
  `web/src/ui/screens/<area>/topic-views.ts` exporting `topicViews: TopicView[]` - `id`, `order`, `path` (one segment
  of lower-case letters, digits and dashes; `''` is the summary, the index; `all` is reserved), `labelKey` (a key of the
  lazy area `worknav`), `Screen` (a `lazyScreen`) and optionally `feature` (a switch of its own beside work management).
  A view's screen reads the topic through `useTopicView()` of `web/src/ui/screens/topics/context.ts` (`org`, `topic`,
  `name`, `prefix`) and renders its own page.
  A path taken twice or out of form stops the app at its start.
  This package registers the summary: the topic's name, its key prefix (or that its tasks are named by their number),
  and the link to the task overview with the topic's filter (`/o/:org/tasks?topic=`), the one place of its tasks.
  A topic the organization does not hold is said in words with the way to the list; a failed pull by the shared read
  state with its reason and "Reload": the failure goes at once and the shell loads while the topics are pulled again,
  and the focus of "Reload" moves to the heading of the page that replaced it, after that page rendered (to its content
  while the heading is not there yet).
  Going from one topic to another is a visit of its own and reads the topics again.
- **Sidebar and page bar.**
  From `lg` the sidebar shows, below the workgroups, the section "Topics": the first eight topics by name with their
  prefix, the open topic also beyond them (`aria-current="true"`) with its views as a further level (the view of the
  address `aria-current="page"`), and "All topics".
  Below `lg` the views of the open topic are the page bar of the topic, in the look of the sub-navigation of a
  category, above the view.
  The section is loaded on first use, so the first load of the app carries none of it.
- **The header search** (`web/src/ui/work/HeaderWork.tsx`, `web/src/core/work/search.ts`).
  A combobox in the header (from `sm`; below it an icon button that opens the same field in the dialog): a key is
  resolved through the hub (`GET /v1/orgs/{org}/topics/{topic}/keys/{number}`, then `GET /v1/tasks/{task}`), a number
  (`12`, `#12`) through the hub's query `number = 12` in two requests at most, whatever the number of the reader's
  workgroups: the organization's count grouped by workgroup (`GET /v1/orgs/{org}/tasks/counts?query=…&group=workgroup`)
  names the one workgroup that holds it, and that workgroup's task list with the same query names the task (a row the
  store holds already needs no request); the task found is the one option and opens with Enter or a click.
  A key or a number of no task and one of a task the reader cannot read are said with the same words (invariant 2).
  A title - and a key or a number that found nothing - offers the title search of the task overview
  (`/o/:org/tasks#q=<text>`, §5.1a), the one place that searches titles: the header search jumps, the overview's search
  filters its list, and both stay.
  For a reader without the organization key a key is text.
  The count of a number is a route of the organization's members: a reader without the organization's scope asks it
  nothing, finds a number only among the rows already read and is told calmly that the lookup is open to members, with
  the title search.
  The arrow keys move between the options, Enter opens the chosen one, Escape closes the listbox, the field keeps the
  focus, and a polite live region says the state of a search once the typing rests.
  **A query** of the query language (WM-11b, ADR-906 §6) is the fifth kind of text: one the parser takes, or one it
  refuses that holds an operator of the language or one of its keywords written in capitals as a word of its own; any
  other text the parser refuses is a title.
  The header search resolves a query with the organization's sealed names, the same reads as the query field of the task
  overview (§5.1a, "The query field"), each shared with it, and runs no query itself: a marked query the resolver takes
  is the one option, "Find the tasks of this query on the task overview", which leads it to that query field with the
  text in the fragment (`/o/:org/tasks#query=<text>`), the one place that applies a query; no request names the text.
  A text the parser takes without such a mark (`urgency is empty`, `order by urgency`) may as well be a title: the title
  search of the text is its first option at once, so Enter searches the titles as before, and the query is the second
  option once the resolver takes it ("2 results"); a text the resolver refuses is simply a title and is never said as a
  refused query, and names that could not be read leave the title search alone.
  A refused marked query is said in the status with the character or the field it concerns ("This is no query: …"), the
  field is marked invalid, the polite live region says it, and the one option is the title search of the same text: a
  refused query is never led to the query field.
  While the names are read or the keys a query writes are resolved, the status of a marked query says the search is
  running and no query is offered; the title search of an unmarked text is offered at once and the status counts it, so
  the status never says "Searching" beside an option; names that could not be read - a failed read,
  or a log of the organization the browser refused - end the wait: they are said for a marked query, with the title
  search; a log not verified yet once the names are read ends it as well ("The names of the organization are still
  being checked, so the query cannot be checked yet."), and the query is offered once the log is verified.
  The names are read only while the text is a query the parser takes, also an unmarked one; the field at rest, a title,
  a key and a number read none of the organization's profiles.
- **"Create"** (`web/src/ui/work/CreateDialog.tsx`, `web/src/core/work/capture.ts`).
  The prominent button of the header opens the one capture form (§5.1a, `CaptureForm.tsx`) in the dialog, preset from
  the page it was opened on: the workgroup of a workgroup's pages, the topic of a topic's pages or of the overview's
  topic filter, the workgroup and topic of a task's pages; the parent is never preset.
  The form offers the workgroups the person may write, the preset one first, and gains two fields: the type (the types
  the chosen topic offers, `GET /v1/orgs/{org}/topics/{topic}/types`; the five built-in types for a reader without the
  organization key; a Task by default) and the parent (a task of the chosen workgroup one level above the type, chosen
  in the parent picker of the task page; none for an epic; required for a sub-task, whose topic then is its parent's and
  cannot change).
  Once the chosen topic's list is read, a chosen type it does not offer is dropped - for the Task where it offers one,
  else its first type - with a parent that no longer fits, and the form says so; the form captures only a type of the
  read list, never while it is read or after a failed read (which offers "Try again").
  The task is captured with `POST /v1/tasks` as before; type and parent follow in one `PUT /v1/tasks/{task}/fields`
  (nothing more for a Task without a parent).
  A refusal is said in words - `409 conflict` as a parent that does not fit the type - and "Save" writes them again
  without a second capture.
  The dialog ignores Escape while the capture is on its way, a request whose answer was lost is kept or a captured task
  waits for "Save"; after a refusal nothing was captured, and Escape closes it.
  After a lost answer the task may be captured already: "Cancel" first says so ("Try again" sends the same request,
  "Close anyway" closes), and the button "Create" keeps the request while the dialog is closed, one per organization
  (never offered in another, kept across a visit there); opened again, the dialog says that the last capture may have
  gone through and the form finishes it with the same task ID and the handling it was sealed with, or "Start a new
  task" lets it go.
  The form hands each request to the button "Create" the moment it goes, so a dialog closed while it is on its way -
  by another organization, also through Back or Forward - loses nothing; the request's own steps decide what is kept,
  whether the dialog is still open or not: gone before the POST (during the uniqueness check or the sealing) -
  nothing is sent and nothing changes; a retry of a lost request is handed over like a first send; the capture
  landed - the request let go at once, and while type and parent
  or custom values are still written only that is held, nothing once they are; refused - let go; in doubt - kept as
  above; a new task chosen - replaced by the new request.
  A write of type and parent or of the custom values that is refused or lost after the dialog went keeps the captured
  task instead: opened again, the dialog shows the form with the task captured, the words of the failed write and
  "Save", as the form shows them while it stays open - never that the task may have gone through.
  Opened again while the request or the writes after its capture are still on their way, the dialog says so calmly
  ("Your last capture is still being sent", "Your last task is captured, and its type, parent and fields are still
  being written"), with no form, no retry and no "Start a new task", until their answer is in; then it offers what the
  answer left, and when nothing is left it says above a blank form how the last capture ended: captured, with the link
  to the task, or refused, with its reason.
  The dialog decides from what "Create" keeps now, never from what it kept when it opened: "Start a new task" is offered
  only for a lost request no submit is working on, and Escape is ignored while a request is on its way, also the retry
  of the form shown; a later step of a request changes only a draft that is still of that request (its task ID).
  The question stays while its request is on its way, its buttons only marked busy, so the focus stays in it.
  After a lost answer the form's error line says that the task may already be captured, and a changed input asks first
  ("Try again with the old input" / "Capture as a new task") - in the dialog and in the overview's form, also with the
  switch off.
  The old input brings back the old title, handling, type and parent; "Capture as a new task" is always a new request;
  a check of the form before the send is said in its own words; a captured task leaves no request kept and is never
  offered again, and the dialog closed by going to another organization does not open again on coming back.
  "Back to the form" (and Escape in the question) leaves it without a send, the focus on the field edited last (else
  the title), and the request stays in doubt.
  A refusal (`400`-`499`, `429` and `401 time_skew` too) created nothing and is said as before - signed by the hub or
  unsigned where the client admits it (`400`, `401`, `413`, `429`: before the hub's signature gate or from a proxy, so
  before the hub stored anything); `409 id_conflict`, an answer whose signature does not verify, a malformed `2xx`, no
  answer, a `5xx` and any other failure after the request went out stay in doubt, and a failure before it went out (the
  device step of a start) created nothing.
  While the question cannot send (a sub-task without its parent, the topic's types not read) it says why; its sending
  buttons wait, "Close anyway" and "Back to the form" do not.
  After the capture the dialog says so, links the task (the focus moves there) and offers "Create another", which gives
  the focus to the first field of the new form.
  The focus never falls to the page's body in the dialog: while a submit runs it waits on the dialog's line "Your
  capture is being sent." (read by screen readers, not shown), and every new form - also after "Start a new task" or an
  answer a waiting dialog followed - takes it at its title, or at its first enabled control for a captured task.
  The capture form of the task overview and of a workgroup's task list gains the same two fields while the switch is
  on.

### 12.1b The timeline and the dates of a task (WM-22; [ADR-906](../adr/906-work-management.md) §§5, 10)

Everything of this section exists only while the hub has the feature `work_management` on; off, and on a hub from
before it, its routes are the not-found page, the view is not in the topic's navigation, the task page has no section
of the dates, the capture form has no date fields, and nothing of it is read.

- **The timeline.**
  `/o/:org/topics/:topic/timeline` is the view `timeline` of a topic's shell (§12.1a, after its summary).
  It reads `GET /v1/orgs/{org}/topics/{topic}/timeline` at every visit with the reader's zone in `tz` (read again for
  the UTC day once the hub refused the zone): the hub's three figures of the topic (the open epics, the tasks due in the
  period, the late dependencies), the zoom - "Weeks" (28 days), "Months" (91 days, the default) or "Quarters" (364
  days), `?zoom=` - and the period (`?from=`), paged by whole periods with "Earlier", "Today" and "Later"; nothing
  scrolls sideways.
  "Today" is the hub's: a read without a period gets the 91 days from the reader's day, and the page takes the start of
  that window as today (the mark on the axis); the client computes no day of its own.
  The rows are the hub's first ten epics by rank, each with its key and title as the link to the task, its dates in
  words ("No dates yet", or "…, from its children" for a span the hub derives) and its bar; a bar outside the period says
  on which side it lies; the hub's overdue state marks the bar and is said in words.
  An epic with children offers "Show the children ({n})" (closed by default, C6): the first ten of the period with "Show
  all {n} children".
  With more than ten epics "Show all {n}" leads to `/o/:org/topics/:topic/timeline/all`.
  Each `blocks` link between two bars shown is an arrow from the end of the blocking bar to the start of the blocked
  one, a late one in the colour of a danger, and each row names its dependencies in words as its link's description;
  on a phone, where the bars stand below the names, the words are shown instead of the arrows.
  A failed read is said by the shared read state (§9.3), a failed read again above the rows that stay.
- **Editing on the timeline** (a writer of the task's workgroup, a bar of the task's own dates).
  The handle at the start of a bar moves the bar (both dates by the same days, in one `PUT /v1/tasks/{task}/fields`),
  the handle at its end moves the due date: the shared drag and drop of §12.3a with the days of the period as its places,
  by pointer, touch and keyboard (Space lifts, the arrows go day by day, Space or Enter drops, Escape puts it back).
  The bar shows its drop place with the pending mark until the hub answered; then every page shown is read again, or
  the bar stands at its old place with the refusal in words - a start after the due date in its own sentence.
  The focus stays on the handle.
  A span from the children is drawn dashed and has no handle.
- **The full list** `/o/:org/topics/:topic/timeline/all` (list id `topic.timeline`, the sub-page shell): every epic in
  the hub's order, or with `?parent=<epic>` every child of that epic, read in pages of 100 while scrolling, each with its
  dates in words and the overdue state; a search over key and title and an order by rank or, once every page is read,
  by start (a row without dates last).
- **The dates on the task page.**
  The section "Dates" of the detail column (§5.2e): the start and the due date in words, or "none", and the hub's
  overdue state; for a writer "Change dates" opens two date fields (1900 to 2999) with "Save" and "Cancel" (Escape as
  well).
  The form says a field that holds no day and a start after the due date before it sends; "Save" sends only what
  changed, an emptied field clears its date; the write waits with the pending mark, a refusal is said in words with
  "Dismiss", and the focus is on "Change dates" after every outcome.
- **The dates in "Create".**
  The capture form (§12.1a) takes the start and the due date; they follow the capture in the same write as type and
  parent, the form sends nothing while the start is after the due date, a change of the type keeps them, and a failed
  write after the capture names them with type and parent.

### 12.1c The issue types and the resolutions of an organization (WM-19a; [ADR-906](../adr/906-work-management.md) §§1, 2, 10)

Two pages of the category "Organization", after "Task handling", routes of the feature `work_management`: the issue
types `/o/:org/settings/issue-types` with the full list of the own types `/o/:org/settings/issue-types/all`, and the
resolutions `/o/:org/settings/resolutions` with their full list `/o/:org/settings/resolutions/all`.
The parts are `web/src/ui/screens/work-config/` and their reads and writes `web/src/core/work/config.ts`.

- **What they show.**
  The issue types: the five built-in types with their icons and levels, and the first ten live own types by name, each
  with its icon in its colour, its level and its colour in words.
  The resolutions: the sentence of the built-in resolution "Done", which is not in the list, and the first ten live resolutions in the hub's order
  (position, then ID) with their places.
  Each landing page links "Show all {n}" with more than ten live ones and "Show the archived … ({n})" when the
  organization has archived ones; the full list shows every row, the archived ones marked "Archived", with a search over
  the names (calm pages C3, C4).
  A row whose name could not be stored is "Type without a name" / "Resolution without a name", one whose newest name this
  browser cannot open "Name not readable here"; never an ID.
- **What an admin does.**
  "New type" opens the one dialog (`Sheet`) with the name, the level (set once), the sixteen icon codes as a choice that
  writes nothing until "Save", and the colour; "Edit" in a row's menu opens the same dialog with the level fixed.
  "New resolution" and "Rename" open a dialog with the name.
  A resolution moves up or down by its row's menu: the new order gets the positions 0, 1, … and only a resolution whose
  position changes is written, one request each; a refused write leaves the order the hub then holds, which the page
  reads and shows, and says so.
  "Archive" and "Restore" stand in the row's menu; nothing is deleted.
  At the live bound (50 own types, 20 resolutions) the page says so instead of offering a new one.
  A member reads the pages and is told that only an admin changes them.
- **The writes.**
  The hub's row first, then the sealed name (`type.profile`, `resolution.profile`) through the reader's client, as the
  agent tool writes them: a new object takes an ID the client chose once, so a save repeated after a lost answer is the
  same object; a name that could not be stored leaves the row stored, the dialog says so and "Save" stores the name
  alone.
  A rename reads the name's newest event first and is refused while it is locked.
- **The reads.**
  The hub's rows (`GET /v1/orgs/{org}/issue-types?archived=true`, `GET /v1/orgs/{org}/resolutions?archived=true`) and
  every name of the kind (`GET /v1/scopes/{scope}/events`, to the start) at every visit and after every write; a failed
  read is said by the calm read state with "Reload", a failed re-read above the rows of the earlier read, which stay.
  The read of the issue types also fills the store's own types, so every type icon of the client follows a change at
  once.
- **Focus and announcements.**
  What an action did is said in a line above the lists, politely, or as an alert when it failed; when the row whose menu
  was used leaves the list (an archive on the landing page) or moves, and the focus fell to the page's body, that line
  takes the focus; a focus the person moved elsewhere is never taken.
  A row's menu of these pages opens above its button where below it it would end under the phone's bottom navigation,
  the viewport's lower edge or the lower edge of the scroll frame that clips it, and only where above it, 8 px from
  the button, it stays inside that frame (`opensUp` of `ui/calm/ActionGroup.tsx`), so no entry is covered or clipped.
  It is an opt-in of the shared menu (`flipUp` of `ActionGroup` and `RowMenu`) that these rows, those of a topic's
  settings and the rows of the pull requests (`PullRow`, #3485) set; every other menu of the client opens below as
  before, also while the switch is off.
- **The switch** (invariants 10 and 11).
  Off, and on a hub from before it, the four routes are the not-found page, the two navigation entries do not render and
  nothing of them is read.
  A reader whose verified log gives no right on the organization's scope sees no entry and, at the address, that the
  configuration is open to members only; nothing is read.

### 12.1e The settings of a topic (WM-19b; [ADR-906](../adr/906-work-management.md) §§1, 2, 10)

The view "Settings" of a topic's shell, `/o/:org/topics/:topic/settings`, the last of its views (`order` 90), with
the full list of the topic's types `/o/:org/topics/:topic/settings/types`, a route of the feature `work_management`
that the shell frames like a view.
The parts are `web/src/ui/screens/topic-settings/` and their reads and writes `web/src/core/work/topic-settings.ts`.

- **What it shows.**
  The workflow the topic uses: the built-in one in a sentence, or an own one by its sealed name with the hub's numbers
  of its live statuses and transitions.
  The key: the prefix with which the tasks of the topic are named once the numbers are started (`PAY-1`), the former
  prefixes that still lead to them, "no prefix yet", or that the prefix cannot be read in this browser; and whether the
  numbers of the keys are started, with the time.
  The key is the newest `topic.key` body in its contract, as the agent tool (`taskkeys.topic_keys`, `taskkeys.fits`)
  and the sidebar read it: a newer body out of form is passed over.
  An event this browser cannot open after the last one in form makes the prefix unreadable here and in the agent tool;
  the sidebar takes only events it could check and so still shows the older prefix (its rule, older than WM-19b).
  The workflow without a readable name is said in a sentence of its own (a name that cannot be opened here, or none).
  The types the topic offers: its own list in its order, a hidden entry marked "Hidden" and an archived own type
  "Archived", or, for a topic without a list of its own, the five built-in types and every live own type, said in a
  sentence; a list whose offered entries are all own types archived since is said to offer like no list, as the hub
  takes it; the first ten with "Show all {n}" to the full list, which shows every entry with a search over the names
  (calm pages C3, C4).
- **What an admin does.**
  "Set a prefix" / "Change the prefix" opens the one dialog (`Sheet`) with the prefix field: a capital letter, then up to
  nine capital letters or digits, typed in any case and stored in capitals; a prefix another topic holds now or held
  before is refused in words (a key would lead to two topics), as the agent tool refuses it.
  A type's row menu offers "Hide" or "Offer", "Move up" and "Move down"; "Add a type" opens a dialog with the types the
  list does not name yet (the built-in ones and the live own ones), added at the end, offered.
  Each change stores the whole list (`PUT /v1/orgs/{org}/topics/{topic}/types`, every stored entry named), built from
  the list the hub holds right before the write: the list is read again - for a topic without a list also the
  organization's issue types, whose live own types the first list starts from (the default one) -, the action is
  applied by its type, never by a place of the page's earlier read, and it is refused in words ("changed meanwhile")
  when the type is no longer in the list or the action no longer applies.
  A topic keeps its first list for good, so before the first change both pages warn an admin of it, never behind the i symbol (C15).
  The hub keeps no version of the list, so a write landing between that read and the page's write is still lost; only
  a version on the hub route closes that window (a hub follow-up).
  A type is not hidden when no offered entry the hub counts would remain: a built-in type or a live own type.
  The change of the workflow and the start of the numbers are not offered and stay the agent tool's: the change of the
  workflow moves no task in its request since #2190 (hub-call inventory `V-PR2190-b`, which replaced `V-PR2182`, until
  a run of CI measures it within its maximum) and is offered by the later work package WM-19c; the start of the numbers is
  over its maximum (`V-PR2182-b`) until its repair.
  A member reads the view and is told that only an admin changes a topic's settings.
- **The writes.**
  The prefix is the sealed `topic.key` of the topic (`{key, former_keys}`) through the reader's client: the topic's newest
  key is read first and taken as above (the newest body in form), the old prefix becomes the newest former one (at most ten kept), and a key this browser cannot open
  is refused in words of its own, never replaced.
- **The reads.**
  The topic's work state (`GET /v1/orgs/{org}/topics/{topic}/work`), the facts of its workflow
  (`GET /v1/orgs/{org}/workflows/{workflow}`), its list (`GET /v1/orgs/{org}/topics/{topic}/types`) and the
  organization's issue types, with every name of the workflows, the own types and the topics' keys read to the start, at
  every visit and after every write, and the list (without a list also the issue types) once more right before each
  change of the list; a failed read is said by the calm read state with "Reload", a failed re-read above
  the settings of the earlier read, which stay.
- **Focus and announcements.**
  As on the pages of §12.1c: what an action did is said in a line above the lists, which takes the focus only where the
  focus fell to the page's body until the read after the action answered (a move, a refusal of a move, and the add of
  the last type there was to add, after which "Add a type" goes); the actions computed from the rows wait from the read
  before the write until that read; the rows' menus open above where below they would be covered (`flipUp`).
- **The switch** (invariants 10 and 11).
  Off, and on a hub from before it, the view is not offered, its address and the full list are the not-found page and
  nothing of them is read; a reader whose verified log gives no right on the organization's scope is told that the
  configuration is open to members only, and nothing is read.

### 12.1f The boards of a topic in its settings (WM-19d; [ADR-906](../adr/906-work-management.md) §§3, 4, 10)

The section "Boards" of the view "Settings" of a topic (§12.1e), below its types, with no address of its own.
Its part is `web/src/ui/screens/topic-settings/BoardsSection.tsx` and its reads and writes `web/src/core/work/boards.ts`, which also holds the form of a board and of its sealed profile for every part of the web client that reads a board.

- **What it shows.**
  The topic's live boards in the hub's order, each by its name with its mode, the unit it counts in and its swimlanes.
  While the topic has no live board of its own it shows the computed default board, named "Default board" by the client, with the sentence that the topic has no board of its own yet (what the default board is stands behind the (i) of "Boards"); otherwise the hub's numbers of live and archived boards.
  A board's name is the newest `board.profile` body in its contract; a board whose name cannot be opened here and one without a profile are each said in words of their own.
  A status is named by its category in the client's words for a default status, else by the sealed name of its workflow.
  The section counts nothing of its own: no tasks per column, no figure the hub does not answer.
- **What an admin does.**
  "Add a board" (while the topic has fewer than ten live boards) opens a dialog with the name, the mode (Scrum or Kanban), the swimlanes (none, by assignee, by epic, by urgency) and the unit (points, time, tasks).
  The new board starts with one column per status the topic's boards show, the first ten, and takes an ID the client chose once, so a save repeated after a lost answer is the same board.
  A board's row menu offers "Name and mode", "Columns" and "Quick filters".
  "Columns" edits the live columns in their order - name, limit (empty or 1 to 9999), up, down, remove - adds a column (at most ten live) and sets the column each live status stands in, or none.
  A removed column is archived and stays named in the body, as the hub requires; it is never restored.
  "Quick filters" edits at most ten filters, each a name, a query of the query language and "Pinned"; a query the client's parser cannot read is said with its place, and one with an order is refused, because the board takes none.
  Column names and quick filters are kept with the board's name, so a board without a profile is named first, and a board whose profile cannot be opened here keeps its name, column names and filters unchanged.
  Not offered, and said in the section: the archive and restore of a board and the change of a Scrum board to Kanban, which settles its planned sprints inside the request (hub-call inventory `V31`, `V40`); they stay the agent tool's (`board archive`, `board unarchive`, `board save --mode`).
  The change of a Kanban board to Scrum is offered.
- **The writes.**
  A new board is named first: its sealed `board.profile` (`{name, columns, quick_filters}`) goes before its row (`PUT /v1/orgs/{org}/boards/{board}` with `expected_version` 0), so no reader ever sees the stored board without its name; a reader sees nothing of the board until its row is stored, and a name whose row never comes names no board anyone is shown.
  A repeat after a lost answer sends the same board under the same ID; the hub's `409 version_conflict` then means the first `PUT` arrived (no other writer knows the ID), and the name is not sealed twice.
  When the settings of that repeat differ from those of an unanswered `PUT`, the hub may hold the board with the earlier ones, which version 0 cannot change: the dialog says that the board is stored and may not hold the settings chosen now, with "Reload", never that it is added.
  Every other write is the hub's row first (the whole configuration with every stored column), then the sealed profile over the newest profile read first, as the agent tool's `board save` writes them.
  A change sends the version the section read (`expected_version`); the hub raises a board's version with every change of its row, its columns, their limits and its map (also by another writer, by a status that goes and by the board's archive).
  The hub refuses a stale version with `409 version_conflict`, and a write at an archived board's own version with `409 conflict` (`archived`), said in words of its own.
  The dialog says calmly that nothing was saved, with "Reload", which closes it and reads the section again; nothing is overwritten.
  A change repeated after its first `PUT` got no answer is refused for its version as well; the dialog then says that the earlier save may have arrived or the board was changed meanwhile, with "Reload", never that nothing was saved.
  When the columns are stored and their names fail, the line says that the columns are saved and their names are not, and the dialog closes, so no later save of it sends the version it read before.
  When the settings of "Name and mode" are stored and the name fails, the dialog says that the settings are saved and the name is not and keeps the typed name: it holds the board as the hub answered it, so saving again writes only the name, and a later change of the settings is sent at the version the hub answered.
  Closed then, the dialog reads the section again; a name refused there as not readable in this browser is said with the settings saved as well.
  A save that sends nothing while an earlier change of the dialog got no answer says that the earlier save may have arrived, with "Reload", never that the board is saved.
  "Name and mode" closed with "Cancel" after a `PUT` whose answer was lost reads the section again as well, so the list never shows a board the hub may no longer hold.
  A name, column names and quick filters are written over the newest profile read at the save: a name or quick filters the newest profile already holds are not sealed again, so a write whose answer was lost is sealed once.
  Only the column names and quick filters changed in the dialog replace the newest ones, so another writer's since the dialog opened stay; quick filters of both that would pass ten are refused as a board changed meanwhile.
  A save of the columns that changed no column name neither reads nor seals the profile.
  "Name and mode" and the quick filters close without a notice when there is nothing to write; the columns' dialog sends its `PUT` with every save and says the columns saved.
  The column names and quick filters a dialog offers follow the profile as it opened, the same its save writes over.
  The name of "Name and mode" counts as changed only against the name the dialog opened with, so a name another writer gave the board since stays when the field was kept.
  Its notice names the board as the hub holds it: the typed name only when the dialog sealed it or found it sealed, else the newest name read at the notice, never a typed name the save did not seal.
  A name is counted in characters (code points), as the contract of `board.profile` counts them.
  While a save of "Name and mode" runs, its name, mode, swimlanes and unit take no change.
- **The reads.**
  The topic's boards (`GET /v1/orgs/{org}/topics/{topic}/boards`, one request) and every `board.profile` of the organization read to the start, at every visit once the view's own read answered and after every write, with a read of their own: a failed read is said in the section with "Reload" and the rest of the view stays; nothing is read after the view is left.
- **The switch** (invariants 10 and 11).
  The section is part of the view of §12.1e: with `work_management` off (`src/agent_hub/features.json`) it is not offered and nothing of it is read; a reader without the organization's scope reads nothing (invariant 16).

### 12.1g The automation rules (WM-15a; [ADR-906](../adr/906-work-management.md) §§8, 10)

The organization's page "Automation" `/o/:org/settings/automation` of the category "Organization" (after the issue
types and the resolutions) with its full list `/o/:org/settings/automation/all`, the page of one rule
`/o/:org/settings/automation/rules/:rule` with the full list of its runs `/o/:org/settings/automation/rules/:rule/runs`,
and a topic's view "Automation" `/o/:org/topics/:topic/automation` (`order` 80, before the settings) with its full list
`/o/:org/topics/:topic/automation/all`, routes of the feature `work_management`.
The parts are `web/src/ui/screens/automation/`, their reads and writes `web/src/core/work/automation.ts`, and the text of
a condition `web/src/core/work/rule-text.ts`.

- **What the lists show.**
  The organization's page shows how many rules are switched on and off and the newest ten that are not archived, in
  the hub's order and all it reads; with more than ten a line says so.
  The full list shows the switched-on ones first, each newest first as the hub sends them.
  A topic's view shows the newest ten of the topic's rules and those of the whole organization, which act on its
  tasks too, with the same line when there are more.
  The two figures are those of the live state; the archived rules are reached through the full list.
  The figures are the hub's answer for the list's scope, and whether the organization reached a bound and which one
  the hub's answer for the whole organization, also on a topic's view (`figures`, `full`, `full_reason`, #2323); where
  the hub names none, no figure and no bound is shown, and the page counts nothing itself.
  An admin of a full organization is offered no "New rule" and is told in one sentence why: at the bound of the rules
  that are not archived, to archive one to add another; at the bound of all stored rules, the archived ones included,
  that no new rule can be added; from a hub of before the reason, that no new rule can be added now; an empty list then
  names no "New rule".
  "New rule" waits while the list is read again (after a save the list shown is the one before it, which may have had
  room for the rule just saved); a catalog that answers once a new rule is no longer permitted - the organization is
  full, the reader lost the right - opens nothing, and a dialog not submitted yet closes then, while a submitted one
  stays, so a creation that may be stored is recovered as below.
  A catalog that could not be read is said by the calm read state with its reason and "Reload", which reads it again,
  and a catalog without a ready rule in one line; both go with the next read of the catalog, so no failure stays once a
  read opened the dialog.
  A row is the rule's sealed name (`rule.profile`), "Rule without a name" or "Name not readable here", as the link to the
  rule's page, with what it applies to and its state.
  The way to the full list, which also lists the archived rules, page by page while scrolling, with a search over the
  names, is the shared overview's "Show all {n}" (§12.3c) with the hub's number of the scope's live rules
  (`figures.live`) when it is more than ten; with ten or fewer it is "All rules, the archived ones too".
  A hub of before that number gets "Show all rules, the archived ones too" without a number when the list holds more
  than ten; the page counts no total of its own and never adds the hub's figures up.
- **What the rule's page shows.**
  The rule's name and description: a description of one line of at most 160 characters as it is, a longer one or one of
  several lines as its first 160 characters on one line with "…" and "Show the whole description" below it, closed until
  it is asked for (C2: up to 2,000 characters in as many lines keep the page short); what it applies to (the whole organization or a topic by its name), its state, its
  trigger, its condition and its actions, each in whole sentences (`words.ts`): a person by the name the directory gives,
  a topic, a status or a resolution by its sealed name, and a name not known here in words of its own, never an ID; a
  number and a day an action sets as the reader's language writes them (`Intl`, the day as the UTC day it is), and an
  estimate in its hours, minutes and seconds that are not zero ("1 h 1 min 1 s", "0 min" for none).
  The condition is the actor ("only when a person caused the change", "no person", or one person) and the query the task
  must match, written as text of the query language (`conditionText`), an ID by its name or "(not known here)"; the text
  is shown, never sent.
  Each sentence of the condition of at most 160 characters is shown as it is, a longer one as its first 160 characters
  with "…" and "Show the whole condition" below, closed until it is asked for (C2: a query of up to 50 clauses of up to
  100 values each, a topic by its name, can pass 10,000 characters).
  Who saved the rule last, with the version and the time: the rule acts with that person's rights.
  The runs on the tasks of one workgroup the reader reads (a choice when there are several, kept in the address as
  `workgroup`): the first five, newest first, as many as the task page shows (`RUNS_SHOWN`; with ten, two lines each,
  the page of a rule with a long description was 1,704 px of the desktop's 1,385, C2), each with its task (its key and
  title where the store holds them, else "Task", as the link to the task), its outcome in words, its step in a chain of
  rules and its time, and the way to the full list, read page by page: the shared overview's "Show all {n}" (§12.3c)
  with the hub's total of the rule's runs in that workgroup (`total`, #2407) when it is more than five, "Show all, more
  than 10,000" when the hub counted past its bound, and from a hub of before that total "Show all runs on the tasks of
  this workgroup" without a number when there are more than five; the page counts no total of its own, and a total out
  of the contract's range is a failed read.
- **What an admin does.**
  "New rule" reads the catalog's ready rules and opens the one dialog (`Sheet`): a choice of the ready rules, each with
  its name and a sentence of what it does, the rule's name (the ready rule's name until the person types one), an
  optional description and "Switch the rule on at once"; on the organization's page the rule is the whole
  organization's, on a topic's view the topic's.
  The rule is stored first under an ID the client chose once, then its name (the sealed `rule.profile`,
  `{name, description?}`): the dialog reads that ID first (`GET /v1/orgs/{org}/rules/{rule}`) and stores the rule
  (`PUT /v1/orgs/{org}/rules/{rule}`) only when the organization holds none of it, so a save repeated after a lost answer
  never replaces the rule its first save stored; a rule stored whose name failed stays stored, the dialog says so and
  "Save rule" sends the name again, and closing it reads the page again.
  A creation without an answer (anything but a refusal of the hub) holds the submission: the ready rule, the switch, the
  name and the description are locked, the dialog says that it is not known whether the rule was stored, and offers
  "Try again" and "Cancel" only.
  "Try again" recovers exactly that submission: the rule found under the ID is named and announced only when it is
  exactly the rule submitted (scope, trigger, condition, actions and switched as submitted); one another admin changed
  or archived since is said as such with "Open the rule", nothing more is written (no name), and "Close" reads the page
  again.
  A name sent again after it failed reads the stored rule again first (`GET /v1/orgs/{org}/rules/{rule}`, never a
  `PUT`) and is written only while that rule is exactly the one its creation stored; one changed or archived since is
  said the same way and gets no name.
  A name has 1 to 100 code points on one line and a description at most 2,000, as the contract counts them.
  On the rule's page the actions are the shared action group (C13): its menu "More actions of the rule" with "Name and
  description", and "Archive" in its destructive group; no action stands beside the menu.
  "Name and description" changes the sealed profile (a newest event this browser cannot open is refused in words, never
  replaced); "Archive" asks first and archives (`POST …/archive`); an archived rule is read only.
  An archive the hub confirmed - its answer to the archive - holds also when the read after it fails: the page shows the
  rule archived and offers no action, and the focus goes to the notice of the archive, since the menu it came from is
  gone.
  The page offers no switch and writes no stored rule whole: the hub's `PUT` replaces a rule whole without a version, so
  a switch could undo a save another admin or the agent tool made since the page read the rule.
  Switching a rule off and on comes with the version of a rule (#2277, `POST …/rules/{rule}/switch` with the version) in a pull request of its
  own; until then the agent tool switches a rule, and the page says so.
  What a rule does is not changed here yet: the editor of a trigger, a condition and actions follows in WM-15c, and until
  then the agent tool changes it.
  A member reads every page and is told that only an admin adds, changes and archives rules.
- **The reads.**
  The rules (`GET /v1/orgs/{org}/rules`, with `topic` on a topic's view, with `archived=true` page by page on a full
  list), one rule (`GET /v1/orgs/{org}/rules/{rule}`), the catalog when "New rule" is chosen
  (`GET /v1/orgs/{org}/rule-catalog`) and the runs (`GET …/rules/{rule}/runs?workgroup=`), with the names of the rules
  read to the start, at every visit and after every write; a failed read is said by the calm read state with "Reload",
  a failed re-read and a failed further page above what the earlier read showed (`ReadState`, `StaleFailure`), and the
  focus goes to the page's heading when "Reload" makes a failure go.
  Every read of a page starts at once, side by side (§12.2a): the rule's page starts the rule, the names it shows and the
  runs of the chosen workgroup together, never the runs after the rule.
  A rename and an archive are writes of the rule's page: the rule, its names and the runs of the chosen workgroup are read
  again; the runs read before stay shown meanwhile and above a failed re-read, never for another workgroup.
  Every name a page shows is read beside the page's read, at every visit and after every write (§12.2a): the topics' on
  the lists (`readTopics`); on the rule's page the topics', the key prefixes, the workflows' statuses and own types', the
  resolutions' (`readWorkNames`, `readResolutionNames`) and the members' and workgroups' (`PROFILE_KINDS`); the members'
  and workgroups' and the key prefixes of the runs' tasks on the full list of runs (`readTopicKeys`); never once per
  sign-in, and only for a reader of the organization's scope.
  A failed name read is said above the page with "Reload", which keeps what it shows with the words for a name not known
  here; the full list of runs says a failed read of the rule the same way, keeping the runs it read on their own.
  Every read is checked against the request it answers: a later page of rules or runs that answers after the list was
  read again, or after another workgroup was chosen, is dropped, and coming back to a workgroup reads its runs afresh.
  A full list reads the live and the archived rules side by side, two answers of the hub: it shows one row per rule, the
  archived one where both name a rule archived between them, and when the hub's figures of the two answers differ - a
  rule changed its state between them, so neither may name it - it reads both once more, never more than once.
  When the figures of that second pair differ again, the list is not shown as complete: the calm read state says that
  the rules changed while they were read, so the list could not be read in one consistent state, with "Reload" (above
  an earlier list, which stays, that the rules changed while they were read again and the list shows the last
  consistent state); against a hub that names no figures such a change cannot be seen.
- **Focus and announcements.**
  As on the pages of §12.1c: what an action did is said in a line above the facts, which takes the focus only where the
  focus fell to the page's body until the read after the action answered; every action of the rule, its name too, waits
  from a write until that read, and an open dialog closes when the rule is held or no longer editable.
  The notice of a new rule takes the focus the same way, since the read after the save removes "New rule" when the
  organization is full then; a control that goes while it has the focus - "New rule", the rule's actions, the choice
  of the workgroup - hands it on to the page's heading, after a notice that takes it for its action.
- **The switch** (invariants 10 and 11).
  Off, and on a hub from before it, no page or view is offered, their addresses are the not-found page and nothing of
  them is read; a reader whose verified log gives no right on the organization's scope is told that the configuration
  is open to members only, and nothing is read - also not the runs of a workgroup such a reader reads through a support
  release, and no workgroup is offered.
  A reader who loses the scope after a read is told the same and keeps nothing of it: no row, no further page, no run
  and no sealed name in a heading; a submitted "New rule" dialog stays as it was submitted, nothing in it can be
  changed, and it sends no further request - no creation, no read of the stored rule, no name - while the reader lacks
  the scope or the admin right.
  The access is checked as each request of a save is sent, an event after its sealing, also in the dialog of a rule's
  name: a request already on its way cannot be recalled, and the hub refuses what the reader may no longer do.

### 12.1h The status board of a topic (WM-20; [ADR-906](../adr/906-work-management.md) §§3, 10)

Everything of this section exists only while the hub has the feature `work_management` on (`src/agent_hub/features.json`); off, and on a hub from before it, its routes are the not-found page, the view is not in the topic's navigation, the overview's third mode keeps its label "Board", and nothing of it is read.
The board is the hub's (`core/work/board.ts`): the client counts nothing of its own, and every figure the page shows is an answer of the hub.

- **The board.**
  `/o/:org/topics/:topic/board` is the view `board` of a topic's shell (§12.1a, the first view after the summary).
  It reads `GET /v1/orgs/{org}/topics/{topic}/boards` and the view of the chosen board, `GET /v1/orgs/{org}/boards/{board}/view`, at every visit with the reader's zone in `tz` (read again for the UTC day once the hub refused the zone).
  With several boards a choice names them (`?board=`, else the hub's first); the name of a board and of its columns is its sealed `board.profile`, else "Board" for the computed default board, "Unnamed board" for another one, and a column without a name is named by its statuses (invariant 16).
  The summary shows the hub's figures: the tasks, by category, and the estimate in the board's unit (story points or remaining time; a board that counts tasks shows no second figure).
  A Scrum board says whether it has an active sprint; its sprint choice, its sprint health and the link to the backlog are those of §12.1j (WM-21).
- **The columns.**
  Each column shows its name, the hub's count for the reader, its WIP limit ("Limit {n}") and, when the hub marks it, "Over its limit of {n}"; the hub's count of all tasks of the column is never shown, so no reader learns of tasks they cannot read.
  A column shows its first ten cards by rank, each with its key and title as the link to the task and the ticket parts of §5.1a; with more, "Show all {n}" leads to the column's full list.
  From `md` the columns stand side by side, as wide as each other, without scrolling sideways; on a phone one column at a time, chosen with the column switch.
- **Swimlanes.**
  A board with a swimlane (person, epic or urgency) shows the heads of its columns and its first ten lanes, each with its name and the hub's count, closed by default (C6) and opened on request with its own columns, read with `lane=`.
  The lane of the cards without a value is named "Nobody", "No epic" or "No urgency".
  A lane of a person is named by the person's name, of an urgency by its name, and of an epic by the epic's key and title.
  Where the store does not hold the epic's row, it is read with `GET /v1/tasks/{task}` once per sign-in and epic, shared with the epic badge of a card (`ui/work/useEpic.ts`), and a failed read is not repeated: the lane then reads "An epic you cannot open" and names nothing of it (invariant 2).
  A lane's count reads "1 card" or "{n} cards".
  "Show all {n} lanes" leads to the list of the lanes; `?lane=` shows one lane as the board, with "Show every lane".
- **Quick filters.**
  The board's pinned quick filters stand as switches, the others behind "More filters ({n})"; the ones switched on are kept in `?qf=`.
  They are one query - each in parentheses, joined by `AND` -, resolved and split by the query module of §5.1a (WM-11), and only its hub part goes with every read of the board as `query`.
  A filter whose query has a part only the browser could evaluate, an order or a problem is not applied, because the board's figures are the hub's: the board and both of its lists say so, and read without it.
  A switch that is on stays pressed while its query is not applied, since it is the choice of the address and a press switches it off; it is drawn with a dashed line and described by that notice.
  An address with `?qf=` reads nothing of the board or of its lists until the board's profile is read, so no part is read without the filters first; a list whose query changes starts again from its first page.
  The quick filters are edited on the configuration of a board (WM-19); this page links no configuration while that page does not exist.
- **Moving a card** (a writer of the task's workgroup).
  The shared drag and drop of §12.3a with the columns as its places: the handle, by pointer, touch and keyboard, or "Move to …" moves a card to another column, the arrows "Move up" and "Move down" move it in its column.
  A move to another column is one `PUT /v1/tasks/{task}/fields`: the column's first status in its order that a move of the task leads to (`GET /v1/tasks/{task}/transitions`), else the column's first status, which the hub judges, with the card's place before the column's first card (`rank`).
  A move in its column is `POST /v1/tasks/rank` before or after its neighbour.
  "Move down" of the last card shown in a column with more cards stays off and says why ("the cards below it are on the full list of the column"): the hub places a card only before or after a task the request names, and the board knows only the cards it shows.
  The card waits at its drop place with the pending mark, and the counts stay the hub's, until the hub answered; then every part of the board shown is read again, or the card stands at its old place with the refusal in words.
  Each open lane moves its cards on its own, so two moves in two lanes may run side by side; a part of the board takes only its newest read, so the figures at the end are those of a read after the last answer.
  The focus stays on the control the move came from: on a phone the column switch follows the card to the column it waits in and stays there, and after a refusal it shows the card's old column.
  A card holds its handle, its link, the arrows and "Move to …" (three dots, named by the shared menu) in one line where the column is wide enough, else the controls stand below the link, so ten cards of a column keep the desktop page within the height of a calm page (C2).
- **The hub's routes and their maximum** ([ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md), [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md)).
  The page reads `GET /v1/orgs/{org}/topics/{topic}/boards` (partly measured, P-PR2817), `GET …/boards/{board}/view` (violation V21), `GET …/columns/{column}/cards` and `GET …/lanes` (violation V32) and `GET /v1/tasks/{task}/transitions` (partly measured, P-PR2900).
  It reads the sealed names through `GET /v1/scopes/{scope}/events` with `kinds=board.profile` (not measured: the route is open in the hub-call inventory, and its measurement M-PR2241 holds only the reads of `rule.profile`) and an epic of a lane through `GET /v1/tasks/{task}` (violation V60).
  A quick filter that names a task by its key has the key resolved by the query module through `GET /v1/orgs/{org}/topics/{topic}/keys/{number}` (partly measured, P-PR2900), on the board and on both of its lists.
  It writes with `PUT /v1/tasks/{task}/fields` (violation V39) and `POST /v1/tasks/rank` (partly measured, P-PR2817).
  It never reads one board alone (`GET /v1/orgs/{org}/boards/{board}`).
- **The full list of a column** `/o/:org/topics/:topic/board/columns/:column` (list id `topic.board.cards`, the sub-page shell): every card of the column in the hub's order, of the board, the lane and the quick filters of the address, read in pages of 50 (`GET …/columns/{column}/cards`) while scrolling, with a search over key and title.
- **The list of the lanes** `/o/:org/topics/:topic/board/lanes` (list id `topic.board.lanes`, the sub-page shell): every lane of the board's swimlane in the hub's order with its count, read in pages of 50 (`GET …/lanes`), each leading to its lane on the board.
- **The situation board.**
  While the feature is on, the third mode of the task overview (§5.1a) is named "Situation board" ("Situationsboard"), so that "Board" names one thing; its mode and its code in saved views stay `board`.

### 12.1i The rules on the task page (WM-15b; [ADR-906](../adr/906-work-management.md) §§8, 10)

The section "Automation" of the detail column of the task page (`DETAIL_SECTIONS`, after the dates), the full list of the runs on a task `/o/:org/t/:task/rule-runs`, a route of the feature `work_management`, and the rule of a change a rule made in the tab "History".
The parts are `web/src/ui/screens/task/work/AutomationField.tsx` and `RuleRunsScreen.tsx`, their reads and the answer `web/src/core/work/task-automation.ts`.

- **What the section shows.**
  The newest offer of a rule to start an agent on the task (`GET /v1/tasks/{task}/offers?limit=1`): an open offer is always the newest, since a rule makes an offer only while none is open.
  An open offer names its rule by its sealed name and whom it was made to: one person, or whoever may write the task when it was made to nobody.
  A taken or dismissed offer is one line with the person who answered it, a lapsed one says that its person may no longer write the task; each with its time.
  The newest five runs of every rule on the task (`GET /v1/tasks/{task}/rule-runs?limit=5`), newest first, each with its rule by name as the link to the rule's page (§12.1g), its outcome in words, its step in a chain of rules and its time.
  "Show all runs on this task" leads to the full list when the hub names a further page; the hub names no total of a task's runs, so the link carries no number and no page counts one.
  Without any run the section says that no rule has run on the task yet.
  The earlier, answered offers of a task are not shown; the agent tool lists them (`task offers`).
- **What a person does.**
  The person an open offer was made to - for an offer made to nobody, whoever may write the task - gets "Start an agent" and "Dismiss"; everybody else reads the offer only, and the hub judges every answer again.
  "Start an agent" opens the start form of the task page's "Start agent", its prompt preset with the task's title and description and editable; "Start agent" starts the agent first and answers the offer `taken` only after that (`POST /v1/tasks/{task}/offers/{offer}/answer`), so no offer reads as taken without an agent started there.
  The page reads the offer and the task (`GET /v1/tasks/{task}/offers?limit=1`, `GET /v1/tasks/{task}`) when "Start agent" is chosen and again after the device step, right before the prompt goes: an offer that is no longer open or no longer this reader's, or a task on which the hub no longer offers `start_agent`, sends nothing, closes the form and says that the offer or the task changed meanwhile.
  The hub offers `start_agent` only while the task has no main session, so an agent started by another tab, another person or an earlier start before that last read gets no prompt from the form; the form also closes as soon as a read of the section shows the offer no longer open or the start no longer offered.
  Between the last read and `POST /v1/tasks/{task}/prompts` a window of that one read remains: the prompts route has no condition that refuses a first prompt once a main session exists (its `running_only` is the reverse), so a start in that window reaches the new agent as a follow-up prompt.
  `GET /v1/tasks/{task}` is the open violation V60 of the hub-call inventory, the call the task page already makes when it opens and after every start; the check adds no route and raises no limit.
  A check that cannot be read sends nothing and keeps the form, with the reason in words.
  A start the hub refused, or one that failed before its request went out, leaves the offer open and the form as it was, with the reason in words.
  A start whose answer was lost (no answer, a `5xx`, an answer out of form: `answerInDoubt`) is never said as failed and never sent again from the form: the section says that the agent may have been started and reads the task and itself again.
  An answer that fails after the start offers "Answer as taken again" and never a second start; an answer the hub took offers no answer again while the section's read of the offer is still on its way.
  Where the task's main session was created after the offer (the hub's `main_session_id` and that session's `created_at`), the person gets "Answer as taken" and "Dismiss" with the sentence that an agent was started on the task after the offer, also after a reload.
  Where the hub does not offer `start_agent` on the task otherwise, only "Dismiss" is offered and the section says that no agent can be started on the task now.
  "Dismiss" answers `dismissed` at once, without a confirmation: the offer is the rule's suggestion, and nothing on the task changes with it.
  A refusal is said in words - answered or lapsed meanwhile, not this reader's to answer, no longer there, or the reason of a failure - and the section is read again, since the offer changed meanwhile; an offer answered or lapsed meanwhile is read again first, and the refusal says what it now shows.
- **The reads.**
  The offer and the runs are read side by side at every visit, after every answer, with every live change of the task's row, on every notification of the reader about the task's automation (`task.agent_offer`, `automation.notice`), after every reconnect or resync of the live channel, when the page is visible again and every minute while it is visible.
  These reads use the glance's hook and interval (`useFreshReload`, `GLANCE_REFRESH_MS`) with `focus`, which the glance does not pass: the section also reads when the window gets the focus again while the page is visible.
  An offer or a run changes no field of the task's row, and a rule acts after the change that triggered it, so the row's live frame alone would not bring them.
  The person an offer or a rule's notice is made to sees it at once through the notification (while that person keeps its preference on), every other reader within a minute or on coming back.
  At most one read runs per task; what changes meanwhile asks for one more read, started when it answers.
  What was read stays while it is read again; a failed read is said with its reason and "Read again" above it, never as nothing there.
  The names of the rules are read to the start (`rule.profile`) once the section or the full list shows a rule; a failed read of them is said once, and the rules then read "Rule without a name".
  The full list reads the runs in pages of 200 while scrolling, with a search over the rules' names and the outcomes; a failed first page is said instead of the list, a failed further page above it, each with "Try again".
- **The history.**
  A change a rule made is the hub's own audit row, which names the rule and its run (`detail.rule_id`, `detail.run_id`): while the switch is on, the tab "History" names that rule by its sealed name as the one who made the change, and "A rule" where the name cannot be read here.
  Off, and on a hub from before it, such a change reads "The platform" as before, and no name is read.
- **Focus and announcements.**
  What an answer did is said in a live region of the offer; the focus goes from the form to the field of the prompt, back to "Start an agent" on "Cancel", and to the section where an answer removes the buttons, never to the page's body.
- **The switch** (invariants 10 and 11).
  Off, and on a hub from before it, the section is not shown, the address of the full list is the not-found page and nothing of them is read.
  Only the people of the task's workgroup read the section: a support person and a reader outside the organization get no section and no read (invariant 16).

### 12.1j The backlog and the sprints of a topic (WM-21; [ADR-906](../adr/906-work-management.md) §§4, 10)

Everything of this section exists only while the hub has the feature `work_management` on (`src/agent_hub/features.json`); off, and on a hub from before it, its routes are the not-found page, the view is not in the topic's navigation, the task page shows no sprint and "Create" asks for none, and nothing of it is read.
The backlog and the sprints are the hub's (`core/work/sprints.ts`, [03-api.md](03-api.md) §4.6.14): the client counts nothing of its own, and every figure the page shows is an answer of the hub.

- **The backlog.**
  `/o/:org/topics/:topic/backlog` is the view `backlog` of a topic's shell (§12.1a), after the board.
  It reads the topic's boards as the board does (§12.1h, `?board=`, the same choice) and `GET /v1/orgs/{org}/boards/{board}/backlog` at every visit, and again after each write.
  A stored Scrum board shows the sprints that take tasks - the active one first, then the planned ones by number -, each with its name (its sealed `sprint.profile`, else "Sprint {n}"), its state, its days, the hub's count and estimate in the board's unit and its goal, and its first three tasks by rank; then the backlog proper with its first ten.
  The first sprint stands open (the active one, else the first planned one); of the further sprints the page shows one at a time, chosen in "Further sprints ({n})" (the first of them by default), closed until opened or until a task is moved into it (C6).
  A task is one line where the page is wide enough (on a phone its ticket parts and controls share a second line), and a sprint's name, state, days, figures, goal, acts and "Show all" share its heading line, so the fullest backlog - twenty open sprints, a full sprint, ten tasks of the backlog proper - stays within C2.
  Every other board (Kanban, or the computed default board) shows the hub's tasks not yet begun and says that sprints belong to a Scrum board.
  With more tasks, "Show all {n}" leads to the full list of the part.
- **Planning** (a person of the organization, admin or member, as the hub's `org:member` of the sprint routes checks it; D-906-2).
  "Create sprint" asks for a name (at most 60 characters) and a goal (at most 1000, only with a name), both optional: the hub numbers the sprint with `PUT /v1/orgs/{org}/sprints/{sprint}` (an ID of the client), and the name and goal are sealed as `sprint.profile` in the organization's events; with 20 open sprints, the hub's bound, it stays off and says why.
  "Start sprint" asks for its first and last day (today and 13 days later by default, at most 366 days) while the board has no active sprint, else it stays off and says why (`POST …/sprints/{sprint}/start`); the days are UTC days, as the hub keeps them, so "today" is the UTC day, and the (i) of the first day says so.
  "Complete sprint" asks where its open tasks go - a planned sprint or the backlog - and says how many the hub moved (`POST …/complete`).
  "Archive" of a planned sprint moves its tasks to the backlog (`POST …/archive`); nothing is deleted (E-66).
  An archive the hub answers unchanged (repeated after a lost answer, or another person archived first) says that the sprint is archived and its tasks are in the backlog, without a count; every failure that is no refusal of the hub (no `4xx`, a lost answer included) counts as one that may have arrived.
  Each act opens a dialog that names the refusal of the hub in words: a full sprint, an active sprint already, a sprint in another state, a start of a sprint or a board archived meanwhile (`409 conflict` `archived`).
  A dialog that saw a refusal or a lost answer has the backlog read again when it closes, also by "Cancel".
- **Moving a task** (a writer of the task's workgroup).
  The shared drag and drop of §12.3a with the sprints and the backlog proper as its places: the handle, by pointer, touch and keyboard, or "Move to …" plans a task into a sprint or the backlog with one `PUT /v1/tasks/{task}/fields` (`sprint_id`), the arrows "Move up" and "Move down" move it in its part (`POST /v1/tasks/rank`).
  "Move down" of the last task shown of a part with more stays off and says why, as on the board.
  The task waits at its drop place with the pending mark until the hub answered; then the backlog is read again, or the task stands at its old place with the refusal in words: a sprint of 50 tasks (`quota_exceeded`), a sub-task with a parent, which follows its parent, or a sprint that no longer takes tasks.
  The hub answers the last two alike with `400` at `/sprint_id`, and the task tells them apart; a sprint completed or archived meanwhile is gone from the backlog read again, and its refusal still names it by the name the page showed.
- **The full list of a part** `/o/:org/topics/:topic/backlog/sprints/:sprint` (list id `topic.backlog.sprint`) and `/o/:org/topics/:topic/backlog/tasks` (list id `topic.backlog.tasks`), the sub-page shell.
  It shows every task of the sprint or of the backlog proper in the hub's order, read in pages of 50 (`GET …/boards/{board}/backlog/tasks`) while scrolling (a task an earlier page holds already kept once), with a search over key and title.
  The list names the sprint by its sealed name, else by its number, which comes from `GET /v1/orgs/{org}/sprints/{sprint}`; it shows no state of the sprint.
- **The board's sprint** (§12.1h).
  A stored Scrum board offers its sprint choice - the active sprint (the default, named once as "Active sprint") or a planned one, kept in `?sprint=` and sent with every read of the board, its column lists and its lanes.
  It links its backlog, and shows the hub's sprint health of the sprint shown: its name and state, the days left, its goal and the tasks and estimate to do, in progress and completed.
  A sprint the choice does not know is named "The sprint of the address"; a failed read of the sprints says so beside the choice and leaves the board as it is.
- **The sprint and the points of a task.**
  The task page shows, after its dates, the task's sprint (its name, read with `GET /v1/orgs/{org}/sprints/{sprint}`, or the backlog) and its story points (or none); a writer of the task's workgroup changes both in one form with one `PUT /v1/tasks/{task}/fields` (`sprint_id`, `points`).
  The sprints offered are the active and planned ones of every stored Scrum board of the task's topic; an epic has points only, since it is in no sprint (D-906-4).
  Where it offers none it says why: the task has no topic, its topic has no Scrum board, or its Scrum boards have no planned or active sprint; a refused sprint is said as the backlog says it (a sub-task with a parent, or a sprint that no longer takes tasks).
  "Create" asks for the points of every task, and for the sprint of a task of the standard level where the topic has such a sprint (an epic takes none, a sub-task its parent's), sends them with the task's fields, and blocks while the points are no whole number from 0 to 999.
  Another topic clears the sprint chosen: the form never sends a sprint of another topic, which the hub refuses with the whole write of the fields.
- **The hub's routes and their maximum** ([ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md), [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md)).
  The backlog, its parts, the sprints of a board, one sprint and the acts on a sprint are the violation V31; the board view stays V21, its column lists and lanes with `?sprint=` V32, and the fields route V39.
  `POST /v1/tasks/rank` and `GET /v1/orgs/{org}/topics/{topic}/boards` are partly measured (P-PR2817); the read of the sealed names (`GET /v1/scopes/{scope}/events` with `kinds=sprint.profile`) is not measured.

### 12.2 Performance budget

Initial JS ≤ 300 KiB gzip (route-level code splitting: every screen except sign-in, the start redirect and not-found,
the terminal, charts and Markdown load lazily); time to interactive ≤ 3 s on a mid-range phone profile (Playwright CPU throttling ×4,
"Fast 3G"); measured in the E2E suite (median of three loads, no tolerance).
The E2E suite reports a time over that budget and fails no test on it ([ADR-3753](../adr/3753-software-tests-and-the-100-ms-measurement-are-separate.md)).

The build enforces a tighter guard than the ceiling: `INITIAL_JS_BUDGET` in `web/build/budget.ts` is the measured first
load plus 10 % (HOT-16: 199.3 KiB measured, guard 219 KiB), raised to 220 KiB by KOR-57: every client verifies the
agent of a user as a sub-principal in the membership logs at sign-in (ADR-082), which needs about 1 KiB gzip in the first
load; the confirmation of a pairing, the revocation, the job `agents` and the community check of agent authors load
lazily; raised to 221 KiB by KOR-48: the error texts of six new operation codes, the navigation entry and the request
kind of the pull-request view (its other texts load with its code, area `pulls`; decisions/KOR-48.md); the orchestrator
dialog of KOR-57 stage b adds its texts in both languages (the UI catalogs stay in the first load, HOT-16 point 8) while its
code loads lazily.
Raised to 224 KiB by KOR-56 (ADR-096): every client verifies support releases, support authors
and wraps to support persons in the membership and platform logs at sign-in, and the background jobs offer the support
slots in catch-up and rotate released workgroups after a person left support – about 2.6 KiB gzip in the first load
together with the packages merged at the same time; the support area, the release dialog and their texts load lazily.
Raised to 225 KiB by KOR-74 (ADR-099): the settings entry "Mailboxes" and the mailbox fields of the credential
reader (about 0.2 KiB gzip); the section's view, its core module and its texts (area `mailbox`) load lazily.
On 2026-12-17 the first load had grown to 225.5 KiB gzip with the start-page and work-management changes of that day, and the release build of `develop` failed the guard.
The guard stayed at 225 KiB: the error texts of both locales (about 20 KiB gzip) left the first load and became a lazily loaded chunk per locale (§2.5), which brought it to 207.3 KiB.
This is the "next lever" of HOT-16 point 8, which kept the message catalogs in the first load because loading only the shown language adds a request round trip (about 0.56 s on "Fast 3G") after the scripts.
The configuration is preloaded with the page (WEB-13 decision 10), so a start that waits for the error texts waits for that round trip on every first load: the first such start (#1481) took the first screen from 2739 to 2760 ms to 3206 to 3272 ms on the phone profile, over its 3 s budget.
The start therefore never waits for the error texts before the app's first page: it requests them with the configuration check, only the blocking error page waits for them, and the app renders again once they are there (§2.5), which measured 2581 to 2609 ms.
The UI catalogs (`core/i18n/catalog/`) stay in the first load as HOT-16 point 8 decided.
The guard runs in every package's gates (`npm run
build:check`, the build tests and the E2E budget test), so growth of the first load is seen deterministically where it
is caused, not later as a narrow timing failure.
It is raised only together with a reason in this section.
The first
load is three scripts: the framework, the app modules imported statically from the entry (chunk group `$initial`) and
the bundler runtime; what only lazy chunks share stays out of it.
The lazily loaded screens share one chunk
(`screens`), loaded on the first switch to any of them; Markdown, charts and the terminal keep chunks of their own with
their libraries.
While a screen's chunk loads, its frame is shown at
once (`screen.loading`), also on the first switch to it.
A chunk that cannot be loaded or fails its integrity check
(section 10.2) shows "This page could not be loaded" with a reload in place of the screen, inside the shell, so the
connection banner stays; other errors reach the route's error page.
A direct link into a lazy screen waits for one more
chunk after the first load.


The pull-request view (KOR-48) keeps its texts in the lazily added area `pulls` (`core/i18n/lazy/pulls.ts`); only its
navigation label and tab title are in the first load, as the area `pullnav`; the labels of the categories and pages
of the navigation tree (`shell.category.*`, `shell.page.*`, ADR-642) are in the area `shell` of the first load, and
the screens of "AI subscriptions" stay lazy (until ADR-642 the area `subscriptionsnav` held the label of "My
subscriptions").
The areas `terminal` (terminal and Claude
Code view) and `operations` (operations tab and operation cards) are lazily added the same way (HOT-35): the counters
of the start page and the situation view (#272, #283) and the Claude Code view (#287) had taken the first load to
225.8 KiB, above the guard; without the two areas it is 223.2 KiB, and the guard stays at 225 KiB.
The task tickets
(#274) and the attachments of prompts (#289) then took it to 229.3 KiB; the areas `attach`, `wg-settings` and
`connect` are lazily added as well, which brings it to 223.5 KiB.
The device names (#337, #338, #341), the name of the
default workgroup (#334), the start page overview (#335) and the tab "Details" (#342) then took it to 227.9 KiB
(measured with `npm run build:check` on 6432772); the areas `countdown`, `guest-error`, `resume`, `testrun`, `names`
and `agents`, which only lazily loaded parts use, are lazily added as well, and the shell loads the code of its naming
jobs (`core/org/device-names.ts`, `core/org/orgname.ts`) only when it starts them (#356; buildable from #359 on,
HOT-47), which brings it to 220.3 KiB (measured on 0a5f69c4).
Later packages took it to 228.3 KiB (measured with
`npm run build:check` on 0287a3a); the landing page (§2.4a, E-42) loads as a chunk of its own and adds about 0.1 KiB
(its route entry), and the areas `requests`, `queue`, `modes`, `vm-memory`, `lists`, `logs`, `account`, `chat-list`
and `children`, which only lazily loaded screens use, are lazily added as well, which brings it to 224.3 KiB.
The
navigation tree of ADR-642 (categories, their sub-navigation and the new pages' entries and routes) took it to 225.6
KiB (measured with `npm run build:check` on fd57121, develop at 224.0 KiB); the area `tasks`, which only lazily loaded
screens use (the task overview and list, the task page, the task lines of the start page), is lazily added as well,
which brings it to 223.9 KiB.
The slot rules of the sign-in methods in the identity bundle and the AAD of the HPKE seal
(AUTH-02, #615), which every sign-in runs, took it to 225.1 KiB (measured with `npm run build:check` on fe0dbd2c); the
area `platform-fleet`, which only the lazily loaded platform overview uses, is lazily added as well (the label of its
navigation entry is the area `platform-fleetnav`), which brings it to 224.0 KiB (measured on develop f212b33 with this
change).
The texts of the one device card (ADR-760: its memory line, disk, network, uptime, prepared VMs, the toggle of
its VMs, the session limit of a VM row and the monitoring page's sentences around it) are the lazily added area
`device-card`, used only by the lazily loaded device and monitoring screens: 223.8 KiB (measured with
`npm run build:check` on the merge of #760 with develop 2101dad2).
Later packages took it to 225.0 KiB, 33 bytes
above the guard (measured with `npm run build:check` on develop 53d4d1b6), and the route entries of the sub-pages of
the calm pages (ADR-796: the full lists and detail pages of "AI subscriptions" and of the platform overview) and the
fragment of the sign-in target to 225.2 KiB (measured on 44ec73ab); the areas `tickets`, `workvm`, `mac` and
`profiles`, which only lazily loaded screens, task tabs and chat items use, are lazily added as well, which brings it
to 221.6 KiB (measured on 44ec73ab with this change).
Later packages took it to 225.5 KiB, the last step the error texts of the task model placement (#1011: `device_outdated`, `model_outdated`, 224.8 to 225.5 KiB; measured with
`npm run build:check` on develop 8e3af63e); the area `credentials`, which only the lazily loaded settings sections use
(the stored credentials, their forms and checks, the credential fields of the Telegram, GitHub, personal rules and
subscription sections), is lazily added as well, and the names of the credential kinds and the rotation notice of the
header stay in the first load as the area `credentials-shell`, which brings it to 223.3 KiB (measured on 8e3af63e with
this change).
The central repository overview (#1035) took it to 223.7 KiB (measured with `npm run build:check` on the merge of this
change with develop bb586b23).
Later packages took it to 225.2 KiB (the texts of the calm task pages,
#1034 and #1054, and of the agent combinations, #1027; measured with `npm run build:check` on the merge of this change
with develop 9698eee3); the area `recover`, which only the lazily loaded recovery screen uses, is lazily added as
well, and the link to it on the sign-in page stays in the first load as the area `recover-shell`, which brings it to
224.5 KiB (measured with `npm run build:check` on the final head of this change, merged with develop 9698eee3).
Staging 4c98927e, which does not hold #1062, measured 231.5 KiB with `npm run build:check`.
The staging fixes of #1105, merged with develop b48d8628, which holds #1062, measured 219.8 KiB with `npm run build:check`, so no further area moved.
Later packages took it to 222.4 KiB (227786 bytes gzip on develop eebde9ba), within the guard, but the time to interactive failed on staging 15b1ccc3 at 3055 ms on the desktop profile (release suites run 51161075853).
The guard stays at 225 KiB, and the 3 s budget stays as it is.
Since #2120 the parts of the shell that only a signed-in page shows load with the first signed-in screen, in the chunk of the screens that such a page loads anyway, so they cost it no extra request.
These parts are the sidebar, the bottom bar, the sub-navigation of the category, the banner of an orchestrator on another computer, the header items with the notification bell and the account menu (`ui/shell/HeaderSignedIn.tsx`).
The live region of the connection and the notice row of the header stay in the first load.
The areas `notifications`, `home` and `confirmations`, which only these parts and lazily loaded screens use, are lazily added as well (`core/i18n/lazy/`).
A part that shows a text of a lazily added area imports its module for its effect, also a new part of these three areas.
This brings the first load to 188.3 KiB (192859 bytes gzip, measured with `npm run build:check` on 1ae28a6e).
The first screen measured 2620 to 2661 ms against 2868 to 2875 ms for develop eebde9ba on one core, with CPU ×4 and "Fast 3G" on the desktop profile.
`web/tests/build/first-load.test.ts` walks the static imports of the entry and fails when one of these parts or areas returns to the first load.

### 12.2a Page budget

Every page has its own maximum load time, 500 ms by default; it stands in the list of the page times, [page-times.csv](../measurements/page-times.csv), and a higher one needs its reason in the same row (owner order of 2026-12-30, [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
From 2026-12-14 until that order the budget was 100 ms for every page.
The budget has three parts.
A page held to it is measured against its maximum, and a time over it is reported and fails no test ([ADR-3753](../adr/3753-software-tests-and-the-100-ms-measurement-are-separate.md)).

1. **In-app visit.**
   The person is signed in and opens a page inside the app (a link, back or forward).
   The page shows its content within its maximum, measured from the navigation in the volume gate (the real hub, the volume data set, network time zero).
   The desktop profile and the phone profile (CPU ×4) have a maximum each; the phone's is never below the page's maximum on the desktop and never below 400 ms.
   The page reads everything it shows again at every visit (CONTRIBUTING.md, "The frontend shows what the database holds"), so the maximum binds the hub's time and the browser's work together.
   Every request a page waits for stays within the maximum of its endpoint at the hub, the requests a page waits for run side by side (none waits for another one's answer), and the code a page needs is requested beside its data, not after it.
   On production one network round trip comes on top: 28-41 ms from the platform browser to agent.dfx.swiss on 2026-12-14.
2. **The hub's time of a request** is in the header `Server-Timing: hub;dur=<ms>` of every API answer to a signed-in caller of a route that needs a signed caller (`agent_hub.http.headers`), so the browser's timing of a request tells the hub's share from the network's.
   An anonymous answer, an error before the authentication and every answer of a route open to anonymous callers (the configuration, the sign-in and recovery ceremonies, the invite lookup), also to a signed caller, names none, so its time stays in the noise of the network (ADR-563: an unknown handle answers in the timing class of a real one).
   The header ends at the start of the response, so it is narrower than the measure of the rule that every call of the hub stays within the maximum of its endpoint ([E-87](../KONZEPT.md#e-87), [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 2).
   That measure runs from the moment the hub's server hands the request (request line and headers) to the application to the last byte of the answer handed to the transport, or, when the client leaves first, to the end of the hub's work on the request, receiving the body and every wait inside the hub included.
   The rule covers every call, also those no page waits for.
3. **Cold load.**
   A new tab loads the document, the scripts and the fonts and needs the passkey and the verified logs before it shows a page with data.
   The maximum of a page does not cover it: on 2026-12-14 the TLS connection alone took 75 ms and the document 28 ms from the platform browser, and the first load moves the initial scripts (section 12.2, 225 KiB gzip) and the screens chunk (519 KiB gzip).
   Its bounds are those of section 12.2 (initial JavaScript, time to interactive) and of the volume gate (ADR-086 section 4, `usableMs`).

**The check.**
The volume gate (`web/e2e/volume/page-budget.ts`) holds the pages of `HELD`, each by the id its spec measures it with in `openView` and a CSS selector of its content.
The id is a route (`route:/community`) or, for a page whose tabs are measured one by one, a tab (`tab:details`, the tab "Details" of the task page); the visit opens the path the spec measured, the tab's included.
After that measurement it opens the page a second time inside the app: from `/settings` (or `/notifications` for a page of the settings) through the app's router, as a link or back and forward do.
It times the visit in the page, to the frame, until the selector is visible, and reads the hub's time of every API request that started and ended within it from `Server-Timing`.
A visit that took longer than its maximum, scaled by the calibrated slowdown of the test device like every time bound of the gate (`speed.ts`), and a request that took longer than the maximum of its endpoint at the hub, as measured, are reported and fail no test ([ADR-3753](../adr/3753-software-tests-and-the-100-ms-measurement-are-separate.md)).
Each visit is printed (`PAGE-BUDGET <project> <page>: in-app <ms> ms (maximum <ms> ms), hub [...]`), with the method and the hub's time of each request.
A time over its maximum is also printed as `TIME-OVER-BOUND …` and attached to its test as the annotation `time over bound` (`web/e2e/helpers/time-report.ts`).
Each visit also prints the line `PAGE-TIME <time> <project> <page> visit=<ms>` with the visit's time, as measured and not scaled.
The list of the page times (`docs/platform/measurements/page-times.csv`, `scripts/page_times.py`) takes these lines and judges each held page on each project by the visit's maximum in its row.
It has the columns `endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason` and one row `<project> <page> visit` per page and project; the gate reads the maximum from it (`web/e2e/volume/maximum.ts`).
A request the visit waits for has no row there: the list of the response times judges it by its endpoint.
The measurement of a single page is the one volume test that opens it, on both projects, its lines fed into that script.
A page enters `HELD` with the pull request that brings it within its maximum, with its numbers before and after; the pages not yet held are measured with the same visit by that pull request.
A held page reads what it shows at the visit: a visit that reads nothing from the hub, and a request whose answer names no hub time, fail the check, so the hub's time is never measured blindly.
`/community` is held: a visit of its running client reads `GET /v1/community` and the newest page of messages again, side by side, and the check waits for `data-read` of the screen, set once that read is back (`14-community.md` §6).
The full list of a task's children (`route:/o/:org/t/:task/children`) is held with work management on (WM-08): each visit reads the children by rank again, and the check waits for a child of the list.
The list of topics, its full list and the shell of a topic (`route:/o/:org/topics`, `route:/o/:org/topics/all`, `route:/o/:org/topics/:topic`) are held with work management on (WM-18): each visit reads the topics and their key prefixes again, side by side, and the check waits for the page's mark `data-read` and a topic (§12.1a).
The tab "Details" of the task page (`tab:details`) is measured with the same visit and not held: it reads the children beside the base's reads of the page (its links, the GitHub accounts, the scope's events), which side by side take 48 to 58 ms at the hub.

**Measuring production.**
A signed-in member measures a page in any environment with the developer tools of the browser, reading only:

1. Open `/settings`, open the developer tools, tab "Network", filter "Fetch/XHR", and clear the list.
2. Open the page through the app (its link in the navigation), and wait until its content is shown.
3. The requests of the visit are listed with their start (column "Waterfall"), duration ("Time") and size; a request's "Timing" tab shows its time to the first byte ("Waiting for server response") and the hub's own time ("Server Timing: hub").
4. The tab "Performance", recording steps 1 and 2, shows when the content was painted and the browser's work after the last answer.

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
The Tailwind red, amber, green, purple, and indigo scales stay unchanged.
The DFX status colours already match the
Tailwind defaults, while the DFX accent red `#f5516c` does not provide AA contrast as text or below white text.
The public landing page (§2.4a) has the `dfx` scale of its own: `navy #0a3055`, `deep #072440`, `panel #0f3a63`,
`line #1f4c78`, `accent #f5516c` (large text and marks only) and `button #d42f4c` / `button-hover #b92640` under white
text.

Inter is the sans-serif font and Source Code Pro is the monospace font.
Both are self-hosted under OFL.
Buttons and list rows use an 8 px radius; text fields, selects and text areas use 10 px; cards use 12 px.
The page background is `gray-50`, with white header and
navigation surfaces.
Signed in, the sidebar shows the DFX logo and the word "Agent" at its top (the logo alone on the icon rail); signed out, the header does.
The desktop navigation follows the DFX
Work sidebar with medium neutral links and an active entry in `blue-800` on `blue-50` for WCAG AA contrast.

The rules of the DFX Work design for every page of the app (the parts with a look of their own below keep theirs):

- **Spacing.**
  Padding, margins and gaps take 8, 16, 24 or 32 px.
  Inside one item - between a mark and its word, a label and its value, the lines of one row - they may also take 2 or 4 px.
  A page has an inset of 16 px below `md`, 24 px from `md` and 32 px beside the full sidebar from `lg`, 16 px between its blocks below `md` and 24 px from `md`.
- **Page width.**
  Every page of a signed-in person's work takes the whole content column beside the navigation, with no maximum width and never as a narrow centred column, so its content starts at the same place on every page (owner decision of 2026-12-18).
  The one page container is `PAGE` of `ui/calm/Page.tsx` (the element `Page`), with the inset and the gaps above.
  Its head `PageHead` holds the 26 px bold heading at the left and the page's tools or primary action at the right, wrapping below the heading where the row is too narrow, 16 px above the first block.
  The exceptions are the ones named in the next lines: the entry flow, the offers page and the error pages.
  The pages of the entry flow keep their narrow column with 24 px on every side (sign-in, connect, invite, recovery), and the public page of the offers keeps 16 px: they are no pages of a signed-in person's work.
  The error pages (`ui/screens/errors/ErrorLayout.tsx`) keep the narrow column of the entry flow with 24 px on every side, since they also stand before the sign-in.
  The task page and the session page take the page container as well; it is there also the size container of the page's content (`ui/screens/task/look.ts`), so the two columns of the tab "Details" switch at 1100 px of content.
  The task page's tab bar spans the whole content column out of the page's inset: its line runs from edge to edge and its tabs start 16 px from the column's edge, so the task's tabs fit at 1470 px.
  A negative margin that keeps a 44 px touch target inside the height of its line is no spacing and keeps its value.
  An indent is no spacing either and keeps its value: the depth of a nested row (session trees, the starts and the monitoring rows), a line set below the text of its row instead of below its mark (task rows, subscription rows), and the room kept free for the bottom navigation below `md`.
- **Filter card.**
  An overview may keep its filter card behind a magnifier in its head (`ui/calm/FilterCard.tsx`); the overview of the milestones does (`/o/:org/milestones`).
  Closed, which is the default, the card takes no height and leaves no gap.
  The magnifier is an icon button of 44 × 44 px between the heading and the tools; it stays on the heading's line where the tools wrap.
  At every width the head is exactly as high as without the magnifier, stays inside the inset of the page, and its tools wrap where they wrap without it (`filter-head` of `src/index.css`).
  This is the one exception to the spacing steps: below `md`, where heading, magnifier and tools share a line that is up to 28 px too short for all of them, the horizontal padding of the last tool gives way, from 16 px down to 2 px, and the tools stand up to 28 px further right.
  Below `md` the magnifier stands beside the tools without the gap of 16 px, its ground drawn 4 px inside its target; at every other width the tools have their full padding and their place.
  The (i) of the heading keeps its own target of 44 × 44 px beside the magnifier, and the two never overlap: below `md` its target reaches 12 px towards the heading instead of towards the magnifier, over the last 8 px of the heading's text, and its focus ring stands around the icon.
  Opened by the button the search field takes the focus; the button or Escape closes the card, gives the button the focus back and clears no filter.
  Escape closes the card from each of its fields, the select of the workgroup among them; open choices of a select take their own Escape first.
  A filter never works unseen: the card is open when the page opens with one of its filters in the address, and while it is closed the button shows the number of filters set, as a mark and in its accessible name.
- **Type.**
  Text is 14 px (the body's size); a page heading is 26 px bold with tight tracking.
  A section heading is semibold or bold and keeps the size of its place.
  The pages with their own inset above keep their own page heading: the entry flow, the offers page and the error pages have a 24 px heading, the task page its 20 px title.
  A text field keeps 16 px on a touch screen, where a smaller field makes the browser zoom.
  The monospace font is for IDs, times and counts only.
  A time is drawn as the prototype's time: 12 px monospace in the tertiary text colour, its exact date and time as the tooltip (`TimeLabel`, `EventTime`).
  A select is a field: the surface, the 16 px chevron 16 px from its right edge, 40 px of room for it (`src/index.css`).
- **Status.**
  A state in words is the calm block `StateLabel` (`ui/calm/StateLabel.tsx`): its word with a 16 px ring in front of it instead of a chip or a dot, the ring of its tone or the kind its caller names (`ui/calm/ring.tsx`: idle, waiting, working, passed, done, failed, cancelled).
  The status mark of a task in the task lists stays the mark of the hub's situation (§5.1a).
  These parts keep a look of their own for a state: the lozenge of work management (`StateLabel` with `fill`, below) and the state marks of the task at a glance (`ui/screens/task/glance/marks.tsx`).
  So do the model-family badges of "Who started whom" (`ui/screens/starts/StartsScreen.tsx`), the capacity badge of a device (`ui/screens/devices/CapacityBadge.tsx`) and the role badges of people (`ui/profiles/RoleBadge.tsx`).
- **Dialogs.**
  Every dialog is the one sheet of `ui/responsive/Sheet.tsx`, as the prototype's dialog: up to 560 px wide it rises from the lower edge, as wide as the screen, at most 85 % of its height, rounded above and without a line below; wider it is the centred card, at most 560 px wide, radius 12 and a 1 px line without a shadow.
  Its title stands in a head with a line below it, with an inset of 24 px (16 px below `md`).
  An i symbol that explains the whole dialog stands beside the title (`info`, C15).
  Its actions stand at its end, left-aligned, Cancel first and then the primary action (`DialogActions`); there is no Close link in the head.
  A dialog that only shows something is the same sheet with `dismiss`: its body, then the one button that closes it.
  Its first field takes the focus when it opens (its first control when it has no field).
- **Tables.**
  A sortable column has a header button with the arrow of its order (both chevrons while the column does not order the rows, one chevron in the direction while it does) and `aria-sort`; the head stands on the card's surface without a tinted row.
  The card table is `ResponsiveTable` with column kinds (`title`, `status`, `time`, `num`, `extra`, `menu`) and `card`: radius 12 and a 1 px line, the head in 12 px secondary text with a 1 px line below it.
  Below `md` a row is two lines: the title on the first, with the row menu at its top right, then the state, the time and the further cells.
  A column of kind `extra` is left out on a phone and up to 1180 px, as in the prototype's card tables, and shown from 1181 px in every card table.
  Below `md` the table has no head row, as the prototype's phone rows; its header buttons order the rows from `md`.
  With `title`, `count` and `tools` the card has the head of `Card` above the table (the prototype's table inside its card).
  `useTableSort` holds the order: a column of numbers starts descending, every other column ascending.
- **Row menu.**
  The action of a row is `RowMenu`: one 16 px three-dot button without a frame, 32 px from `md` and 44 px below, named "Actions for <name>", opening the menu of the row's actions with a destructive one last, in red.
- **Segmented control.**
  The switch between a few views or values (`ToggleGroup`, also `Segmented` of `ui/calm`) is as wide as its labels and never stretched: the buttons on a sunken track, the chosen one raised on the surface, 40 px high from `md` and 44 px below.
- **Charts.**
  A chart of one or two plain lines is `LineChart` of `ui/calm`: a 2 px line in the primary colour, a second one in the tertiary text colour, three hairline gridlines, no area, a 4 px dot on the last point only, the largest value and 0 at the left and the first, the middle and the last x label below in 11 px monospace, 220 px high and 180 px below `md`;
  at least 180 px where a caller gives it a height, its title its accessible name and the table of its figures in the same card its accessible alternative (§12.1).
- **IDs.**
  An ID a page shows is `ShortId`: its first eight characters in the monospace, the whole ID in the tooltip, and a click copies the whole ID.
- **Connection.**
  The state of the live connection is a ring with its word in the account menu, under the person (`ui/shell/ConnectionBanner.tsx`), never a coloured strip across the page (§12.5).
  The header keeps a polite live region that announces each change, and while the state is not Live the account button carries it as its description.
- **Shell.**
  Signed in, the sidebar (`ui/shell/Nav.tsx`) spans the whole height of the page and stays in view: 240 px from `lg`, the 72 px icon rail from `md`.
  It holds the brand (the 22 px logo and "Agent" in 18 px bold), the entries as rows of 36 px with a 16 px icon (18 px on the rail) and the current entry on `blue-50`, the workgroups below their sentence-case group label (the default workgroup first, then by name), and at its foot the person with the initials, the own name and the organization, leading to `/settings`.
  A count of an entry is a quiet monospace count, left out on the rail; Home's own badge keeps its look.
  The 64 px header stands beside it with the organization switch at its left (the ghost button with the organization's name, on the token `ghost-surface`: the surface, one step lighter in the dark theme) and the credit, the bell (from `md`) and the account entry at its right.
  Directly after the switch stands the place of the open page (`ui/shell/PageTools.tsx`, `shell.header.page`, [ADR-4707](../adr/4707-period-of-the-start-page-in-the-header.md)): the one control that sets the whole page, today the period of the start page (§4.0), and nothing on a page without one.
  The place takes the width the other parts leave, at least 68 px, and is a size container, so its control picks its form by the available width.
  Where the bar is too narrow for it, its parts give up width in this order: from `lg` the search, from 256 px down to 160 px; then the page's control, which takes its smaller form;
  then the name in the switch and, from `sm` and below `lg`, the words of the credit, each down to 44 px.
  The bar never wraps, and its parts never overlap.
  The place lies above the page and the bottom bar, over which its menu opens, and below every dialog.
  The account entry opens the account menu (`ui/shell/AccountMenu.tsx`): the person (the own name and the short user ID after an "@") with the state of the live connection, Profile, Settings, AI subscriptions, the organization's devices and Sign out; the theme stays on Settings, Preferences (ADR-765).
  Below `md` the bottom bar is 64 px high with 20 px icons and 12 px labels, and More opens the sheet of the other entries with their quiet counts: the dialog of every page (`Sheet`, above).
  The tab bar of the category "Tasks" also stands above the task page and the session page, with no tab marked and "Tasks" current in the navigation, as the prototype (`NavCategory.also`).
- **Phone table rows.**
  A row of the card table keeps 8 px above and below on a phone: the 12 px of the design's prototype is no value of the spacing rule above, which allows 2 or 4 px only inside one item.
- **Summary figures.**
  The figures of an overview (`ui/calm/Overview.tsx`) are tiles: as many in a row as fit at 180 px (140 px below `md`), equal heights, the label above and the number at the foot; on a phone the label and the number share one line.

At application start the DFX loader is centred on `gray-50` until the first application, error, or unsupported page
replaces it.
When reduced motion is requested, the loader is paused on its first frame.
This start loader is not the
VM or session start indicator prohibited by principle 5.

**Theme: light and dark** (work package WM-04, [ADR-906](../adr/906-work-management.md) §10; on every hub, whatever
its feature `work_management` says: the look, the section "Appearance" and the stored choice).
Everything above is the **light theme**.

- **Tokens.**
  Every colour of an app page that differs between the themes is a semantic token with a light and a dark
  value: `web/theme/tokens.ts` is the one list – surfaces (`surface`, `surface-page`, `surface-sunken`,
  `surface-strong`, `surface-inverse`), text (`text` … `text-subtle`), lines (`border-subtle` … `border-emphasis`),
  the accent, the focus ring, the status families (danger, warning, caution, success, and purple, indigo, pink,
  orange for marks and badges), and own tokens for what no class reaches (the mark of a closed task, the start
  loader, the charts).
  The classes in `src/` keep their Tailwind names: a token names the palette steps it stands for
  (`text-gray-600` is `text-muted`, `bg-white` is `surface`, a border without a colour class is `border`), its light
  value is the value of that step above – read from the palette, so the light theme is the base look colour for
  colour – and only the dark value is new.
  The dark values of the surfaces, texts and lines are the prototype's near-black neutral greys (page `#111214`,
  surface `#1a1b1e`, raised `#232428`, line `#2c2d31`, text `#ececee`, secondary `#a1a1a8`, tertiary `#8e8e96`).
  `web/theme/tailwind.ts` writes the two sets as custom properties
  (`--theme-<name>`, an RGB triple, so the opacity forms keep working) and draws each class with its property; every
  token is also a colour of the namespace `theme` (`bg-theme-surface`, `fill-theme-mark-closed`), which new parts use.
- **The same in both themes,** on purpose: a solid fill under white text (`bg-blue-700`, `bg-red-700`, …) and the
  marks in a status colour, and light text on a surface that stays dark (`text-white`, `text-gray-100` …
  `text-gray-400`).
  Toasts, tooltips and command blocks stay dark in both themes (`surface-inverse`, a step lighter
  than the dark page so they stand out).
  The backdrop behind a sheet (`bg-black/40`) and the light lines of the
  parts that keep their look (`border-white/…`) are the same as well.
  Each such class stands on the list `SAME` of
  `web/theme/tokens.ts` with its reason.
  `web/tests/build/theme-tokens.test.ts` reads every `.ts` and `.tsx` source of `src/` with
  the matcher of `web/theme/classes.ts` and fails for a colour class that is neither a token's nor on `SAME`.
  A
  colour class is there: a colour utility of Tailwind – `bg`, `text`, `border` and its sides, `divide`, `outline`,
  `ring`, `ring-offset`, `shadow`, `from`/`via`/`to`, `caret`, `accent`, `placeholder`, `stroke`, `fill`,
  `decoration`; the test compares this list with the theme keys of the installed Tailwind that hold the palette – with
  a step of any Tailwind scale or `white` or `black`, behind any variant and with any opacity (`hover:`,
  `placeholder:`, `/40`).
  The test fails as well for an **arbitrary colour**: a colour utility with a value in
  brackets, unless the value is clearly no colour – the rule fails closed.
  Clearly no colour is (a) a value with a
  type hint of Tailwind that excludes a colour (`length:`, `size:`, `position:`, `percentage:`, `number:`, `url:`,
  `line-width:`, `absolute-size:`, `relative-size:`, `family-name:`, `generic-name:`; `image:` only with an address
  or a variable), and (b) a value all of whose parts – split at `_` and `,` outside brackets – are a number or a
  length (`14px`, `1.5`, `10%`, `1/2`), a length function (`calc(`, `min(`, `max(`, `clamp(`), `url(…)`, or one of
  the listed keywords of that utility (`inset` and `none` of a shadow; the positions and sizes of a background).
  So
  `text-[14px]`, `border-[3px]`, `ring-[3px]`, `stroke-[1.5]`, `from-[10%]`, `bg-[url(x.svg)]`, `bg-[length:…]` and
  `shadow-[0_1px_2px]` are none.
  Everything else is a colour use and fails: a hex value, a colour function
  (`rgb(`, `hsl(`, `oklch(`, `color-mix(`), a colour name (`bg-[red]`), `theme(…)`, a gradient, a value with the
  hint `color:`, `any:` or `shadow:`, a shadow with one part that is no length (`shadow-[0_0_0_1px_red]`), and a
  variable without a type hint (`text-[var(--x)]`) – a variable that is no colour gets its hint
  (`text-[length:var(--x)]`).
  The test does not look at: the keywords `transparent`, `current` and `inherit`, the
  landing page's scale `dfx`, the namespace `theme`, the stylesheet `src/index.css`, and colours that are no class –
  a colour written into an SVG attribute, a style or a canvas call, as the status marks and the terminal look have
  them.
  So a new colour class is a decision: a token, or the same in both themes.
- **What keeps its own look** takes no part in the theme: the public landing page (§2.4a, `.landing-page`), the page
  "Claude Code" of a task with its text protocol (KONZEPT E-43; `.claude-protocol` and the page's `theme-base`).
  These
  parts – and whatever names the class `theme-base` – carry the light set themselves, so every class inside them
  draws what it drew on the base, in both themes.
  While the landing page, or the page "Claude Code" in full screen, is
  shown, no look is applied to the document at all: the root carries no `data-theme`, so the canvas behind the page,
  the scheme of the root's scroll bar and the browser's `theme-color` (`#ffffff`) are those of before the theme,
  whatever the person chose and whatever the device asks for – the landing page is drawn pixel for pixel the same for a
  light and a dark device.
  The page says so itself (it renders `OwnLook` of `ui/theme/ownLook.tsx`), so this holds on a
  first load, on a navigation inside the app to and from the page, and when the task page changes between its tab
  "Claude Code" and its other tabs, which take part in the theme.
  Since 2026-12-12 (pull request #1014) the page
  "Claude Code" stands in the app's frame by default (§5.2a): the frame keeps the person's theme and only the page with
  its protocol is dark (`theme-base`); it renders `OwnLook` only while it is in full screen.
- **The choice** is a setting of the person at the hub (`settings.theme` of `GET /v1/me`, `PUT /v1/me/settings`,
  03-api.md §4.1): `system` – "Like the device", the value of a person who chose nothing –, `light` or `dark`.
  The
  section "Appearance" of `/settings/preferences` shows the hub's stored value as a group of three buttons and saves
  a click; the chosen button and the look change only with the hub's answer, and a refusal is said in words.
  The
  client keeps no choice of its own, in no build and in no storage of the browser (KONZEPT E-50): until the hub's
  answer names the choice – before the sign-in, and after a reload until the profile is read – the client follows
  the device (`prefers-color-scheme`, also when it changes while the page is open).
- **On the page** the look is the attribute `data-theme` (`light` or `dark`) of the document's root, which the dark
  set answers to, with `color-scheme` for the browser's own parts (form controls, scroll bars; a text field stands on
  `surface`) and the browser's `theme-color` (the token `surface`).
  Before the hub's configuration is read – the
  start loader, the blocking error page, the unsupported-browser page – the client applies nothing: these pages are
  light.
  On a page that keeps its own look nothing is applied either (above).
  The header's logo has light letters in the dark theme.
  A chart draws on a
  canvas and in SVG attributes: it reads its colours from the chart tokens when it is drawn and is drawn again when
  the look changes (`ui/charts/colors.ts`); in the light theme its axes are uPlot's own.
- **Contrast** (§12.3) holds in both themes: the token test computes WCAG AA for every pair of a text token and the
  surfaces it stands on (4.5:1) and for the focus ring, the strong lines and the drawn marks (3:1), in the light and
  in the dark set, and `web/e2e/theme.spec.ts` runs axe-core on the dark pages on the desktop and both phones.
- **With the feature off** the theme is the same: the section "Appearance" is shown, a choice is sent as `theme` and
  stored, and the look follows it; only a hub from before the theme names no choice, and the look then follows the
  device.
  `web/tests/ui/theme.test.tsx` fails if the theme is tied to the feature again.

**The shared parts of work management** (work package WM-06, [ADR-906](../adr/906-work-management.md) §10, §2 and
§12; only on a hub that has `work_management` switched on).
The parts live in `web/src/ui/work/`, their state in
`web/src/core/work/`; no page of their own, no route, no navigation entry and no entry of the calm guard's allow-list.

- **The shared read of the per-reader object** (`core/work/reader.ts`, slice `readers`): `readers` of
  `GET /v1/workgroups/{wg}/tasks` and `reader` of `GET /v1/tasks/{task}` are kept per task.
  A `task` frame marks the
  reader of the task and of its parent stale; a part shows a stale or unread reader as loading and reads it again
  through the client's one throttle (`throttled` of `core/attention/load.ts`, one round per second, at most 50
  `GET /v1/tasks/{task}` per round; `core/work/refresh.ts`), never the value read before.
  The client checks only the
  fields it reads (`watching`, `children`, `overdue`) and keeps every other field of a reader as it came, for the later
  package that reads it (WM-16b's time sums, WM-07): a reader with a field the client does not know is stored, never
  dropped and read again.
- **The reader's time zone** (`core/work/zone.ts`, WM-09; ADR-906 §12 invariant 15): while the hub has work management
  on, the two reads that bring readers name the browser's zone in `tz` (`Intl`, asked anew for every read), so
  `overdue` is the hub's state for the reader's day; the client compares no date with its clock.
  A zone of another form than the hub takes (`UTC` or a region's zone, `Europe/Zurich`) is sent as `UTC`, and a read the
  hub refuses at `/tz` (a name its zone database does not list, such as the old `Asia/Calcutta`) is made once more
  without `tz`, for the UTC day.
  With the switch off and from an older hub both reads stay exactly as before: no `tz`, nothing new requested.
- **Names, and what a reader without the organization key sees** (`core/work/names.ts`, `core/work/naming.ts`, the
  one place of invariant 16): the key prefix (`topic.key`), the name of an own type (`type.profile`) and of an own
  status (`workflow.profile`) are pulled once per sign-in (five pages each kind) by a member whose verified log gives
  the organization scope.
  Every other reader - a support person - sees the handle `#<number>`, the status by its
  category and an own type by the built-in label of its level with its own icon.
  The own types' icon codes and
  colours come from `GET /v1/orgs/{org}/issue-types?archived=true`, read once per organization and sign-in.
- **The part that names a task** (`ui/work/TaskName.tsx`): the key before the title - `<prefix>-<number>`, the
  handle `#<number>` where the topic has no keys - in the rows and cards of every task list, the task page's heading,
  the task's links, the pull-request rows and the link form, the cost monitoring, the start tree, the
  notifications' sentences, the support page's task list, the audit's and the monitoring's task names and the
  sessions of "Who used how much".
  Where the handle stands before the title, the agent's label beside it leaves its
  own `#<number>` out, so the number is shown once.
  A place that names a task in a text through the store by its ID alone (a notification in the center and in a toast,
  the audit, the monitoring, the sessions of "Who used how much") pulls the names and the row of each such task the
  store does not hold itself (`useWorkTasksOf`; the row through `core/work/rows.ts`: `GET /v1/tasks/{task}` once per
  task and sign-in, through the client's one throttle, at most 50 a round), also when the switch or the reader's log
  arrives later, and its cached texts are keyed by the switch and the logs; it never depends on a list having loaded
  the task before.
  Until the row is there, and for a task the reader cannot read, the place shows the title as the hub answers it -
  no key, no error, no second read.
- **The key link** (`ui/work/KeyText.tsx`): in a prompt (`LinkedText`), an agent's output and a whiteboard entry
  (`Markdown`, never inside a link or code) and a task's description, a key `PREFIX-123` that stands alone and whose
  prefix is a current or former prefix of a topic the reader opened is a button that resolves it when pressed
  (`GET /v1/orgs/{org}/topics/{topic}/keys/{number}`, the current holder of the prefix before a former one; two
  holders alike resolve nothing) and opens the task; a key that names no task the reader reads says so beside it, in
  parentheses inside the reader's sentence - the same words for a task the reader may not read as for none.
  A key inside an address (`https://…/?id=PAY-2`, path, query or fragment) is no link.
  While it resolves the link stays focusable (`aria-disabled`) and ignores a second press; it keeps the focus after
  every answer but the opened task, also in Markdown when the names are read again (one link component there).
  The
  text itself is unchanged.
  A task's description is plain text, not Markdown: a key between backticks there is a link like any other key.
- **Lozenge, icons, avatar, progress, epic badge**: the lozenge is the calm `StateLabel` with `fill` (the status
  name on the colour of its category; the own status's sealed name, else "To do", "Begun", "Completed").
  Type icons
  draw one Lucide path set (ISC, `ui/work/LICENSE-Lucide.txt`) per code of the hub's closed list
  (`ui/work/icons.tsx`; `tests/ui/work/parts.test.tsx` fails for a code without a drawing); priority is a signal of
  one to four bars.
  The avatar is the initials on one of the eight label colours chosen by the user ID.
  The progress
  is the hub's `children` of the per-reader object in words and a bar that fills only with the completed share ("0 of
  1 children completed" is an empty bar; the begun and open counts are said to a screen reader).
  The epic badge is the epic's title on its
  colour; an epic the store does not hold is read once with `GET /v1/tasks/{task}`.
  The tokens of these parts are
  the own tokens `work-*` of `theme/tokens.ts`, each text pair at least 4.5:1 and each icon colour at least 3:1 in
  both themes (`tests/ui/work/tokens.test.ts`).
- **The ticket parts of the row and the card**: the existing `TaskItem` and `TaskBoardCard` show the type icon,
  the priority icon, the lozenge, the person's avatar with the name, the topic, the epic badge and the progress in
  place of the badges "Ticket: …" and "Urgency: …"; there is no row and no card of work management of its own.
- **Drag and drop with its pending state** (`core/work/dnd.ts`, `ui/work/DragDrop.tsx`), the one behaviour WM-20,
  WM-21 and WM-22 use: a handle lifts an item by pointer and touch (it follows the pointer, the target under it is
  outlined) and by keyboard (Space or Enter lifts and drops, the arrows choose the target, Escape and leaving the
  handle put it back); "Move to …" does the same by a menu.
  After the drop the item stands at its drop place with
  "Waiting for confirmation" while the write goes to the hub, and no count changes; accepted, the store holds the
  hub's answer; refused, the item stands at its old place with the refusal in words (`409 conflict` with
  `transition`, `condition` and its conditions, `hierarchy`; a refused right, a task gone, any other failure).
  Every
  step is said once, in the place's live region (the refusal beside the item is shown, not announced again).
  The
  keyboard focus stays with the moved item: after a drop, the hub's answer, a refusal, its dismissal and a cancel the
  control the move came from - the handle, or "Move to …" for a move from the menu - has the focus at the item's new
  place, also when the item is mounted anew there; while a move waits the controls stay focusable (`aria-disabled`)
  and ignore activation.
  Where the item's new place hides its items (a collapsed group), the focus goes to that place's own control - the
  group's header, which names the waiting item - after the drop and stays there after the hub accepted; after a
  refusal the control the move came from has it again at the item's old place.
  A place that names itself (`place`; the task list by organization, list and workgroups) keeps a waiting or refused
  move in the store: a refusal that arrives after the person left the list is shown when the list is shown again, in
  whatever grouping it opens (above the list where it is not grouped by status, or where the status groups hold no row
  of the task), and said by its live region once it is shown; a sign-out lets it go.
  Its dismissal is a step of the move as well: where the item's handle is mounted (grouped by status) the handle has
  the focus; where the place has no control of the item (another grouping, or a task the list does not hold) the
  place's named element has it - the link of the task's row if the list shows it, else the list itself
  (`tabindex=-1`) - never the page's body.
  A refusal brings itself into view when it is shown (the hub's answer, or the list shown again with a kept one),
  whole and above a phone's bottom navigation.
  A collapsed group names a row that waits there below its header, with the pending mark.
  This focus rule is part of the shared behaviour, not of a page.
  The first place that uses it is the task list grouped by status: a row moves to
  another status category through `PUT /v1/tasks/{task}/fields` with `status`; while a row is lifted every status
  is a target, also one no loaded row has, and while one waits the group it left keeps its header and count.
  The task page (§5.2e, WM-08) uses it for the status button and the children's rank arrows, with what a place may add
  without changing the behaviour above: targets that still need something (`blocked`: shown in the menu with what they
  need, not chosen), a step before a move (`asks`, then `answer` or `withdraw`: the resolution), its own words for a
  waiting and an accepted move (`words`), its own reading of a refusal (`refusal`), controls that move an item one
  place (`up`, `down`), a button with a face of its own and a menu that says what it reads meanwhile (`MoveMenu` with
  `face` and `notice`).
  The menu of "Move to …" is `KeyboardMenu`, the one keyboard menu of every menu of choices (also the type field's):
  the arrows step round, Home and End go to the ends, Escape closes it with the focus back on its button, and it closes
  when the focus leaves it for anything but its button, whose click closes it.
  The live region puts each message into a node of its own, so the same words said twice are heard twice.
- **With the feature off** (and on a hub from before it) none of this is shown or read: the rows, cards, texts and
  groups are those of before (`tests/ui/work/row.test.tsx`, `names.test.tsx`, `status-groups.test.tsx`).

### 12.3b One presentation per piece of information

Every piece of information is shown only once on a page, in one clean, professionally ordered presentation (rule of
2026-12-02).
A page never renders the same data a second time in another form: not a card list and a table of the
same rows, not a second list, table or panel that repeats the fields of items the page already shows.
The levels of one
presentation (a total, a click its items, a click an item's details) are not a second rendering: a level summarises
the level it opens (the total of its items, an item's one figure and when it resets – a total over one item may equal
that item's figure and stays its own figure), and each field of an item stands on one level only.
A field that only a
second rendering offered moves into the one presentation, so removing the second rendering loses nothing.
What a page shows only to explain another value (the (i) of a figure:
how it is computed, with the numbers it is computed from) is not a second rendering.
The same holds across pages (rule [E-61](../KONZEPT.md#e-61) of 2026-12-04, [ADR-642](../adr/642-every-view-in-one-place.md)):
every view of a thing – an overview, a list, a figure, a form – exists in exactly one place of the app; elsewhere at
most a link to it ("Go to your AI subscriptions"), whose label may be the one figure of the place it leads to (the
credit in the header).
The former exception "another page may show the same information in its own context" is
withdrawn.
One exception stands by the owner's order of 2026-12-14: while the feature `start_net_free` is on, the figure "Net free (DFX Workspace)" and the chart "Net free over time" of "My subscriptions" also stand on the start page, as the same components from the same reads ([ADR-1189](../adr/1189-start-page-net-free.md) §7).
The exception is recorded in KONZEPT at [E-61](../KONZEPT.md#e-61) ("Ausnahme (2026-12-14)"); everything else of the subscriptions stays at its one place.
The chart "Token use per hour" stands on the start page as well ("Exception of 2026-12-26" there, ADR-1189 §11), and both charts do so whatever `start_net_free`.
`web/tests/ui/one-place.test.tsx` checks it.
Reviews check this rule for every change of the web client: a
second rendering of the same data is a defect (REVIEW.md "Every view in one place").
The overview of a landing page and the sub-page of its full list (§12.3c) are two levels of one presentation, not two
renderings: the landing page shows the total and the first rows of that presentation, at most ten, in the page's main
order, and the sub-page is its one place in full – every row, with the search, the sort and the filters.
A row of the
overview is the row of the full list, with the same fields (a device with its state, its VMs, its notice and CPU and
memory as bars; a subscription of "Who used how much" with its bar, its reset and its top three people); "My
subscriptions" shows no rows of its list `/subscriptions/all`, only its totals.
The overview is the beginning of the list, not a second form of it: a level of one presentation, as a
total is.
No field is rendered twice on one page – "each field on one level only" above is a rule of one page –, and
what a row does not show stands in the item's detail or on the item's own sub-page.

### 12.3c Calm pages

Rule [E-70](../KONZEPT.md#e-70) of 2026-12-08, [ADR-796](../adr/796-calm-pages.md) (with the reason of every
criterion).
A page opens with a compact, easily understood, professional overview.
A long list that needs scrolling on
the page a person arrives at is a bug; the full list is shown only on request, on a sub-page with its own address.
Nothing is removed: every piece of information and every function stays reachable.
Filters are discreet.
Function and
content do not change, only the presentation.
The design of §12.3a, the navigation tree of §12.1 and the one place per
view of §12.3b stay.

A **landing page** is what a route shows when it is opened without a request for more (a navigation entry, a link, a
bookmark).
A **sub-page** is a route below it that a person opens on purpose.
A **list page** is a sub-page whose single purpose is one list.

**At most 10 entries per list** ([ADR-1516](../adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 12, ADR-796 §12).

- A list on a page that shows anything else as well has at most 10 entries, and no more than these are loaded from the Agent API.
- If there are more, one link with the total leads to the list page of this list ("Alle 137 anzeigen" / "Show all 137"), which keeps the chosen filters.
- A total the hub bounds is shown as "mehr als {n}" / "more than {n}" in that link, never as an exact number.
- Only two views have no limit of 10: a list page, which has search, filters and order (`web/src/ui/calm/FullListPage`), and a conversation.
- A list page may carry the filters and the figures that filter its one list; with those alone it is still a page whose single purpose is one list.
- A list page may also carry the actions on its own list, the one that adds an entry included, because they serve only that list; anything else (another list, figures that do not filter it, other content) makes it a mixed page.
- A control such as "50 more entries – show", "Load more", "Load all" or "Search further" exists nowhere: a list page brings further entries by itself while scrolling, and a search goes on the same way (§12.4).
- The rule holds for tables, cards, trees and lists in dialogs alike; a selection field with search is no list.
- A conversation (chat, transcript, messages) is the single purpose of its view; its older entries come while scrolling.
- The task tabs Operations, Sessions and History stand on a page that also shows the head of the task and its other tabs, so each of their lists has at most 10 entries and a list page.
- Where another section of this document still gives such a list more entries or a control for more, this rule holds.
- The rule holds for every list of the web client; the guard has no exceptions, and a new list follows the rule from its first commit.

- #: C1
  - Criterion: Every criterion holds at a desktop viewport of 1470 × 923 and a phone viewport of 390 × 844 CSS px.
    Principle 4 (360 × 640) stays the floor of the layout.
- #: C2
  - Criterion: The height of a landing page, `document.documentElement.scrollHeight` right after the page is ready and with nothing expanded, is at most 1385 px on the desktop size (1.5 screens) and at most 2532 px on the phone size (3 screens).
    Exception by the owner's decision of 2026-12-11: "My subscriptions" (`/subscriptions`) may be higher, its two charts stand one below the other in the full width (ADR-796 §8 point 6).
    The start page `/o/:org` may be higher for the same two charts (ADR-1189 §11).
    While the feature `pulls_one_page` is on, `/o/:org/pulls` may be higher on the desktop, because it holds the bars, the course over time, the figures of the setting's repositories and those of the linked pull requests: 1 742 px (ADR-1516 sections 15 to 17); on the phone it keeps the bound.
    The platform overview `/platform/fleet` and the cost overview `/o/:org/costs` may be higher on the desktop, because their charts stand one below the other in the full width (ADR-3757 point 9, 2026-12-28).
- #: C3
  - Criterion: A list on a page that shows anything else as well has at most 10 items (the direct items of `ul`, `ol`, `tbody`, `[role=list]`, `[role=rowgroup]` inside `main`), and no more than these are loaded from the Agent API.
    A list with more shows its first ten in the page's main order and one link "Alle {n} anzeigen" / "Show all {n}" with the total to its list page, which keeps the chosen filters.
    While the hub has not delivered the total, the link reads "Show all" without a number; a total the hub bounds is shown as "more than {n}".
    A list that could not be read says why, with "Try again", and never that it is empty.
- #: C4
  - Criterion: A full list has its own route below its landing page (`<landing>/<name>`), a heading, a back link to the landing page, a search, a sort, the shared `WindowedList` of §12.4 for its rows (a bounded window that moves and loads while scrolling, without a control for more and without numbered pages) and filters as in C5.
    Its state stands in the address: sort and filters in the query (`?sort=`, one parameter per filter), the search text `q` in the fragment (`#q=…`), because a query reaches the hub on a reload and a search text is usually part of a sealed name or title (ADR-796, open decision D-796-4).
    Exception: the subscription pages (the full list, usage, limits, the manager and the costs page's search by owner) keep the search text in the state of the page only (`localSearch` of `FullListPage`).
    It never stands in the address, its fragment or the history, so the search does not survive a reload there (ADR-796 D-796-4).
    The list rules of §12.4 stay; newest first, where it applies, is the default sort.
    Another order than the hub's is one of the whole list: while it is chosen, the page reads the hub's further pages one after the other.
    A list whose content the hub reads is ordered, searched and filtered by the hub (`useHubView`, `contracts/changes/LISTS-VIEWS.md`, `contracts/changes/LISTS-VIEWS-ACCOUNT.md`, `contracts/changes/LISTS-VIEWS-DEVICES.md`, `contracts/changes/LISTS-VIEWS-TIMES.md`): the log queries of a workgroup, the confirmations and the platform invitations.
    By its order alone it does so for the security activity, the passkeys, the push devices, the agents and the access of a member; the order the list has without a choice is the first one of the control.
    So it does for the unassigned entries, the VMs of a device, the sessions of a VM, the VMs and organizations of a device of the platform and the audit of an organization.
    It does so as well for the credit entries, the days and the market prices of the billing, the limits of a subscription, the earlier records of a pull request, the merged pull requests of a workgroup, and of a task the linked pull requests, the runs of the platform's own checks, the watchers, the work logs and the runs of the rules.
    In the lists the hub also searches the browser compares, searches and counts nothing, and a typed text is asked for once it rests for 300 ms.
    In the lists the hub only orders the browser does not sort for that order; a search, a filter or an order by a name stays the browser's own.
    In both the control of the order stays while the chosen view is read, and the only number the page states is the `total` the hub names for the whole list.
    A `total` the hub counts up to its bound reads "more than 10,000" above it; the passkeys and the access of a member are counted to their end, so their number is shown as it is.
    Under a search or a filter no full list states a number of its entries, neither of the hits nor "x of y", whoever searches it: not on the page, not in a notice, and not to a screen reader (`aria-setsize` is -1 and the spoken range names no total).
    A filter that stands outside the shell, such as the age of the pull requests, counts as one (`narrowedBy` of `FullListPage`).
    The browser counts none of its own, also not of a list only the browser can search because its text is sealed: E-58 lets it search and order such a list, not make up a figure of it (KONZEPT E-101).
    A limit of the page itself ("at most 2,000 pull requests") is no number of its entries either.
    A number the hub stores and delivers is no such count: a total in the introduction of a page stays under a filter, and "Waiting for your login or check" of the subscriptions (`?waiting=1`) shows the number the hub stores for that set, or none when the hub sends none.
    The progress of reading (§12.4), for example how many tasks a search has looked through so far, is no number of entries and stays.
    One polite live region of the page (`ListChange`) says each change of the search, the filters or the order, also when its words are the same as before: "The list was updated." / "Die Liste wurde aktualisiert.", or that no entry matches.
    Of a list the hub searches it says the answer to what the hub was asked, once, and nothing while a typed text waits, while the hub is asked or when the read fails.
    A hub that knows no such view refuses it; the page then reads the list as it is and shows no order, no search and no filter.
    A search text goes to the hub in the signed body of a request of its own (`POST <list>/search`), never in an address, because the log of an older hub holds the address of every request.
    A failed read of the first page says so with "Try again".
    The lists of the costs are ordered by the hub as well, by the head of a column instead of the control.
    A name the hub holds only sealed is ordered by the browser over the whole list (KONZEPT E-58): mailboxes, vault items, organizations with a KAS login or with held tasks, workgroups to be released again, the addresses of the counted subscriptions, the titles of the open steps of the start page, and the names of a task's watchers, of the persons of its work logs and of its rules.
    So it does for the conversations of an organization, the tasks of a situation by title, the people with their agents, the invitations of an organization by the heads of their table, and the own and an organization's subscriptions by name.
    Such an order applies only once every page of the list is read.
    Until then, also after a page that could not be read, the rows stand in the hub's order and the page says that the chosen one applies once the whole list is loaded.
    These lists have the hub's one order of their stored values and no other, because the hub offers no other and an order made in the browser would be computed while the page asks (KONZEPT E-101):
    the workgroups and the people of the billing stand by the amount of the last 30 days, and the open pull requests per repository and the persons of a workgroup's pull requests by a number: such a group has no time of its own, and the smallest first answers no question a person has there.
    The token prices of the billing stand in the order of the price list's document, which holds no time per price.
    The rights profiles stand by name, which is how a person looks for one.
    The outdated VMs have one order because a VM can have several holds or none, so there is no one stored time to order it by.
    The work VMs of a session stand by ID, because the hub stores the time of their newest sample and none of their creation.
    The checks of a task that wait for a device stand in the order of the queue, because a person asks there which of them comes next.
    A list without a search has no text to search: the security activity, the audit, the passkeys, the push devices and the access of a member show times, words of the client and IDs, and the audit has filters.
    Exception: the page a release is approved on (`release-sign`) and its steps have no search and no sort, because a person signs or confirms a list seen as a whole, in the order of the release text; a filtered list would hide what is signed.
- #: C5
  - Criterion: At most three filter controls are visible, the search included; every other filter is behind one control "Weitere Filter" / "More filters" that shows the number of active hidden filters.
    Every active filter is a removable chip; "Zurücksetzen" / "Reset" is offered while any is active.
    The state stands in the address as in C4.
- #: C6
  - Criterion: Detail is collapsed by default behind a disclosure: charts, explanations, per-item breakdowns, technical IDs.
    For an explanation the disclosure is the i symbol of C15.
    Deep links keep working (`?tab=`, `?show=`, `?situation=`, `?login=`), and an address that names a disclosure opens it.
    Exception: on "My subscriptions" (`/subscriptions`) the two charts are the page's main content and stand open; the list is a page of its own (§4.0 "My subscriptions", ADR-796 §2 C6 and §13).
    The same exception holds for the chart "Net free over time" on the start page of net free while the feature `start_net_free` is on (§4.0, ADR-1189 §1), and for both charts of the subscriptions and the chart of the section "GitHub quota" below them on the start page whatever that feature (ADR-1189 §11).
    It holds as well, by the owner's order of 2026-12-19, for the chart "Open pull requests over time" at the top of the open pull request overview, and on the one page below its bars (ADR-796 §10, ADR-1516 §8 and §17).
    It holds as well, by the owner's order of 2026-12-26, for the charts "Capacity over time" of the platform overview (`/platform/fleet`): open at load, closable, `?charts=` keeps the choice; the charts on the page of one device stay closed by default (§7.6, ADR-3035).
- #: C7
  - Criterion: Time for people never shows milliseconds.
    Overviews and lists show relative time ("vor 5 Min.") with the exact local date and time on demand, by keyboard and by touch, not by hover only.
    Logs (chat, terminal, audit, operations) show absolute local `HH:MM:SS`, with the date in front when not today; milliseconds only inside an opened technical detail (§12.4).
- #: C8
  - Criterion: A state is shown in a word of the interface language from the catalogs, never as the raw code (`running`, `pool`, `active`, `stopped`, `stopping`, `starting`, `pending`, `failed`, `succeeded`, `queued`, `idle`, `working`, `closed`, `error`, `unknown`, `parked`, `ready`).
    The same holds for types and actions: a label first, the code on demand.
- #: C9
  - Criterion: No UUID is visible on a landing page, in full or shortened (`xxxxxxxx-…`).
    Where a name cannot be shown, the page says in words what the thing is.
    An ID is available on demand behind a copy control ("ID kopieren" / "Copy ID").
- #: C10
  - Criterion: German addresses the person as "du" (proposed; ADR-796 D-796-1) and uses one term per thing: Task, Session, Subagent, Workgroup, Organisation, Abo, Gerät, KI-Agent (D-796-2); "ss", never "ß"; numbers, percentages and dates by locale through `Intl` ("23,5 %"), plurals through the catalogs, never "VM(s)".
    The English catalogs stay in step.
- #: C11
  - Criterion: A command or an internal code is never the only way to do something and never the only explanation: a control or a sentence first, a command at most in addition, collapsed.
    A sentence that is the only way to do something stays visible; a sentence that explains stands behind the i symbol (C15).
- #: C12
  - Criterion: The document never scrolls sideways at either size, and no box inside `main` scrolls sideways except code, terminal and Markdown blocks (`pre`, `.xterm`, `[data-testid="markdown"]`) and a box marked `data-scroll-ok` on purpose.
    A table gives its columns priorities and becomes stacked rows below `md`.
- #: C13
  - Criterion: A destructive action (remove, sign out, revoke) never stands side by side with harmless ones: it is in a separated group at the end (a divider, the danger tone) and asks for confirmation as today.
- #: C14
  - Criterion: A landing page opens with its summary: at most six figures that answer the page's main question, then the overview list.
    Exception by the owner's order of 2026-12-19: the open pull request overview opens with its chart "Open pull requests over time", and its summary follows directly (ADR-796 §10, ADR-1516 §8).
    The start page `/o/:org` is an overview only and has no overview list: its period stands in the header, its summary follows its head directly, and its own numbers follow as tiles (§4.0, ADR-3861, ADR-4707).
- #: C15
  - Criterion: A text that explains how a page, a figure, a filter or a control works is not visible on the page: it stands behind an i symbol beside the thing it explains (`web/src/ui/calm/Info`).
    It holds on every page of the web client, on landing pages, sub-pages and in dialogs.
    Visible stay headings, labels, values, states, errors and what to do about them, warnings before an action that cannot be undone or costs money, a consent, and the one sentence of an empty list.
    A state includes the reason why a control is off and what a shown figure or list leaves out.
    A consent includes who can read what a person is about to enter or send.
    In doubt one question decides: does the person need the sentence now to act correctly?
    If so it stays, as short as possible; otherwise it goes behind the symbol.
    The symbol works with mouse, touch and keyboard, has a name for screen readers and closes with Escape.
    A heading or a control has at most one symbol.
    A text that moves behind the symbol is shortened: simple words, no repetition of what the page shows already; a text nobody needs is deleted.
    A text that is itself the content a person opened, such as the security page (§10.5) or the list of assumptions (§9.3a), explains no page, figure, filter or control.
    A visible explanation that a page still has is open work and no exception; it moves in a pull request of its own.

The pages are built from the shared building blocks of `web/src/ui/calm/` (ADR-796 §3): the overview, the sub-page
shell, the filter bar, the disclosure, the time label, the state label, the name with its ID on demand, the responsive
table and the action group.
The i symbol of C15 is `Info` there; `PageHead` and `Card` take the symbol of their heading as `info`.

**Collapsible monitoring sections with a lock.**
A section or card that shows monitoring data (charts, measured values, groups of devices or VMs, usage) is the shared disclosure with a chevron and, beside it, a lock button of its own (`web/src/ui/calm/Disclosure.tsx`, `web/src/core/calm/collapse.ts`).
Its heading, its summary figures and its warnings stay in sight while it is closed; links, controls, charts and the keyboard work as without it.
It is closed while what it shows is calm and opens by itself while the page shows an existing warning or error of the hub for it; the client adds no threshold of its own.
The exceptions of C6 above and the start page's device charts (ADR-1291) stay open while calm.
The person's chevron choice stays over routine updates of the data; a new warning opens the section again.
The lock pins the state shown at the moment it is locked, open or closed: while locked, neither the chevron (by mouse or keyboard) nor a warning changes it, across live updates, navigation and reloads.
Unlocking resumes the automatic behaviour: a section with a warning opens, a calm one keeps its pinned state as the person's choice.
The locks are a non-secret preference of this browser per signed-in user (`Prefs.collapseLocks`, `agent-platform.collapse-locks.<user>`), per section and per organization or device the section belongs to, followed across the tabs of the browser.
The sections are those of `/subscriptions`, `/subscriptions/usage`, the start page `/o/:org`, `/o/:org/monitoring`, the device cards of `/o/:org/devices`, `/platform/fleet` and `/platform/fleet/:device`.

A spec of the volume suite (`web/e2e/volume/`, with its large data set) opens every route at both sizes of C1 and
checks C2, C3, C7, C8, C9 and C12 on what is visible; for C7 it fails on visible text that matches
`\b\d{1,2}:\d{2}:\d{2}[.,]\d{3}\b` or an ISO time with milliseconds, for C8 on an element whose whole trimmed text is
one of the codes above.
C2 is not checked for the landing pages of `C2_ACCEPTED` in `web/e2e/volume/calm.ts`, each
with the decision that accepts it.
For C9 the places of `C9_ACCEPTED` there - the titles of a subscription - may show one full ID as their whole text (ADR-796 §4, ADR-1892 §6c).
`web/e2e/volume/calm-allow.ts` lists the routes that do not pass yet, each with the work
package that converts it ([calm-pages-work-packages.md](../calm-pages-work-packages.md)).
The list only shrinks: a
listed route that passes fails the run and is removed in the change that made it pass, and no entry is added.
The unit test `web/tests/core/explanations.test.ts` guards C15 on the catalogs of the client in German and English, the error catalog left out, without opening a page.
It fails on a text written in `web/src/ui/` instead of a catalog, from six words on and with a sentence mark (`.`, `!` or `?`), except where no person reads it, such as an error for the console, a list of classes or a pattern.
It also fails on a catalog text that may explain something, that is not only behind the i symbol and that the data file of its area (`web/tests/core/explanations/<area>.json`) does not name.
A catalog text may explain something from six words on when it has a sentence mark, and from ten words on without one; the words of the whole text count, not those of one sentence.
Each entry of these files names why its text is visible; `open` marks an explanation that still has to move.
The file holds the exact number of its `open` entries, so a change of it stands in the diff.
Whether the named reason is right and that this number does not rise is for the review to judge.
Reviews
check the rule for every change of the web client (REVIEW.md "Calm pages").
A change that converts a page lists every
piece of information and every control the page had and the place each has afterwards.

### 12.4 Lists and time

Lists newest first (repository rule) with stable tie-breaker; chat and logs ascending.

Every list of the client is the shared windowed list (`ui/lists/WindowedList.tsx`, ADR-086 §1; a source test,
`tests/scripts/list-markup.test.ts`, allows other list markup only for fixed small lists named there): only a window
of at most `maxRows` rows is rendered (chat 150, tables 200, heavy rows fewer), in follow mode at the newest end or
anchored after a move away from it.
A row a person works in stays in the document when the window leaves it or never held it (`kept`), at the window's edge and with its own position, so no read takes it away: the full lists of "Manage subscriptions" keep the rows with an open form.
The window keeps its bound meanwhile: the rows in the document are at most the window and the kept ones.
A focused row the window left stays beside it in the same way until the focus leaves it.
The window grows past `maxRows` only where a move would drop a row in the visible part or within one height of it, and only while the end it moves to, or the focus that came there, is as near.
It does not grow for the focus that waits at the end where older rows come in: that focus goes on to the first new row and takes the view with it.
So a page that arrives after the reader went back drops no such row: where the move would, nothing moves, and its rows come when they return.
On a list page the window moves by itself while scrolling: near either end of the window the next rows are shown and the
rows at the other end are dropped, so the number of rows in the document stays bounded.
In a capped table the rows at the edges of its frame stand for the ends, also after the table was ordered anew or a row that was kept for its focus is gone.
The heads of the task list order all loaded tasks, not only the rows of the window: the window moves in that order within its bound, every loaded task can be reached, and a new order is shown from its first row on.
The tasks of a further page come in anywhere in that order.
In every list one rule holds the place when the rows change, by a page, a live row, a row that moves or goes, or a filter: the window is computed from the topmost row in view, by its key, and that row keeps its place on the screen.
Only when that row is gone, or itself moved elsewhere among the others, the nearest one that stayed takes over: the next one below, else the one above.
The topmost row is the one that begins highest on the screen in the box the rows scroll in, in whatever column it stands, and the window and the scroll offset go by the same one.
A row that stands whatever page is loaded, such as the header of a session in the chat, is never that row: older lines come in below it, and while nothing else is in view nothing is held.
A reader at the newest end stays at that end instead, and a new order, a jump to the newest rows and the first rows of an empty list start anew.
The focus that waits at the end is a state of its own: it ends with the answer to the page it asked for, at the first row of that page, also when that one stands above, or with the failure of the read.
The rows of a page are the ones behind the last known row in the order the hub sent them, whatever order or groups the list shows; a live row is no answer, and neither is a known task that comes into a further group.
After a pause, another read or a page without a row to show it asks again, and while the reader is away from the end it moves nothing and goes on when they are back.
In every list a page that brings no row behind the last loaded one is followed by the next one while the reader stays at the end: the first five at once, then one per second.
When the window reaches the loaded end and the hub has more, the list reads the hub's next page by its cursor, one page
at a time and only while the person scrolls on, never all pages in a loop.
The hub does the filter, the order or the grouping wherever it can.
The one exception is a list page whose content is sealed or whose order or searched text the hub does not have: it needs every row, so the
list then reads the further pages by itself, one request at a time, and says how many it has read.
A search in sealed texts goes on by itself while scrolling, in bounded steps, and says how far it has searched (§5.1a).
This is the one way for the whole client: there are no numbered pages and no control such as "4 812 more entries – show",
"Load more", "Load all" or "Search further"; "Jump to the newest" stays, because it leads back and brings no further entries.
The guard of this rule (`web/tests/scripts/ten-entries.test.ts` over the sources, the volume suite over the shown pages) has no exceptions.
It also finds a read without a limit on a page that shows anything else as well, and a list paged where it stands.
Two short tables name what is neither, each with its reason: the reads whose entries no list shows (names, choices of a field), and the lists that belong to the place itself.
The latter are two kinds, each shown ten at a time in its place.
What a person passes over before an act stays beside the button of that act (`ActDialog.tsx`, `ReleaseSign.tsx`, the confirmations), and the button waits until every page was opened.
The subscriptions a login or a move could not be compared with (`ui/subscriptions/NotComparedNote.tsx`) are known only to the open flow of this browser: to leave the page for a list of them would end the flow that names them.
Where no button waits for the person to have seen them - below an act that was done, and on the card of the release - conditions are a list like every other: the first ten and one link to their list page (`/github/:owner/:repo/pull/:number/all?list=passed&org=&act=`, and the step `?step=conditions` of the approval's page).
A page is shown when it arrives – its rows may land anywhere in the list (a chat ordered by time is paged by scope seq;
rows of one millisecond), so the window is always taken from the rows actually shown, never from an index of the page.
While a page is read the list says so at its end; a failed read shows its error there with "Try again" (at least
44 × 44 px), which is no control for more.
The keyboard does what scrolling does: moving the focus or the page beyond the last row shown brings the next rows.
Loading never takes the focus away, and the reading position is kept by correcting the scroll offset; rows carry
`aria-setsize`/`aria-posinset`; a polite live region announces the shown range ("Showing entries 51–200 of 4 862") after
a move of the person only, never on live inflow.
A list on a page that shows anything else as well has at most 10 entries and no window (§12.3c C3).
Every list has an id of the closed set `core/lists/ids.ts` (the volume gate measures each).
Heavy row content
(Markdown, patches, diffs, JSON) is built when its row comes within one screen of the viewport and stays while the
row is rendered; before that the row shows the first line of the text.
A large single text shows 20 000 characters at
a time ("Show more"); "Download the full text" saves it as a file made in the browser (`blob:` URL of a download
link; the CSP of §10.2 restricts fetches and embedded content, not downloads); JSON is pretty-printed before it is
clipped.

A choice that can grow with the organization is no list but a searched field, one building block in three forms (`ui/lists`):

- `Picker`: rows of its caller's own (radios, links, an access per workgroup); at most `PICKER_LIMIT` (ten) of them, a search field beyond that.
- `CheckPicker`: several names to tick, on the `Picker`.
- `PickerSelect`: the one choice of a form field; the native select up to ten options, beyond that a combobox whose choices open below it.
  Opened, it marks the chosen option where that is among the ten shown and none otherwise, so Enter alone never changes a choice; a search marks its first match, and the marked option is kept in the window while the arrow keys move it.
  A live update never moves the mark to another option: when the marked one is gone, none is marked.
  A text that reaches the closed field without a key (pasted, from a phone's keyboard) takes the place of the shown name and is searched alone.
  The choices stand in the flow of a form or dialog, so nothing cuts them off, and lie over the page in a row of filters, so the fields beside it stay in place.
  Every select of the web client whose options come from data or can be more than ten is a `PickerSelect`; a plain `<select>` is only for a closed set of at most ten.

A search ranks its matches, because only the first ten are shown: the entry whose whole text is the search first, then an entry that holds it as whole words, then one with a word that starts with it, then any other; within a rank the order of the source stays (`ui/lists/choices.ts`).
So "Team 1" can be chosen beside "Team 10" to "Team 19".
Entries of the same text are told apart by a number, counted in the order of their IDs, that is shown with the name and found by the search ("Team 1 – no. 2"); it is never a part of an ID (§12.3c C9).
A number that would give an entry the name another one really has is left out: beside an entry called "Ops – no. 1", two called "Ops" are "Ops – no. 2" and "Ops – no. 3".
The people of a mention in a prompt (ADR-906 section 9) follow both rules, and the candidates for a parent task the ranking alone, since each shows its key or number.
The custom fields of a topic in "Capture task" are rows of the `Picker` as well: at most ten at a time, and the line of the chosen ones names every field that holds a value.

Each says how many entries match, names every chosen entry while it is searched - also one the search hides - and has no control for further entries: the search narrows them.
The one dialog whose choices the hub searches, the platform candidates of §7.3, asks for the first ten matches of what is typed (`?search=&limit=10`) once the text stands for a moment; while the hub has more the note says so and names no number, and the chosen device stays chosen and named when the search hides it.
Enter in the search never sends the form around it, and Escape closes the choices of a `PickerSelect` before the dialog it stands in.

Time is shown for people, never with milliseconds (rule [E-70](../KONZEPT.md#e-70), §12.3c C7,
[ADR-796](../adr/796-calm-pages.md); until 2026-12-08 event times were `HH:MM:SS.mmm` and a relative label was only
secondary).
Event times in logs (chat items, tool calls, operations, status steps, terminal positions, audit rows,
whiteboard history) are shown as absolute local time `HH:MM:SS` (user time zone,
`Intl.DateTimeFormat().resolvedOptions().timeZone`), prefixed with the date when not today; the order of the rows
gives the order of events within one second.
Overviews and lists (task lists, notifications, members, invitations,
devices, subscriptions) show relative time ("2 min ago") with the exact local date and time on demand, reachable by
keyboard and by touch, not by hover only.
Milliseconds appear only inside an opened technical detail (the drawer of an
operation, the detail of an audit row).
The tooltip and the data table of a chart show `HH:MM:SS`.
The time formats of
the protocols (`04-crypto.md` §1) are unchanged.

### 12.5 Connectivity

Banner states: **Live**, **Reconnecting… (n s)** (SSE backoff 1 s → 30 s with jitter), **Too many open windows or
devices – the live connection waits for a free place (n s left)** (the hub refused the stream request itself with
`429 rate_limited`: the client waits its `Retry-After`, 15 s when missing or invalid, at most 300 s, and connects
again by itself; a `429` of a pull, the session key's request limit, is an ordinary "Reconnecting" that waits its
`Retry-After`, else the backoff), **Offline** (`navigator.onLine` false).
The state stands in the header as a ring with its words (live: passed, connecting: working, reconnecting and the wait for a free place: waiting, offline: failed), not as a strip across the page; a polite live region announces each change of the state, not the seconds of a countdown.
Writes are not queued offline: send buttons show "Offline" and retries re-use
the same IDs (idempotent, `03-api.md` §1).
After reconnect the client pulls all cursors before showing "Live".

One live stream per browser profile (`core/net/shared.ts`): the tabs of a browser profile share one `GET /v1/stream`
per user and query (the query without `cursors`: org, watched browsers with their bandwidth, monitoring).
The leader
is the tab that holds the query's Web Lock (`navigator.locks`); it reads the stream and relays every frame and
heartbeat over a BroadcastChannel of the same name.
The other tabs wait in the lock's queue and read the relayed
frames.
Like a stream of the hub, a relayed stream begins with `hello`: a tab that joins reads no frame before its
`hello` (frames relayed meanwhile are pulled or reloaded on it; heartbeats and the leader's wait reach it), and gets
a replay of the leader's newest `hello`: its heads raised by every `event` frame relayed
since, its `hub_time` moved forward by the time since the leader got it (the joining tab's hub clock offset is the
leader's).
In every tab, a `hello` head below a cursor moves the cursor back only when the hub's own head, read with
a pull from that cursor, is below it too (a restored hub): a relayed or replayed `hello` can be older than a cursor
that came from a pull to the hub head (seqs never sent as frames, frames dropped before a `resync`, or another tab's
pull - the tabs of a profile share the stored cursors).
Every tab keeps its own cursors, repairs its own gaps and
loads its own data from the hub; only frames travel between tabs.
The leader's state reaches every tab (a wait to
reconnect with its time and its kind: a refused stream request, or any other failure), so all tabs show the same
banner.
A channel that stops for good (an expired or revoked session key, a forbidden or unknown org) gives the
stream up instead of passing its error on: a leader releases the lock, a follower leaves its queue, and the next tab
streams with its own session key - tabs can hold different keys - and meets its own refusal and renewal prompt if its
key is no better.
When the leader's channel stops (sign-out, org switch, another query), its page unloads, crashes or
is frozen, the lock goes to the next tab, which reconnects at once as the leader, also when it was waiting to reconnect; only the
wait after a refused stream request is kept, so the new leader asks the hub again when its `Retry-After` is over, and
it passes that wait on: every tab, also one that joins meanwhile, shows "Too many open windows or devices" with the
remaining time and connects when it is over.
A frozen tab asks
for no lock and opens no stream until it resumes.
A tab that switches the org stops its stream before it opens the
next one.
Without Web Locks or BroadcastChannel each tab opens its own stream.

### 12.6 Error pages

Not found, forbidden (without revealing existence), blocking crypto/log errors (§11), session expired, hub
unavailable (`503`), unsupported browser (missing WebAuthn, X25519/Ed25519 in WebCrypto, or `fetch` streaming) with the
list of supported browsers.

### 12.7 Browser support and manual checklist

Automated: Chromium (desktop and mobile emulation: Pixel 7 and iPhone 15 profiles) with the CDP virtual authenticator
(`hasPrf: true` and `false`).
Manual checklist per release (no virtual authenticator available): Safari macOS and iOS
(iCloud Keychain passkey with PRF, registration, login, recovery, terminal view, countdown), Firefox desktop
(registration with a security key, login, chat), Chrome Android (Google Password Manager passkey); in Safari and
Firefox also that a changed lazy chunk or stylesheet is refused (§10.2, automated in Chromium only).
Results recorded in
`docs/platform/manual-checks/<version>.md`.

### 12.8 Community

The community screen (`/community`) with the full list of its muted users (`/community/mutes`), its navigation entry with the unread badge, the settings section "Account" and
the background job are specified in `14-community.md` §6 (KOR-26, ADR-069).
The badge shows the hub's unread count,
the message menu the hub's actions of the message and the first-post notice the hub's `posted`; the client computes none
of them (`14-community.md` §4.2).

### 12.8a Support release (ADR-096, KOR-56)

- **Workgroup settings, section "Support"** (admins and writers of the workgroup, `OrgState.canRelease`): whether the
  workgroup is released to DFX support (read or write, since when), the current support persons by name
  (`GET /v1/orgs/{org}/support`), and before a release the texts of ADR-096 §5: what support then sees (every task,
  conversation and the whiteboard, also earlier ones, and technical IDs of the members; with write: writing in
  existing tasks), that what support read stays read after a revocation (idea 30), and that tasks on DFX devices are
  processed there in clear independently of this release (A7).
  Release, change read ↔ write, revoke – each one
  batch (`support_grant` with the wraps of every epoch the browser holds to every person of the roster of the
  verified platform log and the `support.info` event; `support_revoke` with `rotate` and the wraps of the new epoch).
- **Support area** (`/support`, only for a person of the support roster of the verified platform log): the releases
  (`GET /v1/support/releases`, 100 at a time while the list is scrolled) with the names of `support.info`, a read-only workgroup view (tasks, conversation)
  and, with a write release, the composer of an existing task.
  "Show all" of a row of the conversation leads to a list page of the support area, since a support person can read no page of the organization: the files of a run at `/support/:org/:wg/:task/sessions/:session/files`, the result of an operation at `/support/:org/:wg/:task/operations/:operation/result` (`SupportListScreens.tsx`).
  They are the lists of the task page, read with the person's own keys, and end with the release like the conversation.
  The view refreshes by polling (no org live channel), a defect against [E-105](../KONZEPT.md#e-105).
- **Members see support:** support authors as "Support <Name>", support persons in the audit view as
  "Support <Name> #XXXX", the notifications `support.release`, `support.access`, `support.people`.
- **Background jobs** (§11): catch-up offers the support slots of released workgroups (keys from the verified platform
  log); the owed-rotation job rotates released workgroups the hub lists in `rotation_pending` after a person left.

### 12.8b Production logs (ADR-775, LOKI-01)

- **Workgroup settings, section "Production logs"** (readers of the workgroup; the switch only for admins of the
  organization): whether the workgroup's sessions may query the production logs through the hub and since when,
  whether the platform holds a login at the log store, and the record of the workgroup's log queries newest first -
  per query its text, start, outcome, number of entries and task by its title, never a log line (`GET /v1/workgroups/{wg}/logs`,
  paged with `before`; `PUT /v1/workgroups/{wg}/logs {enabled}`; `web/src/core/wg-settings/productionLogs.ts`).
  The section shows the newest ten and "Show all {n}" with the hub's total to `/o/:org/w/:wg/settings/logs`, which reads on while it is scrolled.
  That page has the orders newest and oldest first, a search in the text of the queries and the filter "Outcome" / "Ergebnis" (running, successful, invalid query, error of the log store, timed out), all the hub's (§12.3c C4).
  The
  answer also carries who released the workgroup and each query's time range, limit and direction; the agent tool
  shows them with `agent-platform wg logs --wg <id> [--on|--off|--before <next_before>] [--limit <n>]`.

### 12.8c Auto-merge of a workgroup (ADR-695 §10)

- **Workgroup settings, section "Auto-merge"** (readers of the workgroup; the switch and the account only for admins
  of the organization; `ui/screens/wg-settings/AutoMergeSection.tsx`, `core/wg-settings/autoMerge.ts`): whether the
  platform may merge pull requests of the workgroup and since when, a warning while it is on without a merge account
  (nothing merges then), "Switch auto-merge on/off", and the merge account - a select of the company accounts the hub
  lists for the workgroup (`choices`, as for the default GitHub identity), "No merge account", and an account the hub
  names but does not offer here shown as such.
  `GET /v1/workgroups/{wg}/auto-merge` reads `{enabled, identity_id,
  set_by, set_at}`; every change sends both values with `PUT /v1/workgroups/{wg}/auto-merge {enabled, identity_id}` and
  shows the answer; a refusal is shown in words.
  Readers see the state and the account's name without a control.
  The
  agent tool shows and sets the same with `agent-platform wg auto-merge --wg <id> [--on|--off] [--identity <id> |
  --no-identity]`.

### 12.8d The hub leads the pull requests of a workgroup (ADR-1417, addendum of 2026-12-28)

- **Workgroup settings, section "Hub leads pull requests"** next to "Auto-merge" (readers of the workgroup; the switch
  only for admins of the organization; `ui/screens/wg-settings/HubLeadsSection.tsx`, `core/wg-settings/hubLeads.ts`):
  whether the hub leads the pull requests of the workgroup, and since when; a setting never set reads off without a
  time.
  `GET /v1/workgroups/{wg}/hub-leads` reads `{enabled, set_by, set_at}`; a change sends
  `PUT /v1/workgroups/{wg}/hub-leads {enabled}` and shows the answer; a refusal is shown in words.
  Readers see the state without a control.
  The agent tool shows and sets the same with `agent-platform wg hub-leads --wg <wg_id> [--on|--off]`.

### 12.9 UI health (early warning, ADR-086 §5)

`core/monitoring/longtasks.ts` counts main-thread blocks over 200 ms (`PerformanceObserver('longtask')`; where the
browser lacks it, the lateness of a 1 s timer; hidden pages and gaps over 60 s are ignored) per view type of
`contracts/enums/ui-views.json` (`core/monitoring/views.ts` maps the route pattern and tab to it; anything else is
`other`) – never an ID, a path or content.
Per view: `count`, `blocked_ms`, `max_bucket` (index into the contract's
`buckets_ms`).
At most once an hour and only when something was counted (checked every minute and on page hide) it
sends `{version, views}` to `POST /v1/telemetry/ui` with a plain `fetch` (`credentials: 'omit'`, `keepalive`), without
a signature; `version` is `config.version`.
A failed report keeps its counters (clamped to the contract's limits);
the time of the last report and unsent counters are kept best effort in `localStorage` on page hide.
It starts once
after the configuration check (`ui/app/boot.tsx`).

## 13. Test hooks

- `data-testid` convention: `<screen>.<element>[.<qualifier>]`, lowercase kebab parts, e.g. `invite.create-passkey`,
  `countdown.digits`, `countdown.step.vm-ready`, `chat.composer.send`, `terminal.viewport`, `members.invite.submit`.
  IDs are part of the contract with the E2E suite; renaming needs the E2E change in the same PR.
- No test-only code paths in production builds: no `import.meta.env.MODE === 'test'` branches in `src/`; test
  configuration only through the public config and the hub test server.
  A build check fails if the production bundle
  contains the string `__TEST__` or exposes globals on `window`.
- Coverage: `src/core` and `src/ui` 100 % lines/branches in Vitest alone; whole `src` 100 % lines merged from
  Vitest and Playwright (monocart), branches merged outside `src/core` and `src/ui` (whose branches count from Vitest
  alone, decision WEB-03 18), gate details in `07-testing.md`.
- Playwright coverage per screen (web-level specs; full-chain scenarios in `07-testing.md`): invitation (user/platform,
  PRF/no PRF, cancel variants), login/unlock, recovery, passkey add/remove, first task countdown (on time, delayed,
  offline), chat and controls, read-only rights, terminal follow/history, whiteboards and notify, notifications, members/rotation batch, workgroups, devices, GitHub connect,
  model settings, monitoring, audit, platform invites, security page, CSP-violation listener on every page, mobile
  viewports.
