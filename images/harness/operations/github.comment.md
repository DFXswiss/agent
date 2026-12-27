<!-- when: to comment on an issue or a pull request, also a review comment; the rules of every pull request text -->
- `github.comment` – comment on an issue, or on a pull request of a repository that keeps its comments on GitHub, with
  its content only and never with a message to a person.
  What you found about a pull request is a `pull.note`, no comment.
  For an A38 review comment add `"a38_review": true`: the platform posts it only if the guard would count it, otherwise
  the operation fails with the guard's reasons and nothing is posted - one call, no format check of your own.
<!-- switch: records_decide -->
  Where a review is a record (topic `reviews`), no review comment is asked for, posted or needed.
<!-- switch end -->
  These rules hold for every comment and every pull request text; a refusal `comment_rules=<codes>` names the fix:
  - One short English summary sentence is visible, everything else stands inside `<details>`.
  - In the coordinated DFX repositories a pull request text, also of a draft, starts with its summary in both languages:
    `**EN:** <what the change does, in plain sentences>`, a blank line, `**DE:** <the same in natural
    German with correct umlauts>`.
    A missing block holds no merge and is no review finding: add it when your pull request lacks it.
  - After the summary and before `<details>` a pull request text may show `## Production impact` and `## Depends on` (or
    `## Depends on / conflicts with`), in either order, each once and at most six sentences or lines, and no other
    heading.
  - Where the repository's CONTRIBUTING.md requires it, the title starts with the first eight characters of the session
    ID and ` - `, both sections are required, and each answers every line the repository names as `- <name>: <answer>`,
    also `none` with a reason.
    A pull request that changes only Markdown files shows `Production impact: none — docs only` instead.
  - Put the finished text into `body` directly, not into a file of the work VM.

  Nothing you send to GitHub - title, text, comment, issue, label or commit message - names a vendor or a model of AI
  or carries a "Generated with" footer; the one exception is a review comment (topic `reviews-by-comment`).
  File contents are not judged; when a path or a branch name forces such a word, name the case as a point for a person:
  `{"type": "github.comment", "params": {"repo": "example-org/example-repo", "number": 17, "body": "Fixed in the release of today."}}`
