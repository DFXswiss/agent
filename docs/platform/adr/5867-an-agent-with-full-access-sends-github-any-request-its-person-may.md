# ADR-5867: An agent with full access sends GitHub any request its person may

Status: Accepted (carries out rules [E-102](../KONZEPT.md#e-102) and [E-107](../KONZEPT.md#e-107) for everything GitHub's REST API offers); the first of five pull requests, section 7 names the others.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-102](../KONZEPT.md#e-102), [E-93](../KONZEPT.md#e-93), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: One device request, `github.request`, carries a method, a path and a body to GitHub through the person's own connected account.
  Only the person's agent with full access sends it, the hub permits it once, and GitHub alone decides whether the account may.

(Numbered after its pull request, `adr/README.md`.)

## The gap

Every action on GitHub had an operation or a command of its own, and what had none was impossible through the platform.
Cancelling a run, changing the base of a pull request, locking a conversation, editing or deleting a comment, requesting or dismissing a review, tags and releases are examples.
A person does all of it on github.com with the same account.
Adding them one by one never ends, because GitHub's API grows, and each missing one is a restriction of the agent against its person.

## The rule

1. What a person can do directly on github.com is possible for that person through the platform, and so for the person's agent with full access.
   The platform is never stricter than GitHub for them.
2. The platform's ban on deleting binds what the built software does by itself.
   It does not bind what a user or an administrator orders, so a request that deletes something goes to GitHub like every other.
3. Merges into production branches keep their normal way.
   This request does not open another one.

## Decision

### 1. One request

`github.request {method, path, body?, accept?}` is a device request ([03-api.md](../spec/03-api.md) section 4.10), sealed to a central executor and signed by the agent's own key.
The method is `GET`, `HEAD`, `POST`, `PUT`, `PATCH` or `DELETE`, the path starts below `https://api.github.com` and may carry a query, and the body is a JSON object.
`accept` names one of GitHub's own media types, for example for a raw file or a diff; the agent sets no other header.
The command is `agent-platform github request METHOD PATH`.

The answer is GitHub's: its status, a fixed list of headers and its body in parts, sealed to the agent alone.
A refusal of GitHub is an answer like every other.
A body longer than 5 MiB ends there and says so (`truncated`).
No redirect is followed; `location` is named.

### 2. Who may send it

Only an agent with full access, for its own person.
Two parties check it independently, and each can stop the request alone.

- **The hub** checks when the request comes in (`require_active_full`, [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)), also for a repeat.
  It checks again in the transaction that gives the permission (`still_full`).
- **The central executor** checks in its own verified membership logs (`require_full_agent`), before anything else and again after the permission, directly before it sends.
  One log of an organization the agent acts in has to name it with the access `full`.
  A log that names another kind, or a revocation, ends the request whatever the others say.
  A log that names no kind proves nothing, and the executor never falls back to the hub's word.

So the person's browser session, an ordinary session, a subagent without full access, a revoked agent and the agent of another person get nothing.
A change of the access or a revocation ends the request at the next of these checks.

Until the logs state `full`, the executor refuses every request.
The pull requests #5003 and #4990 make the clients state it.

### 3. Once

Directly before it sends, the executor names the method, the path without its query, the account and the signature of the record it opened, and asks `POST /v1/device/requests/{id}/github-request`.
The hub permits a request once (`hub.device_request.permitted_at`), and only for the account GitHub itself named for exactly this record ([ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md)).
A replayed request finds the permission given, and an altered one has no valid signature.
A lost answer is `act_unclear`; neither the executor nor the command sends the request again.
A permitted request is never replaced by a newer one, and requests run side by side.

### 4. Record and notice

- The audit row `github.request` names the person as the actor, the agent in `agent_id`, the executor, the method and the path without its query.
  A second row names the outcome.
  A path longer than one field goes on in numbered rows, so none is cut.
- No row, log or table of the hub holds a token, a query, a body or GitHub's answer.
  An act of an agent is never recorded as a gesture of the person.
- The person gets the notice `github_request` for every method but `GET` and `HEAD`.
  It is written with the permission and pushed after the commit, so it neither delays nor blocks the request.

GitHub's status and request ID stay in the sealed answer, which the agent holds.

### 5. Acts that keep their own way

Some requests do what an act of the platform does, with its own record and conditions.
They are answered with `redirect`, which names the act and what the request says about it; nothing is sent.

- A merge of a pull request, and a merge, a file, a ref, a rename or a deployment that writes `main`, `master` or `staging`: `merge`.
- A pull request taken out of draft, or opened as ready: `ready`.
- A review that approves: `approve`.

The judgement reads the path as GitHub's routes do: in any case, by the name or the number of the repository, with or without `/api/v3`.
A path with more than one reading is refused.
A write that leaves its branch to the settings of the repository has to name it, because the default branch may be a production branch.
`pulls/{n}/update-branch` names neither of its branches; `POST /repos/{r}/merges` with both does the same.

### 6. What does not hold it

- `protected_branches` of a workgroup and its list of repositories bind sessions and the hub's own work, not this request.
- **The assignment of repositories ([E-103](../KONZEPT.md#e-103)).**
  It decides what the platform shows and does with what it holds.
  This request shows only what GitHub gives the person's own account, and adds nothing the platform knows.
  The later rule of section "The rule" therefore holds: no package of the repository access adds a refusal here.
- **The one reader of GitHub ([E-93](../KONZEPT.md#e-93)).**
  The central synchronizer stays the only source of what the platform knows.
  The answer of this request is the person's own act; it goes sealed to the agent alone, and no page, decision or table uses it.
  The next delivery of GitHub tells the hub what changed.
- **No copies of code at the hub ([E-67](../KONZEPT.md#e-67)).**
  The hub holds the answer as ciphertext it cannot open, as every answer of a device.
- **Time ([E-87](../KONZEPT.md#e-87)).**
  No route waits for GitHub; the executor calls it outside every request.
- The request waits in the existing lanes of the account's quota, as every other request of the executor.

### 7. The pull requests

1. **This one:** contract, permission and audit, executor, redirects, command.
2. GraphQL: `{graphql, variables?}`, which mutation does what, and the same redirects.
   Until then a path that names GraphQL is refused, because its effect is in the body.
   It follows this one.
3. `protected_branches` for this agent in the named operations, `github.delete_branch` (#5610) included.
   It follows #5610 and is independent of the others.
4. `github.merge_ref`: a merge, a cherry-pick or a revert of any ref into a branch, prepared like `github.merge_base`.
   It is independent and may come first; it refuses production branches, which keep their normal way.
5. The row of the inventory and the guard: what the general request covers gets no further single operation.
   It follows 1 and 2.

## Limits

- What GitHub's API or the connected sign-in does not offer stays on github.com: the security of the account, tokens and Apps, payments, and pages without an API.
  The sign-in carries the scopes `repo` and `workflow`; GitHub names a missing one in its refusal (`x-accepted-oauth-scopes`).
- A request carries at most what one sealed envelope holds, about 240 KiB.
  Larger contents go with `github.commit` and `github.push`.
- Archives, logs and uploads of release files lie on other hosts than the API; their address comes as `location`, and nothing is fetched from it.
- A repository that works directly on `main` merges by the act of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, entry C4.
- The rule for texts on GitHub ([ADR-657](657-no-vendor-or-model-names-in-github-texts.md)) holds for this request too.

## Consequences

- A missing action of GitHub's REST API needs no change of the platform any more.
- The kinds and the features of a device grow by one each: 81 tokens of 88 (`agent_hub.device.features.MAX_FEATURES`).
- An executor from before this change does not announce `github.request`; the hub answers `409 peer_outdated` and stores nothing.

## Alternatives considered

- **One operation for every action:** it stays behind GitHub, and every gap is a restriction.
- **The token in the agent's hands:** it would leave the executor, act without an audit, and outlive a revocation ([E-62](../KONZEPT.md#e-62)).
- **The hub's row alone as the proof:** a compromised hub could then act on GitHub for every person.
- **A refusal in place of a redirect:** it would read as a missing right.
