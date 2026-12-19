# READABLE-GITHUB-ANSWERS – full answers of `github.get_issue` and `github.get_pull_request` a session can read

Spec: `docs/platform/spec/03-api.md` section 9 (`github.get_pull_request`, `github.get_issue`), `docs/platform/spec/05-runner.md` (the steps of `github.get_issue`), `docs/platform/decisions/RUN-09.md` item 20 (superseded 2026-12-18, PR 1681); incident of 2026-12-18 (task 01a27edc).

- `ops/objects.json#/$defs/body_offset` (new): a character position in the text of an issue or pull request, an integer from 0 to 262144.
- `ops/objects.json#/$defs/body_next_offset` (new): the `body_offset` that continues the body of a full answer, an integer from 1 to 262144, or null when the answer reaches the end of the body.
- `ops/objects.json#/$defs/params_github_get_pull_request`: the optional parameter `body_offset`.
  It asks for the full answer; `brief` true with it is `params_invalid` (`checks._pull_read_check`).
  `brief` true, or absent without `body_offset`, still gives the brief answer.
- `ops/objects.json#/$defs/params_github_get_issue`: the optional parameters `body_offset` and `comment_offset`.
  `comment_offset` takes `comments_per_page` 1 and no `body_offset` above 0 (`checks._issue_read_check`).
  `comments_page` now has the maximum 100000 instead of 1000, with the rule that `comments_page` times `comments_per_page` (default 100) is at most 100000 (`checks.MAX_COMMENT_DEPTH`): 1000 pages of 100 as before, and every comment by its page of one, which is the page a `note` names.
- `ops/objects.json#/$defs/result_github_get_pull_request` and `stored_result_github_get_pull_request`: the fields `body_offset` and `body_next_offset` of a full answer.
  The full answer stays within 48 KiB of JSON (`pulls.RESULT_BUDGET`), what a session reads in one answer: the body gives way first, to a part of at least one character that `body_next_offset` continues and that is not `truncated`, then the newest comments, the last files and the title (`truncated`).
  With `body_offset` above 0 the answer continues the body only: one read of the pull request, `files` and `comments` empty.
- `ops/objects.json#/$defs/result_github_get_issue`: the fields `body_offset`, `body_next_offset`, `comment_offset`, `comment_next_offset` and `note`.
  The result stays within 48 KiB as well; comments of the page that do not fit are left out with `truncated` and `note`, and the last one is cut instead of left out.
  On a page of one comment its text starts at `comment_offset` and a cut one goes on with `comment_next_offset`, not `truncated`, so a comment longer than an answer is read whole.
  `comments_next_page` now has the maximum 100000 instead of 1000 (`pages.next_page` with `pages.MAX_COMMENT_DEPTH // comments_per_page`).
  A guest without the change is named no page above 1000, as its contract allows: its executor reads with the former bound.
  `without_body_window` turns a page above 1000 in an answer read for a newer guest (`get_operation` of another session of the task) into null and `truncated`.
  The `note` numbers comments by their place on GitHub's page, so an entry that is no comment of the contract (an author whose account is gone) does not shift them.
- The guest change `src/agent_guest/contract_changes/READABLE-GITHUB-ANSWERS.json` (ADR-491) gives the guest its new contract version.
  The runner gates it with `guest_features.READABLE`: for a guest without the change the executors cut in the former order (comments before the body, `pulls.readable`), and `guest_features.answer_for` leaves the new fields out of the answer (`without_body_window`) and marks a body or comment that starts later or goes on `truncated`.
- **Deploy order: the runners first, then the guest image.**
  An older runner refuses `body_offset` and `comment_offset` as `params_invalid`, so a guest with the change must not meet one; a runner of this version serves an older guest in the former form.
