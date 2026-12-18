# ADR-1695: Only the hub talks to GitHub; a session's direct GitHub access is refused

Status: Proposed (2026-12-18); amends [ADR-059](059-work-vm-on-request.md) (the work VM allows everything except what the hub's rules refuse) and the harness rules of [ADR-1051](1051-github-budget-shared-across-the-executors.md) (a session never spends GitHub's quota on its own).

- [KONZEPT](../KONZEPT.md): [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: Sessions ask only the hub for GitHub; the hub (with the central executor that runs the `github.*` operations for it) is the only party that talks to GitHub, with its own budget, cache and reserve.
  The hub names the direct accesses in the device state (`github_rule`), and the runner refuses a `workvm_exec`, `workvm_browse`, `test.run` or `browser_navigate` that would reach GitHub directly, before anything runs, with `params_invalid` and a sentence that names the operations to use instead.
  The harness rules forbid every direct access, also anonymous ones and fallbacks, and ask the session to report a missing hub capability instead.
  Behind the switch `github_hub_only` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

## Order of 2026-12-18

In the words of the order, given through the agent of a member as an owner directive: "agents must ONLY ask the hub.
Only the hub may communicate with GitHub, efficiently.
Stop all direct GitHub interaction incl gh, API, git remotes and anonymous fallback from agents, runners and VMs."
The order also asks to map the paths, to provide missing hub operations, to centralize caching, to deduplicate concurrent reads, to batch and reserve quota before exhaustion, and to allow no direct fallback.

## Context

### Where GitHub is reached today

- Path: the `github.*` operations of a session
  - Who talks to GitHub: the central executor, with the identity the hub resolved (ADR-078, ADR-628)
  - Mediated by the hub: yes; the hub registers and admits each one (H1 to H6) and merges the budgets (ADR-1051)
- Path: the hub's own reads of the core repositories, the keeper, the outcome reads and auto-merge
  - Who talks to GitHub: the hub (ADR-1137, ADR-1316 P8 and P9)
  - Mediated by the hub: yes
- Path: the CI controller (`agent_runner.ci`)
  - Who talks to GitHub: a runner device, with the App's installation token
  - Mediated by the hub: budgets only (ADR-1051 section 6); the move to the hub is tracked in `runner-coordination-inventory.md`
- Path: a command in the work VM (`workvm_exec`) and the command of `test.run`
  - Who talks to GitHub: the session, directly, with full internet through the device's tunnel
  - Mediated by the hub: no, before this decision
- Path: `workvm_browse` and the platform browser
  - Who talks to GitHub: the session, directly, through a browser in a VM
  - Mediated by the hub: no, before this decision
- Path: `web.request` with an agent vault item
  - Who talks to GitHub: the central executor, with the item's token, to the address its owner stored
  - Mediated by the hub: registration only; the Ready, label and review rules read its facts (ADR-1145, ADR-1298)
- Path: the laptop bridge (`host.exec`)
  - Who talks to GitHub: the owner's laptop
  - Mediated by the hub: the bridge refuses the known credential tools, and the harness rules forbid GitHub there
- Path: the web client
  - Who talks to GitHub: nobody; it reads only the Agent API (CONTRIBUTING.md, "Priority 1 owner rules")
  - Mediated by the hub: yes

### What the hub already does for the quota

- One budget per identity and resource across the executors, with lanes: writes never meet GitHub's 0, reads keep a write reserve, background work only the rest (ADR-1051).
- A read of the same token and URL that is already on its way is joined, not sent again (`quota.Flights`, ADR-798; `tests/platform/runner/github/test_adr798_budget.py::test_the_same_read_at_the_same_time_is_sent_once`).
- Answers are kept: an object named by its SHA is never asked again, everything else is asked with `If-None-Match`, whose `304` GitHub does not count (ADR-370 section 2).
- One read token per installation and repository, GraphQL brief reads and batched rounds (ADR-809, #1052).
- The replay of the busiest measured hour holds every write and, after #1052, every read of today's load (`tests/platform/runner/github/test_adr1051_replay.py`).

A session that calls GitHub itself spends none of this: its requests go out from the shared egress of the device's tunnel, anonymously or with a token of its own, outside the budget, the cache, the audit of the operations and the Ready, label and review rules.
And the capability it needed stays unknown to the hub.

## Decision

### 1. The hub names the direct accesses

- `agent_hub.sessions.github_rule` holds the rule:
  - `programs`: GitHub's command line clients, `gh` and `hub`, whatever their subcommand;
  - `exempt`: the words that make such a client only print about itself (`--version`, `--help`, `help`, `version`);
  - `hosts`: GitHub's hosts, each with every host below it: `github.com`, `githubusercontent.com`, `githubassets.com`, `github.dev`, `githubapp.com`;
  - `text`: the commands whose words are text, not addresses (`echo`, `grep`, `rg`, `sed`, `git commit`, `git log` and others), so a search for a URL or a commit message that names one is no access;
  - `operations`: the `github.*` operations the refusal names instead.
- The device state names it as `github_rule` while the switch `github_hub_only` is on, else null (`contracts/api/device-state.response.json`).
  Changing a list is a change of the hub alone.
- The device state's provider builds the rule from constants: no statement and no read is added to `GET /v1/device/state`, so the rule of ADR-1191 is untouched.

### 2. The runner refuses a direct access before anything runs

- `agent_runner.workvm.github_rule` reads a command as the shell splits it, with the reader of the test rule of ADR-1594: prefixes, `bash -c`, every substitution, backticks and `$(...)` inside double quotes.
- A command is a direct access when a simple command's program is one of `programs` (unless an exempt word follows), or when a word of any other simple command addresses a host of `hosts`: a URL with that host anywhere in the word (also behind `--url=` or inside inline code), the form `git@github.com:o/r.git`, or the host followed by a path (`github.com/o/r`).
- `workvm_exec` and `workvm_browse` are refused in `WorkVms` before any VM is used or started, `test.run` in its pre-check before any VM is obtained, and `browser_navigate` in the platform browser before the action reaches the browser VM (`ok: false`).
- The refusal is `params_invalid` with one sentence that names the access, says that only the hub talks to GitHub and names the operations; nothing runs in its place: no fallback, no other tree, no other host.
- The runner logs `runner.workvm github_direct_refused session_id=... tool=...`.
- Without the hub's rule (null while the switch is off, or absent from an older hub) nothing is checked: the runner never makes up a rule.
- A rule in another form is a visible failure, never a silent default (ADR-820 §4 and §5): the call is `unavailable` with `decision_missing github_rule`, nothing runs, and the runner logs `runner.workvm decision_missing field=github_rule`.

### 3. The harness rules

- The rules of every session say that only the platform's hub talks to GitHub, forbid `gh`, a GitHub remote, a request to GitHub's API or pages with `curl`, a script, `workvm_browse`, the platform browser or `web.request`, also anonymously and as a fallback, and ask the session to report a missing hub capability with the read or write it needed.

### 4. What is not changed

- The `github.*` operations, the central executor, the hub's budget, its cache and its lanes stay as they are.
- `workvm_exec` with `target` `mac`, the CI controller and the GitHub Actions of the repositories are not touched.
- No secret, credential, setting of a device or setting at GitHub changes.

## Limits

- What the rule does not see stays possible until the network boundary below exists:
  - a remote named only by its name (`git push origin` after a `git remote add` the rule did not see, for example one in a script);
  - a GitHub URL inside a file the command reads (a `package.json` dependency, a `requirements.txt`, a script file);
  - a host built at run time (`curl "https://$HOST/"`) and the text of a here-document;
  - a link the platform browser follows after a navigation elsewhere (a click or a redirect).
- `web.request` to a GitHub host is not refused by this decision: its parameters reach only the executor, and the hub would need a fact of its registration as for the review and label rules.
- A word that only resembles an address in a command outside `text` is refused (`printf` is text, `python -c "print('github.com/x')"` is not); the sentence names the operations, and the session can say what it needed.
- An older runner ignores `github_rule` and checks nothing; the release raises no runner version, because the hub needs nothing from the runner to work (`contracts/changes/ADR-1695.md`).

## Open for the owner

- The container registry `ghcr.io` and the pages of `github.io` are GitHub's services but not its API; they are not in `hosts` until the owner decides.
- The network boundary: the host packet filter of the work VMs (`agent_runner.workvm.firewall`, table `workvm_blocked`) could block GitHub's address ranges, which the hub would read from GitHub's `GET /meta` in the background and name in the device state.
  That is the only boundary a session with root in its VM cannot pass; it changes the root-installed filter of every device and needs a runner version of its own.
- `web.request` to a GitHub host: refused by the hub from a fact of the registration, as section "Limits" says.

## Missing hub capabilities

Reported by the order's own work, as the rule asks a session to do:

- Reading one file or directory at a ref (`GET /repos/{o}/{r}/contents/{path}`): today a session checks out the whole repository (21 105 files of DFXswiss/agent) to read `CONTRIBUTING.md`.
- Comparing two refs (`GET /repos/{o}/{r}/compare/{base}...{head}`) without a bundle.
- Searching code, issues and pull requests (`GET /search/...`).
- Listing the workflow runs of a branch or a workflow, branches and tags.
- The budget view for a session: `GET /v1/platform/github-budgets` is for the platform's admins only, so a session cannot see why a read waits beyond the `waiting` answer of ADR-370.

## Consequences

- A session gets the sentence instead of a direct access and uses the operation, or reports what the hub lacks.
- Every GitHub request of a session's work goes through the hub's budget, cache and reserve, where the rule sees it.
- The switch `github_hub_only` turns the refusal on or off per environment with one line.

## Tests

- `tests/platform/runner/workvm/test_github_rule.py`:
  - the rule from the device state and a malformed rule;
  - every kind of direct access the rule names: clients, remotes, the API, content hosts, package managers, inline code and substitutions;
  - the normal work that stays allowed: the clone of a `github.bundle`, builds, registry installs, searches and commit messages that name GitHub, look-alike hosts and the documented limits;
  - URLs, the refusal of `workvm_exec` and `workvm_browse` before any VM, the normal workflow, the call without a rule and the pre-check of `test.run`.
- `tests/platform/runner/workvm/test_browser_github_rule.py`: a navigation to GitHub never reaches the browser VM, a navigation elsewhere does.
- `tests/platform/hub/sessions/test_github_rule.py`: the rule while the switch is on, null while it is off, its lists, and the rule validates against the contract of the device state.
- `tests/platform/hub/core/test_features.py`: the new switch.
- The quota's concurrency and near-limit behaviour keeps its own tests with request counts at the GitHub double: `test_adr798_budget.py` (joined reads, the reserve, a burst of tasks waiting for CI) and `test_adr1051_replay.py` (the measured hour).
