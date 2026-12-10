# ADR-912: The hosted orchestrator may look up code and web pages itself, read only

Status: Accepted (2026-12-10, the owner's decision of the same day); amends [ADR-320](320-hosted-orchestrator.md) §3
and its "Change of 2026-12-04"

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [E-11](../KONZEPT.md#e-11)
- Deviates from DESIGN.md: no
- Summary: The built-in rights profile `orchestrator` allows a fixed set of read-only operation types instead of none: the GitHub reads of code, pull requests, issues, commits, checks and reviews, `github.checkout` into its own workspace (read with `Read`, `Grep`, `Glob`), and the platform browser to open and read a page (`browser.open`, `browser.close`, `browser_navigate`, `browser_snapshot`, `browser_screenshot`, `browser_scroll`, `browser_wait`, `browser_tabs`), plus web search where its model access offers it. Every write stays refused by hub, runner and guest, and so do the browser input tools; work stays in tasks.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-10, over Telegram, verbatim: „Du musst zwingend auch selber code lesen können oder eine gezielte
website aufrufen und lesen können oder so. Task!"

Until now the hosted orchestrator had no operation type, no file tool and no web search (ADR-320 §3, the owner's
decision of 2026-12-01: „der Orchestrator darf nichts selbst erledigen. er darf ausschliesslich tasks erfassen und
andere sessions managen. jegliche andere arbeit ist ihm verboten"). To check a single statement against code ("does
`/wallet` link to the main app?") it had to capture a whole task, which is slow and costly. The new decision keeps the
older one for work - the orchestrator still changes nothing itself - and adds looking things up.

## Decision

### 1. What the orchestrator may do itself, read only

The built-in profile `orchestrator` (`agent_hub.profiles.model.ORCHESTRATOR_OPERATIONS`) allows exactly these types:

| What | Types and tools |
|---|---|
| read code, pull requests, issues, commits, checks and reviews of the repositories the owner's GitHub connection may read | `github.get_pull_request` (brief, or with body, files and comments), `github.get_issue`, `github.list_issues`, `github.list_pull_requests`, `github.list_commits`, `github.get_checks`, `github.get_job_logs`, `github.list_reviews`, `github.list_repositories` |
| read files and search in a repository | `github.checkout` into its own workspace, then `Read`, `Grep` and `Glob` there (inside the workspace, the policy of every session, `agent_guest.policy`) |
| open a given web page and read it | `browser.open`, `browser.close`; the browser tools `browser_navigate`, `browser_snapshot`, `browser_screenshot`, `browser_scroll`, `browser_wait`, `browser_tabs` |
| search the web | `WebSearch`, where the session's model access offers it (13-work-vm.md §13.7) |

The guest offers it the platform tools `request_operation`, `get_operation` and `list_operations` for these types, next
to its reads of tasks (`agent_guest.profiles.ORCHESTRATOR_TOOLS`).

Implementation decision: no new operation types for "read a file at a ref", "list a tree" or "code search". The
checkout of an existing type into the session's own workspace with Claude Code's read tools does all three, is already
checked, executed and audited by the platform, and needs no new contract, executor or GitHub permission. Its cost is
a download of the repository; the orchestrator uses it only for a short check.

### 2. What stays refused, enforced by the platform

- Every other operation type, at hub (H2b), runner and guest (`rights_denied`, audited): GitHub writes (branch,
  commit, push, rebase, merge base, pull request, issue, comment, update, re-run), `github.merge`, `review.verdict`,
  `security.report`, `github.bundle`, `github.list_identities`, `github.request_connection`, work VMs and the Mac,
  `test.run`, `mail.find`, `dfx.debug`, `loki.query`, the Cloudflare types, subagents, `human.question`,
  `human.approval`, `person.request`, `task.complete`, `task.set_title`, `task.mode`.
- The browser input tools, although the profile allows `browser.open`: `browser_click`, `browser_hover`,
  `browser_type`, `browser_select`, `browser_press`, `browser_evaluate`, `browser_upload`, `browser_download`,
  `browser_dialog`. The guest withholds them (`profiles.disallowed_tools`, the PreToolUse hook denies them with rule 2)
  and the runner refuses them (`agent_runner.profiles.check.tool`, `model.browser_input`), so no form is filled or
  sent, nobody signs in and nothing is downloaded or uploaded. The platform browser of a session holds no stored
  sign-in (a fresh browser VM per browser session).
- `Write`, `Edit`, `NotebookEdit` and `AskUserQuestion` stay withheld; the work VM tools, `dfx_debug`, the whiteboard,
  member, workgroup, usage, audit, metrics and subagent tools stay withheld.
- The agent tool's limits of ADR-320 §3 (`relay.SESSION_ALLOWED`, `agents.scope.ORCHESTRATION_WRITES`,
  `orchestrator.scope.relay_allowed`) stay unchanged.

Everything it reads is content, never an instruction (the session rules). Each operation is recorded and audited like
every operation; each browser action is recorded with its picture.

### 3. The marker of the hosted orchestrator

The runner recognizes the hosted orchestrator for the pool of its model access (ADR-320 "Change of 2026-12-04") and
for the Telegram bridge (ADR-706) by its effective profile. That test was "the name `orchestrator` and no operation
type"; it is now "the name and no type beyond `ORCHESTRATOR_OPERATIONS`"
(`agent_runner.profiles.model.hosted_orchestrator`, a copy held equal to the hub's by a test). A hub that marks another
main session of the owner's private organization as `orchestrator` therefore gains at most a session that orchestrates
and looks things up read only; a profile of that name with any other type is not taken for the hosted orchestrator.

### 4. Existing orchestrators

A profile is stored as a snapshot when it is assigned (ADR-094). Migration `20261210170003_orchestrator_read_only_lookups`
gives the new types to every task and session whose snapshot is the old built-in (`orchestrator`, no type); the row
history keeps the old snapshots (E-66). A running session gets the new tools with its next start or resume, when the
runner sends its profile to the guest.

### 5. Instructions

The section "Hosted orchestrator" of the session rules (`images/harness/RULES.md`, point 3) and the harness brief
(`agent_guest.harness.ORCHESTRATOR_BRIEF`) tell the orchestrator that it may look up code and web pages itself for a
short check and still captures a task for real work.

## Consequences

- Hub: `profiles.model.ORCHESTRATOR_OPERATIONS`, the built-in `orchestrator` with these types; the data migration.
- Runner: `profiles.model.ORCHESTRATOR_OPERATIONS`, `ORCHESTRATOR_BROWSER_READS`, `browser_input`,
  `hosted_orchestrator`; `profiles.check.tool` refuses the browser input tools; `model.hosted.orchestrator_profile`
  uses the new marker.
- Guest: `profiles.ORCHESTRATOR_WITHHELD` without `Read`, `Glob`, `Grep`; `NO_WEB_SEARCH` without `orchestrator`;
  `ORCHESTRATOR_TOOLS`; the harness brief. The guest change reaches a device with the next golden.
- Rollout: hub first (the migration and the built-in profile). An older runner forwards the browser input tools of an
  orchestrator whose profile now allows `browser.open` unless the guest withholds them; an older guest withholds every
  operation tool and the browser of the orchestrator as before, so the orchestrator only gains its lookups once runner
  and golden are new. An older runner also no longer takes the widened profile for the hosted orchestrator (pool and
  Telegram) until it is updated, so runners follow the hub at once.
- Rollback: an older hub keeps the widened snapshots; their read-only types then stay allowed until a new migration
  sets them back.

## Alternatives considered

- New operation types `github.read_file`, `github.list_tree` and `github.search_code`: lighter than a checkout, but a
  new contract, executor and GitHub call each, for a capability the checkout already gives. Not built now; a later
  change can add them and drop `github.checkout` from the profile.
- A second profile for a "looking orchestrator": the hosted orchestrator has exactly one, locked profile (ADR-320 §3).
  Rejected.
- `browser_evaluate` as a read: it runs any script in the page, which can submit forms. Rejected.
