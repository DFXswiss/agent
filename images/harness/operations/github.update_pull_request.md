<!-- when: to edit a pull request or its labels, or to take it out of draft -->
- `github.update_pull_request` – change the title or text of a pull request, turn it into a draft (`draft` true) or
  mark it ready for review (`draft` false), or replace its labels; name at least one of `title`, `body`, `draft` and
  `labels` (it never merges, closes or approves; `github.update_issue` with `state` closes a pull request).
  The rules of its title and its text stand in the entry of `github.comment`: read it before you write them.
<!-- switch: hub_self_merge -->
  Into `develop` of DFXswiss/agent Review 2 follows the merge (section "Working mode: auto_merge"): there the
  sentence on `draft` false below asks for a valid Review 1 of exactly the current head and no recorded merge blocker
  there; run Review 2 for that head all the same.
<!-- switch end -->
<!-- switch: records_decide -->
  Where records decide (section "Where records decide", case (a)), the Review 1 record and a Review 2 record without
  an open merge blocker at exactly the current head take the place of the two comments in the next sentence.
<!-- switch end -->
  `draft` false is refused with `rights_denied` and `ready_rule=<code>` (ADR-1298) unless a valid Review 1 and a
  clean Review 2 comment of exactly the current head exist (or of a head the visual baseline carry of ADR-1525 keeps
  for it); who asks is no condition (ADR-1905), also where the repository's trusted `.github/pr-guard.json` sets
  `lifecycle.auto_ready`, so take your own finished draft out of draft yourself; a new pull request is always a draft
  (`new_pull_not_draft`):
  `{"type": "github.update_pull_request", "params": {"repo": "example-org/example-repo", "number": 42, "title": "Fix a typo in the README", "body": "One word."}}`
