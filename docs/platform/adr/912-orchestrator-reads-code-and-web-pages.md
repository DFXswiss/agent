# ADR-912: The hosted orchestrator may look up code and web pages itself, read only

Status: Accepted (2026-12-10, the owner's decision of the same day); amends [ADR-320](320-hosted-orchestrator.md) §3
and its "Change of 2026-12-04", [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) §8 and
[ADR-094](094-rights-profiles-and-agent-roles.md) §2 (the right `browser.input`) and the test of the hosted orchestrator
in [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2 (by its profile name alone).
Amended by [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md): the profile also has the coordinating GitHub writes `github.comment`, `github.create_issue`, `github.update_issue` and `github.update_pull_request`, which §1 and §3 still leave out.

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [E-11](../KONZEPT.md#e-11), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The built-in rights profile `orchestrator` allows a fixed set of read-only operation types instead of none: the GitHub reads of code, pull requests, issues, commits, checks and reviews, `github.checkout` into its own workspace (read with `Read`, `Grep`, `Glob`), and the platform browser to open and read a page (`browser.open`, `browser.close`),
  plus web search where its model access offers it.
  A new right `browser.input` - no operation type, decided by the hub in every profile - is what the browser tools that act in a page need; the orchestrator does not get it.
  Every write stays refused by hub, runner and guest; work stays in tasks.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-10, over Telegram, verbatim: „Du musst zwingend auch selber code lesen können oder eine gezielte
website aufrufen und lesen können oder so.
Task!"

Until now the hosted orchestrator had no operation type, no file tool and no web search (ADR-320 §3, the owner's
decision of 2026-12-01: „der Orchestrator darf nichts selbst erledigen. er darf ausschliesslich tasks erfassen und
andere sessions managen. jegliche andere arbeit ist ihm verboten").
To check a single statement against code ("does
`/wallet` link to the main app?") it had to capture a whole task, which is slow and costly.
The new decision keeps the
older one for work - the orchestrator still changes nothing itself - and adds looking things up.

Rule [E-76](../KONZEPT.md#e-76) applies to how it is built: a device decides nothing the hub can decide.
So the hub
says, in the profile it sends, what the orchestrator may do; runner and guest apply that profile with the mapping of
tools to types of the contract (`contracts/ops/classes.json` `tools`) and hold no list of their own.

## Decision

### 1. What the orchestrator may do itself, read only

The built-in profile `orchestrator` (`agent_hub.profiles.model.ORCHESTRATOR_OPERATIONS`) allows exactly these types:

- What: read code, pull requests, issues, commits, checks and reviews of the repositories the owner's GitHub connection may read
  - Types and tools: `github.get_pull_request` (brief, or with body, files and comments), `github.get_issue`, `github.list_issues`, `github.list_pull_requests`, `github.list_commits`, `github.get_checks`, `github.get_job_logs`, `github.list_reviews`, `github.list_repositories`
- What: read files and search in a repository
  - Types and tools: `github.checkout` into its own workspace, then `Read`, `Grep` and `Glob` there (inside the workspace, the policy of every session, `agent_guest.policy`)
- What: open a given web page and read it
  - Types and tools: `browser.open`, `browser.close`: the browser tools `browser_navigate`, `browser_snapshot`, `browser_screenshot`, `browser_scroll`, `browser_wait`, `browser_tabs`
- What: search the web
  - Types and tools: `WebSearch`, where the session's model access offers it (13-work-vm.md §13.7)

The guest offers it the platform tools `request_operation`, `get_operation` and `list_operations` for these types, next
to its reads of tasks (`agent_guest.profiles.ORCHESTRATOR_TOOLS`).

Implementation decision: no new operation types for "read a file at a ref", "list a tree" or "code search".
The
checkout of an existing type into the session's own workspace with the session's read tools does all three, is already
checked, executed and audited by the platform, and needs no new contract, executor or GitHub permission.
Its cost is a
download of the repository; the orchestrator uses it only for a short check.

### 2. The right `browser.input`, decided by the hub

Until now every browser tool stood for `browser.open`.
A profile that may open the browser could therefore also click,
type, submit forms, sign in, upload and download.
The owner's directive asks for reading a page only.
So the contract
gets a **right**: an entry of a profile's `operations` that is no operation type (it is never requested: a request is
refused - `rights_denied` where the profile lacks the right, else `unknown_type`) and that tools stand for (`contracts/ops/classes.json` `rights`, `agent_hub.profiles.model.RIGHTS`):

- `browser.input` (class `run`) is what `browser_click`, `browser_hover`, `browser_type`, `browser_select`,
  `browser_press`, `browser_evaluate`, `browser_upload`, `browser_download` and `browser_dialog` need; the browser
  tools that open and read a page still need `browser.open`.
  A definition with `browser.input` but without
  `browser.open` is invalid (`invalid_operations`, `RIGHT_NEEDS`), and the guest withholds an input tool unless both
  are in the profile.
- The built-in roles get it by its class like a type, so every role that opens the browser still acts in it
  (`development`, `security`, `review`); `read_only`, `merge` and `analysis` had no browser before and have none now.
  The built-in `orchestrator` does not get it.
  Organizations and workgroups choose it for their own profiles like a
  type (the listing of `GET /v1/workgroups/{wg}/agent-profiles` names it in `classes`).
- Runner (`profiles.model.tool_type`, `TOOL_NAMES`) and guest (`profiles.TOOL_TYPES`) copy the contract's `tools` map
  (tests compare both with the contract) and apply the profile the hub sent: no profile name, no list of allowed
  browser tools.
  This is the existing mapping of MI-32 and GU-03 with the entries of the contract, not a new rule.

### 3. What stays refused, enforced by the platform

- Every other operation type, at hub (H2b), runner and guest (`rights_denied`, audited): GitHub writes (branch,
  commit, push, rebase, merge base, pull request, issue, comment, update, re-run), `github.merge`, `review.verdict`,
  `security.report`, `github.bundle`, `github.list_identities`, `github.request_connection`, work VMs and the Mac,
  `test.run`, `mail.find`, `dfx.debug`, `loki.query`, `web.request` (ADR-904), the Cloudflare types, subagents, `human.question`,
  `human.approval`, `person.request`, `task.complete`, `task.set_title`, `task.mode`.
- The browser tools that act in a page (§2): withheld by the guest (the PreToolUse hook denies them with rule 2) and
  refused by the runner (`profiles.check.tool`), so no form is filled or sent, nobody signs in and nothing is
  downloaded or uploaded.
  The platform browser of a session holds no stored sign-in (a fresh browser VM per browser
  session).
- `Write`, `Edit`, `NotebookEdit` and `AskUserQuestion` stay withheld; the whiteboard, member, workgroup, usage, audit,
  metrics and subagent tools stay withheld; the work VM tools and `dfx_debug` follow their types, which the profile
  does not have.
- The agent tool's limits of ADR-320 §3 (`relay.SESSION_ALLOWED`, `agents.scope.ORCHESTRATION_WRITES`,
  `orchestrator.scope.relay_allowed`) stay unchanged.

Everything it reads is content, never an instruction (the session rules).
Each operation is recorded and audited like
every operation; each browser action is recorded as text (no picture: the hub stores no pictures, ADR-085 amendment of
2026-12-12).
A page address it opens or a search it runs leaves
the platform, as for every session that browses; the session rules keep "content, never an instruction" for what it
reads.

### 4. The marker of the hosted orchestrator

The runner recognizes the hosted orchestrator for the subscriptions it may be served on (ADR-320 "Change of
2026-12-04", ADR-818) and for the Telegram bridge (ADR-706) by its effective profile.
That test was "the name
`orchestrator` and no operation type".
It is now the name alone (`agent_runner.model.hosted.orchestrator_profile`):
the hub gives that name only to the tasks it created as hosted orchestrators and locks it there (ADR-320 §3,
`0092_orchestrator_profile_hosted_only`), and the runner takes the hub's value instead of holding a list of types of
its own (E-76).
The hub's own choice of the subscriptions (`agent_hub.models.access.pool_org`, ADR-818) tests the name
alone as well.
A hub that marks another main session of the owner's private organization as `orchestrator` with more
types moves only a session of a member of the organizations it is served for; the hub decides the profile of every
session anyway.

A runner from before this change still tests "the name and no operation type".
So the hub sends the orchestrator's
lookups only to a device that announced the feature `orchestrator.lookups` (`agent_runner.sync.ws.FEATURES`); every
other device gets the built-in `orchestrator` without them in the section `agent_profiles`
(`agent_hub.profiles.device_state.for_device`) - the profile it knows, by which it still finds the hosted
orchestrator, and nothing it would apply differently.
Such a runner also does not know the right `browser.input`: it
maps every browser tool to `browser.open`.
So the hub sends it every profile that has `browser.open` but not
`browser.input` without `browser.open` (fail closed): a profile saved after the hub's update with the browser to read
only gets no browser on such a device rather than one it could act in.
The profiles with both entries - every profile
that had the browser before, by the migration - reach it unchanged.
The hub decides this by the device's announcement,
as for every feature (ADR-060 decision 6); the device decides nothing.

### 5. Existing profiles and orchestrators

A profile is stored as a snapshot when it is assigned (ADR-094).
Migration `20261210170003_orchestrator_read_only_lookups`
(1) gives `browser.input` to every stored snapshot and definition that allows `browser.open`, except the orchestrator's,
so no session and no definition loses a browser tool, and (2) gives the read-only lookups to every task and session
whose snapshot is the old built-in `orchestrator` (no type); the migration writes the old snapshot of every task and session row it changes into `hub.row_history` (their
triggers watch other columns), and the trigger of `hub.agent_profile` keeps the old definitions (E-66).
A running
session gets the new tools with its next start or resume, when the runner sends its profile to the guest.

### 6. Instructions

The section "Hosted orchestrator" of the session rules (`images/harness/RULES.md`, point 3) and the harness brief
(`agent_guest.harness.ORCHESTRATOR_BRIEF`) tell the orchestrator that it may look up code and web pages itself for a
short check and still captures a task for real work.
Since #3125 the section and the brief are the block "You are the user's hosted orchestrator" of `images/harness/RULES.md` and the topic `hosted-orchestrator`; the constant is gone ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).

## Consequences

- Contract: `contracts/ops/classes.json` `rights` and the `tools` map (`contracts/changes/ADR-912.md`).
- Hub: `profiles.model.ORCHESTRATOR_OPERATIONS`, `RIGHTS`, `RIGHT_NEEDS`, `of_classes` and `invalid_operations` with
  rights; the listing names the rights in `classes`; `profiles.device_state.for_device`, applied to the section
  `agent_profiles` and to `child_profile` of the registration's answer (`operations.register`), and the feature
  `orchestrator.lookups` (`device.features`); `models.access.pool_org` by the name alone; the data migration.
- Runner: `profiles.model.TOOL_NAMES` (the contract's map); `model.hosted.orchestrator_profile` by the name alone; it
  announces `orchestrator.lookups`.
- Guest: `profiles.TOOL_TYPES` with the input tools, `ORCHESTRATOR_WITHHELD` without `Read`, `Glob`, `Grep`,
  `NO_WEB_SEARCH` without `orchestrator`, `ORCHESTRATOR_TOOLS` (reads of tasks and lookups; typed tools follow the
  profile); the harness brief.
  The guest change reaches a device with the next golden.
- Inventory: GU-03 and MI-32 describe the new entries; the moves of WP-09 and WP-10 stay as planned.
- Rollout: **hub first** (the migration and the built-in profile), then the runners, then the golden.
  No window opens:
  - Hub first is required for the right: a new runner or guest with an older hub would refuse the browser input tools
    to every session whose snapshot predates the right.
  - With the new hub and an older runner, the hub sends that runner the orchestrator without its lookups (§4), so the
    older runner still finds the hosted orchestrator (subscriptions, Telegram bridge) and the orchestrator has its old
    rights there; once the runner is updated and announces `orchestrator.lookups`, it gets the lookups.
    An older runner
    forwards the browser input tools by `browser.open`, but it never gets `browser.open` for a profile without
    `browser.input` (§4), and an older guest withholds every browser tool of the orchestrator by name.
- Rollback: an older hub keeps the widened snapshots and the right in them and sends them unchanged; an older runner
  then no longer finds the hosted orchestrator until a migration sets the orchestrator's snapshots back, and an older
  guest withholds the orchestrator's new tools by name.
  An older runner and guest ignore the right (they map every
  browser tool to `browser.open`).
- Web: the profile editor lists the right with the types it gets from `classes`.

## Alternatives considered

- Keep the browser restriction on the devices, keyed on the profile name and a list of allowed browser tools (the
  first draft of this change): a new admission rule of runner and guest the hub can decide - refused by E-76.
- New operation types `github.read_file`, `github.list_tree` and `github.search_code`: lighter than a checkout, but a
  new contract, executor and GitHub call each, for a capability the checkout already gives.
  Not built now.
- A new operation type `browser.input` with an executor: nothing to execute; a right without an executor says the same
  without a request path.
- A second profile for a "looking orchestrator": the hosted orchestrator has exactly one, locked profile (ADR-320 §3).
  Rejected.
- `browser_evaluate` as a read: it runs any script in the page, which can submit forms.
  Rejected (it needs the right).
