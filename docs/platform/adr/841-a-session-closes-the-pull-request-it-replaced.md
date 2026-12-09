# ADR-841: A session closes the pull request it replaced

Status: Accepted (2026-12-09)

- [KONZEPT](../KONZEPT.md): [§9 b2](../KONZEPT.md#k-9-b2)
- Deviates from DESIGN.md: no
- Summary: A new operation type `github.close_pull_request` closes an open pull request that is not merged and that the acting GitHub account opened (another account's only when the person's instruction of the turn asks for it, checked like the quote of `task.mode`), with an optional one-line comment that names the successor. It never reopens a pull request and never deletes a branch. The session rules ask whoever opens a successor to close the predecessor in the same step.

(Numbered after its pull request, `adr/README.md`.)

## Context

A session could not close a pull request. `github.update_issue` with `state: closed` refuses a pull request's number
(`not_found: The number is a pull request, not an issue.`), `github.update_pull_request` has no field that closes
(HOT-30 #1), and no other type existed (`unknown_type`). On 2026-12-09, 33 pull requests titled "Superseded by #N" were
open in three repositories and had to be closed by hand from outside the platform; a review the day before rejected a
change because a README named a replaced pull request that was still open.

## Decision

1. **A type of its own, not `state` on `github.update_pull_request`.** HOT-30 kept every close out of that type on
   purpose: it sets values, has no bound of who opened the pull request (HOT-30 #3) and no dedupe because setting a value
   again changes nothing. Closing is a one-way change of state with bounds of its own (author, open and not merged, a
   comment posted with it). Folding it into the update would widen a type that development and review flows use every
   few minutes with a write that needs other checks, and a `state` field there would also invite `open`. The name
   follows `github.create_pull_request`, `github.update_pull_request` and `github.merge`.
2. **Parameters** `{repo, number, comment?, quote?, github_identity?}`, a closed object: no `state`, `merge`, `event`,
   `head_sha` or `delete_branch`. `comment` is one line of at most 1000 characters without control characters (the
   contract) under the name rule (ADR-657) and the comment rules (ADR-382: no review or report shape, the team rule of
   one English sentence; `params_invalid` at `/params/comment`). The executor posts it before it closes.
3. **Bounds, in the pre-check** (after the identity resolution of ADR-078): the repository is reachable
   (`repo_not_accessible`), the pull request exists (`not_found`), is not merged and is open (`rights_denied`
   otherwise: the type never reopens a pull request, so also none that was closed for public-repository hygiene) and
   was opened by the acting GitHub account: its `user.id` is the account's - the bot user of a company account's App
   (ADR-681 §5) or `GET /user`. A pull request another account opened needs an account that may close it - the
   repository answer names the role triage or higher (a company account's App, whose installation writes pull
   requests, has no such answer) - so no comment is posted for a close GitHub would refuse; and it passes only with
   `quote`, the words of the person's verified instruction of this turn that ask to close it. The quote must name the
   pull request - a bare `#<number>`, or `owner/name#<number>` or its address `/owner/name/pull/<number>` of this
   repository, never the same number of another repository - so a fragment such as "the" proves nothing, and it is
   checked exactly as
   `task.mode` checks its quote (ADR-098 §3, `modes.quote.instructed`: a main session, the acting person's newest
   accepted prompt, white space and case folded). A subagent has no instruction of a person, so it closes only its own
   account's pull requests.
   `rights_denied` with the sentence of the bound otherwise. No new error code.
4. **Executor.** It reads the pull request again: a merged one is `rights_denied`; one closed after the pre-check (an
   earlier attempt or a person) is left as it is and gets no comment. Otherwise the comment first - not again when a
   comment of the acting account with exactly that text is already on the pull request, so a retry after a lost answer
   posts no second one - then `PATCH /pulls/{n} {"state": "closed"}`. Nothing else: no ref update, no branch deletion,
   no merge, no review. Result `{number, url, state, comment_url?}`.
5. **Same rules as every `github.*` type.** Formal checks with the workgroup's repository list (`repo_not_allowed`),
   registration at the hub (audited there as every operation), class `write` (the `development` profile may use it;
   `read_only`, `review` and `merge` may not), GitHub App permission `pull_requests` write. No dedupe fields: the
   pre-check refuses a pull request that is no longer open, and a repetition within a turn is held off by the
   idempotency key. The close registers the session's involvement in the pull request (ADR-650) with the role
   `updated`, as `github.update_pull_request` does.
6. **Session rules.** `images/harness/RULES.md` names the type with an example and asks whoever opens a pull request
   that replaces another one to close the replaced one in the same step, with a comment naming the successor. A
   conflict alone is no reason for a replacement: it stays resolved on the existing branch with a signed merge commit
   (`github.merge_base`), as the conflict texts of #816 say; the one replacement #816 describes - a pull request from
   a fork, for which `github.merge_base` answers `merge_unsupported`, moves into the repository - closes the old one
   the same way.
7. **Guest.** The guest validates operation types against its bundled contracts: the change file
   `contract_changes/ADR-841.json` gives it a new version, and an older guest refuses the type locally as
   `unknown_type`.

## Consequences

- A replaced pull request no longer stays open because no session could close it; a person closes another account's
  pull request through the platform by asking for it in the instruction.
- The platform still cannot reopen a pull request or delete a branch, and `github.update_issue` still refuses a pull
  request's number.
