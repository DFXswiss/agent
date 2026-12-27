<!-- when: to comment on an issue or a pull request, also a review comment; the rules of every pull request text -->
- `github.comment` – comment on an issue, or on a pull request of a repository that keeps its comments on GitHub.
  What you found about a pull request - a merge blocker, a to-do, a hint, a measurement - is a note of `pull.note` and no
  comment: on a pull request of a listed, coordinated core repository the platform refuses a comment that is only a note
  (`params_invalid`, `note_instead`).
  For an A38 review comment add `"a38_review": true`: the
  platform checks the text with the A38 guard's own parser and posts it only if the guard would count it, otherwise
  the operation fails with the guard's reasons and nothing is posted - one call, no format check of your own.
<!-- switch: records_decide -->
  Where a review is a record (topic `reviews`), it is no comment: no review comment is asked for, posted or needed.
<!-- switch end -->
  Every
  comment and pull request text keeps the comment rules: one short English summary sentence visible (or the
  `EN:`/`DE:` summary a repository's CONTRIBUTING.md allows for a pull request text), everything else inside
  `<details>`.
  In the coordinated DFX repositories every pull request text, also of a draft, starts with the same short summary in
  English and in German: `**EN:** <what the change does, in plain sentences>`, a blank line, `**DE:** <the same in
  German>`, then the sections.
  The German says the same in natural German with correct umlauts, not word for word.
  Where the repository's CONTRIBUTING.md requires both (its line `Required summary:`), a text without one of the blocks
  is refused, and a pull request of a listed, coordinated core repository does not leave draft without it
  (`ready_rule=summary_missing`); a missing block alone holds no merge and is no review finding: add it on the spot when
  it is missing on your pull request.
  A pull request text may also show, after its summary and before `<details>`, the sections
  `## Production impact` and `## Depends on` (or `## Depends on / conflicts with`), in either order, each once and at
  most six sentences or lines; no other heading.
  Where the repository's CONTRIBUTING.md requires them (its lines `Title:` and `Required sections:`), the title
  starts with the first eight characters of the session ID and ` - `, and both sections are required - a pull request
  that changes only Markdown files shows `Production impact: none — docs only` instead; `github.merge` and auto-merge
  refuse a pull request whose title or text breaks that rule, also after an edit on GitHub.
  Where its CONTRIBUTING.md also names the lines of the sections (its lines `Lines of`, the lines of the repository's
  pull request template), each section answers every one of them as a list item `- <name>: <answer>`, once, with an
  answer after the colon (no placeholder, no HTML comment); an answer `none` gives its reason in at least three more
  words.
  A text that breaks them is refused with `params_invalid` and a
  message `comment_rules=<codes>: ...` naming each rule and its fix - correct the text and send it again.
  Put the
  finished text into `body` directly, not into a file of the work VM.
  Nothing you send to GitHub - title, text, comment, issue, label or commit message - names a vendor or a model of AI
  or carries a "Generated with" footer; the one exception is a review comment (topic `reviews-by-comment`).
  File contents are not judged; when a path or a branch name forces such a word, name the case as a point for a person.
  A comment carries content of the pull request
  or issue only, never a message to a person (`person.request`):
  `{"type": "github.comment", "params": {"repo": "example-org/example-repo", "number": 17, "body": "Fixed in the release of today."}}`
