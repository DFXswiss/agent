# ADR-983: The label `ci` only after a defect-free Review 1 of the current head

Status: Accepted (2026-12-11), the owner's decision; amends [ADR-902](902-no-ci-before-review-1.md) (who sets the label
`ci` on a draft, and when) and [ADR-889](889-one-ci-start-rule.md) where they let an agent set the label before Review 1;
amended by [ADR-1145](1145-one-review-comment-per-head.md) (the platform's own Review 1 sets `ci` right before it, and
the platform dispatches the gate when it adds `ci` after the comment)
and by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) (2027-01-01, pull request #4990): the hub refuses the label to no hosted orchestrator's main session any more, because its person may set it at any time; for every other session and every subagent this decision holds.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The label `ci` (any case, with surrounding whitespace) may be set on a pull request only once a defect-free Review 1 comment names its current head.
  Before that the hub refuses, for every agent, task, subagent and bot, every operation that would add `ci` (`label_forbidden`), before it forwards anything to a device, on the facts the runner reads at GitHub and names in the registration; when a fact is unknown, or a registration names none, it refuses (fail closed).
  The platform never adds `ci` to an issue.
  Removing `ci` is always allowed, and so is keeping a `ci` the target already carries.
  The runner refuses nothing by a rule of its own.
  Before Review 1 only a person sets `ci`, on GitHub.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-11 at 17:57:53Z `dfx-agent[bot]` added the label `CI` to DFXswiss/agent#980 on behalf of a platform task
(`github.update_pull_request` with `labels`), while Review 1 of the pull request's head had found two defects.
Under
ADR-902 the label is what lets the light checks of a draft start once a Review 1 comment names its head; an agent that
sets it early or on a reviewed-but-defective head undermines the rule that no CI runs before a defect-free Review 1.

The owner's decision, first in the form "no agent, task, subagent or bot may ever set the label `ci`; only a person
sets it in GitHub", then corrected the same day: the label `ci` may be set only once a defect-free Review 1 exists for
the pull request's **current** head - a Review 1 comment with the marker `<!-- A38-REVIEW:v1 -->`, a first-review
title, `"defects":0` and the current head SHA, parsed exactly as the guard's `a38_review.parse_review_block` and
`.github/workflows/ci-after-review-1.yml` do.
Before that the hub refuses any request that would add `ci` (fail closed:
if it cannot read the pull request, its head or its comments, it refuses).
After it, adding `ci` is allowed.
Removing
`ci` is always allowed.
The owner also decided that the hub alone refuses: the runner gets no admission rule of its own
([KONZEPT E-76](../KONZEPT.md#e-76), [ADR-820](820-a-device-decides-nothing.md), [E-78](../KONZEPT.md#e-78) stand); it
may read the facts at GitHub in its pre-check for the hub to decide on.

## Decision

### 1. The rule

An operation that would leave the label `ci` on a pull request or an issue that does not carry it yet is refused with
the operation error code `label_forbidden`, unless a defect-free Review 1 comment names the pull request's current
head.
"The label `ci`" is every name that equals `ci` after removing surrounding whitespace and folding case (`ci`, `CI`,
`Ci`, ` ci `).
Because `labels` replaces the whole set, a request that names a `ci` the target already carries adds
nothing and passes, and a request that leaves `ci` out removes it and passes.
An issue has no head and no Review 1:
the platform never adds `ci` to it, and a new issue never carries it.
The hub answers `label_forbidden` with its code only; the runner names the missing fact in the refusal's message - the current head and the heads the defect-free Review 1 comments name, or the read that failed - also for a guest that gets the code as `params_invalid` ([ADR-1145](1145-one-review-comment-per-head.md) section 4).
Amendment of [ADR-1145](1145-one-review-comment-per-head.md): the platform's own `github.comment` of a defect-free Review 1 sets `ci` on an open draft without it after the A38 guard check of that very comment passed for the current head and immediately before posting it (section 3); a Review 1 comment is never posted first and `ci` set afterwards by the platform for this.

A Review 1 comment counts as the gate counts it (`agent_runner.github.label_ci.review1_head`, held equal to the gate's
script by `tests/platform/runner/github/test_label_ci.py`): the gate's job condition - the marker, the title `First
review with ` or `Erster Review mit ` with a reviewer, the compact `"defects":0` in the text, a person with the author
association `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` or the platform App `dfx-agent[bot]` - and its script:
the guard's block parser, the title in the visible text before the block, `defects` the integer 0, a full SHA as `head`
equal to the pull request's current head, and for a person write, maintain or admin permission.
A Review 1 of an older
head, a Review 1 with defects, a second review and the comment of any other bot do not count.

### 2. Where the decision is made

The hub never sees the parameters of an operation (they travel in the encrypted `operation.params` event) and does not
read GitHub.
So the runner reads the facts at GitHub in its pre-check (`agent_runner.github.label_ci`) and names them in
plaintext in the registration (`label_ci`: `requested` - the labels the operation leaves contain `ci`, for a
`web.request` that the request would put `ci` on an issue or pull request; `present` - the target carries `ci` now;
`review1` - a defect-free Review 1 comment names the current head; `null` where nothing was read or a read failed), and
the hub decides as check H3a of `POST /v1/device/operations` (`agent_hub.operations.labels`): it refuses with
`label_forbidden` when `requested` is not `false`, `present` is not `true` and `review1` is not `true`, and it refuses
every type that can set labels whose registration names no `label_ci` (an older runner, or one that left the facts
out): it cannot tell whether such a request adds `ci`, so it fails closed, whatever the request changes.
That refusal carries `params_invalid`, a code every runner knows, not `label_forbidden` (amendment of 2026-12-14): a
runner without this change does not know `label_forbidden`, took it as an invalid answer and retried it until the
operation expired as `hub_unreachable` ten minutes later.
The refusal is
recorded like every refusal of the hub - the operation `rejected` with its code, its transition and the audit row
`operation.rejected` - before anything is forwarded to a device.
A hub announces that it takes the facts with
`limits.api` 2 in its device state; a runner sends them only to such a hub (an older hub refuses the unknown field).

The runner refuses nothing by this rule: it reads and reports.
Two limits follow and are accepted: the facts are what a
device reports, so a device that names false facts is not caught (the hub cannot see the parameters); and the facts are
read in the pre-check, before the registration, so a commit pushed between that read and the executor's write is not
seen.

### 3. Every operation and path that can set labels, and how each is closed

- Path: `github.update_pull_request` with `labels` (`PATCH /repos/{r}/issues/{n}`)
  - Closed by: the hub, on the facts of the pre-check (the pull request's labels and head, its comments, the posters' permissions)
- Path: `github.update_issue` with `labels` (`PATCH /repos/{r}/issues/{n}`)
  - Closed by: the hub, on the facts of the pre-check (the issue's labels): only a `ci` the issue carries already passes
- Path: `github.create_issue` with `labels` (`POST /repos/{r}/issues`)
  - Closed by: the contract (`params_github_create_issue` refuses `ci` in its pattern, as the guest checks it) and the hub (`requested` without a target to carry it)
- Path: `web.request` with a vault item to a GitHub (or GitHub-shaped) API
  - Closed by: the hub, on `requested` (`label_names.adds_ci_text`, every host).
    The path is not matched against GitHub's routes, which accept more spellings than a list keeps up with (`POST` as well as `PATCH`, `/repositories/{id}`, issue numbers like `5abc`, escaped slashes, dot segments):
    every `POST`, `PUT` or `PATCH` whose path names `issues` or `labels` in any case and in any decoding of its escapes counts when its body, at any depth (the Issue Import API takes `{"issue": {"labels": [...]}}`), sends labels that may name `ci` (a list, a single string, or objects - one given by its ID counts, and any other shape of labels counts) or names `ci` as `name` or `new_name`,
    or its query string (split on `&` and `;`) has a value `ci` or a label key other than a list of names (`labels[][id]`), and a body that is no JSON, names a key of an object twice or nests deeper than 64 levels counts there as well;
    a GraphQL request counts when any decoded text of its body or its query string - query or variables, also a batch, and the texts of every text that is itself JSON - holds `mutation` and `label` or `template` (an issue template assigns its labels;
    no word boundary, so a keyword after a newline counts), or when they cannot be read to the end (nested deeper than 64 levels or than four JSON texts in one another, a key twice, escapes left); a web request never carries a Review 1, so it never adds `ci`, also after a clean Review 1 (stricter than the rule; `github.update_pull_request` is the way then)
- Path: `POST /repos/{r}/issues/{n}/labels` of the executor of `github.comment` (amendment of [ADR-1145](1145-one-review-comment-per-head.md))
  - Closed by: the executor sends it only with the labels `["ci"]`, only for a defect-free first-run review whose A38 guard check (`github.a38.check`, the guard's own parser) of that very comment passed for the pull request's current head, only on an open draft without `ci`, and immediately before it posts that comment; a refused label posts nothing.
    So `ci` comes only with a defect-free Review 1 of the current head, which is this rule's intent; it is the one way the platform sets `ci` before the comment exists, so that the gate of ADR-902 finds the label when the comment arrives.
- Path: `POST`/`PUT /repos/{r}/issues/{n}/labels` otherwise, `PATCH /repos/{r}/labels/{name}` with `new_name` `ci`, GraphQL mutations that name a label or an issue template in their query or their variables (also in a batch)
  - Closed by: no other operation of the platform sends them; through `web.request` they count as `requested`
- Path: `github.create_pull_request`, `github.comment` (apart from the label of its Review 1 above) and every other type
  - Closed by: they carry no labels; `host.exec` and `host.file` run in the owner's own account and stay outside, below

The platform has no generic GitHub pass-through for a session.
What stays outside the platform's reach is code a
session runs in its own work VM with a credential of its own or a vault item released into the VM as a variable or
file (13-work-vm.md: "Credentials you choose to use there are your own responsibility"): the platform cannot judge what
an arbitrary program sends.
The same holds for a session that sets a label in GitHub's web interface through the
platform browser signed in to GitHub, and for a workflow a pushed branch adds that labels the pull request with the
repository's own token (`on: push` with `issues: write`), and for a command or file of the owner's laptop bridge
(`host.exec`, `host.file`, ADR-904) or a session's dedicated Mac, which can reach GitHub with the owner's own sign-in;
the harness rules forbid the bridge for GitHub, but the hub cannot judge what such a command sends.
Closing these paths needs a decision of the owner (for example no GitHub token as
a vault item of a work VM, no GitHub sign-in in the platform browser); this ADR does not take it.

### 4. The contract

- `enums/operation-error-codes.json` and `common.json#/$defs/operation_error_code`: `label_forbidden`, answered by the
  hub only, with its row in the register of `spec/15-prerequisites.md`.
  A guest without the change `ADR-983` (`src/agent_guest/contract_changes/ADR-983.json`) gets
  `params_invalid` instead (`agent_runner.subagents.guest_features.LABELS`).
- `ops/objects.json`: the labels of `params_github_create_issue` never name `ci` in any case or with surrounding
  spaces (a pattern without lookahead, as `contracts/README.md` asks; the hub also judges every other whitespace), with
  invalid fixtures; the labels of `github.update_issue` and `github.update_pull_request` say when `ci` passes - a
  schema cannot see the pull request, so it allows the name.
- `api/device-operations.request.json`: `label_ci` (`requested`, `present`, `review1`), only with `local_check`
  `passed`; `api/device-state.response.json`: `limits.api` 2.

### 5. The documents

`CONTRIBUTING.md`, `docs/a38.md`, `docs/a38-guard.md`, `docs/pull-request-lifecycle.md`, the harness rules
(`images/harness/RULES.md`), ADR-902 and [KONZEPT E-59](../KONZEPT.md#e-59) state the rule: only a person sets `ci`
before a defect-free Review 1 of the current head; the platform refuses it from every agent, task, subagent and bot
until then.
On a draft an agent therefore sets `ci` only after that comment, and then the platform dispatches the gate of GitHub
Actions for the head ([ADR-1145](1145-one-review-comment-per-head.md)); after a person set `ci` on GitHub the platform's
CI controller starts it once per pull request and head; the controller's own checks need neither.
The platform's own defect-free Review 1 comment on a draft without `ci` gets the label right before the comment
(ADR-1145).

## Consequences

- The incident of #980 is refused: the label `CI` with a Review 1 of two defects on the head.
- A runner older than this change, registering at a hub with this change, has every `github.update_pull_request`,
  `github.update_issue`, `github.create_issue` and `web.request` refused (`params_invalid`), also one without labels,
  until it is updated: fail closed.
  Production 2026-12-14, 08:03-09:20 UTC: the hub answered such a runner `label_forbidden`, which its decision parser
  did not know, so every such operation hung for ten minutes and expired as `hub_unreachable`.
  Since then the hub answers `params_invalid`, and a runner ends an operation at once on a refusal with a code it does
  not know (`upstream_error`) instead of retrying it.
- The pre-check of a type that sets labels reads GitHub only when the labels name `ci` (the target, then up to ten pages
  of comments and the permissions of the posters of matching comments).
