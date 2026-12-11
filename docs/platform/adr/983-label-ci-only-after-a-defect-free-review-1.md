# ADR-983: The label `ci` only after a defect-free Review 1 of the current head

Status: Accepted (2026-12-11), the owner's decision; amends [ADR-902](902-no-ci-before-review-1.md) (who sets the label
`ci` on a draft, and when) and [ADR-889](889-one-ci-start-rule.md) where they let an agent set the label before Review 1

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The label `ci` (any case, with surrounding whitespace) may be set on a pull request only once a defect-free Review 1 comment names its current head. Before that the platform refuses, for every agent, task, subagent and bot, every operation that would add `ci` (`label_forbidden`): the hub before it forwards anything to a device, the runner in its own checks, in its executors and in its GitHub client, and `web.request`. When the platform cannot read the pull request, its head or its comments, it refuses (fail closed). It never adds `ci` to an issue. Removing `ci` is always allowed, and so is keeping a `ci` the target already carries. Before Review 1 only a person sets `ci`, on GitHub.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-11 at 17:57:53Z `dfx-agent[bot]` added the label `CI` to DFXswiss/agent#980 on behalf of a platform task
(`github.update_pull_request` with `labels`), while Review 1 of the pull request's head had found two defects. Under
ADR-902 the label is what lets the light checks of a draft start once a Review 1 comment names its head; an agent that
sets it early or on a reviewed-but-defective head undermines the rule that no CI runs before a defect-free Review 1.

The owner's decision, first in the form "no agent, task, subagent or bot may ever set the label `ci`; only a person
sets it in GitHub", then corrected the same day: the label `ci` may be set only once a defect-free Review 1 exists for
the pull request's **current** head - a Review 1 comment with the marker `<!-- A38-REVIEW:v1 -->`, a first-review
title, `"defects":0` and the current head SHA, parsed exactly as the guard's `a38_review.parse_review_block` and
`.github/workflows/ci-after-review-1.yml` do. Before that the hub refuses any request that would add `ci` (fail closed:
if it cannot read the pull request, its head or its comments, it refuses). After it, adding `ci` is allowed. Removing
`ci` is always allowed.

## Decision

### 1. The rule

An operation that would leave the label `ci` on a pull request or an issue that does not carry it yet is refused with
the operation error code `label_forbidden`, unless a defect-free Review 1 comment names the pull request's current
head. "The label `ci`" is every name that equals `ci` after removing surrounding whitespace and folding case (`ci`, `CI`,
`Ci`, ` ci `). Because `labels` replaces the whole set, a request that names a `ci` the target already carries adds
nothing and passes, and a request that leaves `ci` out removes it and passes. An issue has no head and no Review 1:
the platform never adds `ci` to it, and a new issue never carries it.

A Review 1 comment counts as the gate counts it (`agent_runner.github.label_ci.review1_head`, held equal to the gate's
script by `tests/platform/runner/github/test_label_ci.py`): the gate's job condition - the marker, the title `First
review with ` or `Erster Review mit ` with a reviewer, the compact `"defects":0` in the text, a person with the author
association `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` or the platform App `dfx-agent[bot]` - and its script:
the guard's block parser, the title in the visible text before the block, `defects` the integer 0, a full SHA as `head`
equal to the pull request's current head, and for a person write, maintain or admin permission. A Review 1 of an older
head, a Review 1 with defects, a second review and the comment of any other bot do not count.

### 2. Every operation and path that can set labels, and how each is closed

| Path | Closed by |
| --- | --- |
| `github.update_pull_request` with `labels` (`PATCH /repos/{r}/issues/{n}`) | the runner's pre-check reads the pull request (labels, head), its comments and the posters' permissions and refuses; the hub refuses on the facts; the executor checks again on the pull request it reads just before the write, against the head the pre-check found; the client's guard refuses the write without the executor's allowance |
| `github.update_issue` with `labels` (`PATCH /repos/{r}/issues/{n}`) | pre-check (the issue's labels), hub, executor, client guard: only a `ci` the issue carries already passes |
| `github.create_issue` with `labels` (`POST /repos/{r}/issues`) | the contract (`params_github_create_issue` refuses `ci` in its pattern), the runner's formal check, the pre-check, the hub, the client guard |
| `POST`/`PUT /repos/{r}/issues/{n}/labels` | no operation sends it; the client guard refuses it with `ci` |
| `PATCH /repos/{r}/labels/{name}` with `new_name` `ci` (renaming a label puts `ci` on every issue that carries it) | no operation sends it; the client guard refuses it |
| GraphQL mutations that name a label (`addLabelsToLabelable`, `labelIds` of `createIssue`, `updateIssue`, `createPullRequest`, `updatePullRequest`, `createLabel`, ...) | no operation sends one; the client guard refuses every such mutation (label IDs are opaque) |
| `web.request` with a vault item to a GitHub (or GitHub-shaped) API | the hub refuses on the facts (`requested` when method, path and body would put `ci` on an issue, `label_ci.web_facts`; a web request never carries a Review 1) and refuses a `web.request` without them; its formal check refuses the same request (`label_guard.outgoing_text`, every host, also a body that is no JSON) |
| `github.create_pull_request`, `github.comment` and every other type | they carry no labels; their writes pass the client guard |

The platform has no generic GitHub pass-through for a session. What stays outside the platform's reach is code a
session runs in its own work VM with a credential of its own or a vault item released into the VM as a variable or
file (13-work-vm.md: "Credentials you choose to use there are your own responsibility"): the platform cannot judge what
an arbitrary program sends. Closing that path needs a decision of the owner (for example no GitHub token as a vault item
of a work VM); this ADR does not take it.

### 3. Where the decision is made

The hub never sees the parameters of an operation (they travel in the encrypted `operation.params` event) and does not
read GitHub. So the device that runs the pre-check reads the facts at GitHub and names them in plaintext in the
registration (`label_ci`: `requested` - the labels the operation leaves contain `ci`; `present` - the target carries
`ci` now; `review1` - a defect-free Review 1 comment names the current head; `null` where nothing was read), and the hub
decides on them as check H3a of `POST /v1/device/operations` (`agent_hub.operations.labels`): it refuses with
`label_forbidden` when `requested` is not `false`, `present` is not `true` and `review1` is not `true`, and it refuses
every type that sets labels whose registration names no `label_ci` (an older runner, or one that left the facts out):
it cannot tell whether such a request adds `ci`, so it fails closed, whatever the request changes. The refusal is
recorded like every refusal of the hub - the operation `rejected` with its code, its transition and the audit row
`operation.rejected` - before anything is forwarded to a device. A hub announces that it takes the facts with
`limits.api` 2 in its device state; a runner sends them only to such a hub (an older hub refuses the unknown field).

The facts are what a device reports. A device that lies about them is not caught by the hub; that is why the runner
refuses the same requests itself, in three places: its local checks (the formal check of `github.create_issue` and the
pre-check of the three types, `label_forbidden` with the pointer `/params/labels`), its executors (on the target read
just before the write: only a `ci` it carries, or - a pull request - a defect-free Review 1 the pre-check found for
exactly the head it carries now; a new commit in between refuses) and the guard of its GitHub client, which refuses
every write of section 2 without the executor's allowance for exactly that issue or pull request
(`agent_runner.github.label_guard`). A pre-check that cannot read the pull request, its head, its comments or a
poster's permission refuses with `label_forbidden` (fail closed), not with `upstream_error`.

The runner's refusals are admission by a rule of the device's own, which [KONZEPT E-76](../KONZEPT.md#e-76) ([ADR-820](820-a-device-decides-nothing.md)) and
[E-78](../KONZEPT.md#e-78) forbid and
which no task order may grant; the owner's task asked for them explicitly ("Runner (second guard): the same refusal in
the runner's formal checks"). Whether they stay is the owner's decision, asked for on the task; until it is given, this
section describes them as built, and they are listed under GB-43 of the inventory with the verdict `moves`.

### 4. The contract

- `enums/operation-error-codes.json` and `common.json#/$defs/operation_error_code`: `label_forbidden`. A guest without
  the change `ADR-983` (`src/agent_guest/contract_changes/ADR-983.json`) gets `params_invalid` with the same message
  instead (`agent_runner.subagents.guest_features.LABELS`).
- `ops/objects.json`: the labels of `params_github_create_issue` never name `ci` in any case or with surrounding
  spaces (a pattern without lookahead, as `contracts/README.md` asks; the runner's check trims every whitespace), with
  invalid fixtures; the labels of `github.update_issue` and
  `github.update_pull_request` say when `ci` passes - a schema cannot see the pull request, so it allows the name.
- `api/device-operations.request.json`: `label_ci` (`requested`, `present`, `review1`), only with `local_check`
  `passed`; `api/device-state.response.json`: `limits.api` 2.

### 5. The documents

`CONTRIBUTING.md`, `docs/a38.md`, `docs/pull-request-lifecycle.md`, the harness rules (`images/harness/RULES.md`),
ADR-902 and [KONZEPT E-59](../KONZEPT.md#e-59) state the rule: only a person sets `ci` before a defect-free Review 1 of the current head; the
platform refuses it from every agent, task, subagent and bot until then. On a draft an agent therefore sets `ci` only
after that comment, and then the gate of GitHub Actions is started by a person by hand (`gh workflow run
ci-after-review-1.yml -f pr=<n>`) or the Review 1 comment is posted again; the CI controller polls and needs neither.

## Consequences

- The incident of #980 is refused: the label `CI` with a Review 1 of two defects on the head.
- A runner older than this change, registering at a hub with this change, has every `github.update_pull_request`,
  `github.update_issue` and `github.create_issue` refused (`label_forbidden`), also one without labels, until it is
  updated: fail closed.
- The pre-check of a type that sets labels reads GitHub only when the labels name `ci` (the target, then up to ten pages
  of comments and the permissions of the posters of matching comments).
