# ADR-382: The platform refuses comments and pull request texts that break the comment rules

Status: Accepted (2026-12-01); amended by [ADR-702](702-pull-request-text-sections.md) (2026-12-03): after its summary a pull request text may show the sections `Production impact` and `Depends on`, each at most six sentences or lines (refusals `section_unknown`, `section_repeated`, `section_too_long`);
amended by ADR-702's amendment of 2026-12-14: where the repository's `CONTRIBUTING.md` requires them, the sections and
the title prefix are required (refusals `section_missing`, `docs_only_impact`, `title_prefix`) and enforced on create,
update, merge and auto-merge;
amended by ADR-702's second amendment of 2026-12-14: where it also names the lines of the sections, each line is
answered (refusals `section_line_missing`, `section_line_repeated`, `section_line_empty`, `section_line_none_reason`);
amended by [ADR-657](657-no-vendor-or-model-names-in-github-texts.md) (2026-12-04): a review title names the review
session and never a model, and before these rules every text that names a vendor or model of AI is refused.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-37](../KONZEPT.md#e-37)
- Deviates from DESIGN.md: no
- Summary: Before a `github.comment`, `github.create_pull_request` or `github.update_pull_request` is registered, the runner's comment gate judges its text: one short English summary visible (or the `EN:`/`DE:` summary the repository's `CONTRIBUTING.md` allows), everything else in `<details>`;
  an A38 review comment goes through the guard's own parser, a local CI report through the parser of its block and, since [KONZEPT E-80](../KONZEPT.md#e-80), the guard's report gate before it is posted; a pull request text and title carry no A38 marker and no review record title;
  a refusal is `params_invalid` with the pointer `/params/body` and the message `comment_rules=<codes>: …`, recorded as a local rejection in the task's operations

Builds on FIX-02 (the A38 check of `github.comment` `a38_review`, [decisions](../decisions/FIX-02.md)) and
[E-19](../KONZEPT.md#e-19) (exclude the class, not the case): the rule is enforced where the text leaves the
platform, not only in the session's prompt.

## Context

- Tasks post GitHub comments and pull request texts through platform operations, and the platform posted whatever
  text it got.
  A progress comment of 21 unfolded lines, without `<details>`, with the results of both review runs of
  several rounds in one comment, reached a pull request of this repository.
  It broke the visible-summary rule and was
  useless as A38 review evidence, because a comment with both runs counts as neither (`docs/a38.md`, "Review
  completion").
- The rule was written for people and sessions, but nothing checked it.
  A sentence in the session's prompt does not
  stop a text that breaks it.

## Decision

### 1. Where the gate runs: the runner's pre-check, not the hub

The hub never sees the parameters of an operation: they travel in the end-to-end encrypted `operation.params` event
(`agent_hub.operations.register`, 04-crypto.md).
The hub cannot read the text, so it cannot judge it.
The runner is
the platform's component that executes every operation with plaintext parameters; a session cannot bypass it.
The
gate is the pre-check of the three types (`agent_runner.github.text_gate.checked`, after the repository check
`precheck.repo_access`), so a refusal is a **local rejection** (05-runner.md section 12 step 2): the runner registers
the operation `rejected` with its error code, the hub records it in the task's operations and its audit
(`operation.rejected`), no dedupe slot is taken, and a corrected text can be sent at once.
The full message with
every reason goes back to the session in the operation's answer.
An executor failure would come after the dedupe
slot; for `github.create_pull_request` (slot: repository, head and base for 7 days) a corrected retry would then be
answered as a duplicate of the failure.
*Rejected:* a check in the hub (it would need the plaintext); a check in the
guest (a session's sandbox, not the platform); rewriting the text (the session must see what was wrong).

### 2. Which rule binds, in this order

1. The rule the repository states for the kind of text, in its `CONTRIBUTING.md` at the base branch of the pull
   request (`params.base` of a new one, `base.ref` of an existing one, the default branch when GitHub names none):
   the first of `.github/CONTRIBUTING.md`, `CONTRIBUTING.md`, `docs/CONTRIBUTING.md` (GitHub's own order) that
   exists.
   2026-12-22 (ahead of package S6 of ADR-2032, which later replaces this read by the mirror): the hub's facts build (`agent_hub.automerge.rules.text_read.contributing`) asks
   `.github/CONTRIBUTING.md` only when the listing of `.github` at the same ref names it; the order and the file that
   binds stay as above (inventory row H-45 of docs/platform/github-request-inventory/hub.md, note 19).
   2026-12-23 (#2245): the device's comment gate (`agent_runner.github.pull_text.contributing`) does not ask a path GitHub answered `404` for at the same ref less than 300 s ago; the watch and `github.merge` ask every path, and the order and the file that binds stay as above (R-035 and section 1.4 of docs/platform/github-request-inventory/runner-operations.md).
   The rule it states is the line `Visible summary: at most <n> sentences of English, then at most <m>
   sentences of German, labeled `EN:` / `DE:` on their own lines.` (one to ten, in words or digits; the German part
   may be left out).
   That line is a rule of the pull request text: in this repository it stands under "Pull request
   text" (four English and four German sentences), while for comments `CONTRIBUTING.md` says only "English for
   commits and comments".
2. Otherwise the team rule: one English sentence visible, everything else inside `<details>`.

So a pull request text is judged by its repository's rule, and a comment by the team rule, without a request to
GitHub.
A file without that line, an unreadable file or no file leaves the team rule for the pull request text too.
The base branch is the binding one, as for every rule of a pull request: a pull request that changes
`CONTRIBUTING.md` does not change the rule its own text is judged by.

### 3. What is judged

The **visible part** is what GitHub shows unfolded: everything but HTML comments and the content of a closed
`<details>…</details>`.
The content of a `<details open>` is shown, and so is the `<summary>` of a shown `<details>`;
a summary that is a short label (at most 60 characters, no end of a sentence, like `Details`) is no part of the
summary, a longer one or one with sentences counts as a visible line.
`<details>`, `<summary>`, `<br>` and `<p>` break
the line, and `<!-->` / `<!--->` are empty comments that hide nothing, as GitHub reads them; a `<summary>` without
`</summary>` ends at the next `<details>` or `</details>`, and a tag escaped with `\` is text.
A tag inside
inline code or a code block as GitHub renders it (a fence closed by one at least as long or open to the end of the
text, an indented block after a blank line) is text, not a tag, and every line of a visible code block counts (a
pasted log belongs into `<details>`).
Each non-blank visible line counts as at least one sentence; a `.`, `!` or `?`
(maybe closed by emphasis, a bracket or a quote) before a space, a tag or the line end ends one.
No sentence ends
after `e.g.`, `i.e.`, `etc.`, `vs.`, `z.B.`, `bzw.`, `usw.`, after `no.` / `nr.` before a number, or at the `1.` of an
ordered list.
A comment that is one sentence needs no `<details>`.
A repository rule needs
the labels for more, and for a pull request text always: `EN:` first, optionally `DE:`, each alone on its own line and
once.
The judged text is what the operation leaves on GitHub: the `body`, also an empty one, and the empty text of a
new pull request without a `body`; an update without `body` leaves the text as it is and is not judged.
A text with
nothing in it is refused (`summary_missing`) without a request.

The **kind** of a comment comes first:

- An A38 review comment: the guard's marker `A38-REVIEW:v1` (`a38_review.looks_like_review`) or `a38_review: true`.
  Since [KONZEPT E-80](../KONZEPT.md#e-80) the markers of both kinds are read from the raw text as the guard reads
  them, also inside code (the report's by `a38_guard.looks_like_report`), so no record passes as text in a code block;
  and every pass lane names the model its review session ran with, checked against the hub's record of the task's
  subagent sessions (`a38_models`), the one exception of ADR-657.
  Its visible text is fixed by `docs/a38.md` ("Review completion"), so the visible rule does not apply; the
  executor posts it only when the guard's own parser would count it (`a38_review.check_comment`, FIX-02).
  The marker
  alone now starts that check as well, so a review comment without the flag is no longer posted unchecked.
  Both runs
  in one comment fail with the guard's reason `review runs must be separate comments`.
- A local CI report: the marker `DFX-LOCAL-CI:v1`.
  Its block must pass the existing parser
  (`agent_cli.local_ci.parse_comment`); since [KONZEPT E-80](../KONZEPT.md#e-80) the executor posts it only when the guard's own report gate
  would accept it as the author's report of the pull request now (`agent_runner.github.a38_report`: the trusted
  `.github/a38.json` of the base, `verify_report` and the report's facts, in enforce mode its order to the defect-free
  Review 1 of the head), in every repository; one without `.github/a38.json` is refused with the guard's
  `not_configured` sentence.
  The guard
  reads nothing around the block, so the gate keeps that text in the shape `agent a38 run` writes - `EN:`, title,
  one sentence, `DE:`, title, one sentence, everything else in `<details>` - and refuses review results in it like
  in any text: a report block does not carry a comment past the rules.
- A text that is shaped like an A38 review comment (its titles `First review with <model>` / `Second review
  with <model>` and German counterparts, its status line `Ready after N review passes.`, or its lane lines), or that
  reports a review result, without the machine block.
  A review result is a result (`no defects`, `3 findings`,
  `defects = 0`, `approved`, `passed`, `keine Mängel`) that belongs to the review run(s) named right before it
  (`Review 1: no defects`, `Review 2 (Model B): no defects`, `Review 1 and Review 2 found no defects`, `Reviews 1 and
  2: no defects`, `Review 1/2: no defects`, `First review approved`), also inside `<details>`, not inside code.
  A result word elsewhere in the sentence ("Ready for the second
  review now that CI passed.") is no review result; a result stays one when the findings were fixed afterwards
  ("Review 1: 2 findings, fixed in the next commit.").
  A title names the model its review session ran with
  ([KONZEPT E-80](../KONZEPT.md#e-80): `First review with <model label>`, which may contain dots); a comment of
  2026-12-04 to 2026-12-11 names the review session (`First review with Review session <ID>`, ADR-657).
  Either does
  not end like a sentence.
  Since [KONZEPT E-80](../KONZEPT.md#e-80) a line that starts with the guard's title
  prefix - `First review with`, `Second review with`, `Erster Review mit`, `Zweiter Review mit` - has that shape
  whatever follows it (`text_rules.titled`; the trigger was `First review with Review session <ID> on head <sha>: no
  defects (...)`, which ends like a sentence).
  Such a text is refused with the
  guard's reason for a missing marker; when it names both runs, also with `review runs must be separate comments`.
  The example comment of the task - the results of Review 1 and Review 2 of several rounds in one comment - is
  refused this way, also when it hides them in `<details>`.
- Everything else is a text and follows the visible rule.
  A progress note that mentions the word "review" without a
  result ("The second review is running.", "Fixed the 2 findings of the first review.") is a text.

A pull request text is always judged by the visible rule, and it carries no review: the guard reads a review only
from a comment of its own, so a review block or a review result in a pull request text is refused (`review_unmarked`)
like an unmarked review in a comment.
Since [KONZEPT E-80](../KONZEPT.md#e-80) a review record's title and a local CI report marker
(`local_ci_report_invalid`) are refused there as well, and a given title of `github.create_pull_request` or
`github.update_pull_request` is judged the same way (pointer `/params/title`).

### 4. The refusal

`params_invalid` with the pointer `/params/body` (`/params/title` for a pull request title, [KONZEPT E-80](../KONZEPT.md#e-80); the code the formal checks already use for a broken text, as for a
trailer line in a commit message) and the message `comment_rules=<codes>: <one sentence per broken rule>`: each
sentence names the rule, where it is written, and the fix.
Printable ASCII, at most 1024 characters.
The codes:

- Code: `details_unclosed`
  - Rule: every `<details>` is closed and every `</details>` opened
  - Fix the message names: close or open the tag
- Code: `summary_missing`
  - Rule: something outside `<details>` summarises the text; a `DE:` label has text
  - Fix the message names: a one-sentence English summary
- Code: `summary_labels`
  - Rule: `EN:` first, `DE:` optional, each alone on its own line and once, nothing before `EN:`
  - Fix the message names: place the labels
- Code: `summary_too_long`
  - Rule: at most the rule's number of English (and German) sentences or lines visible
  - Fix the message names: keep the summary, move the rest into `<details>`
- Code: `section_unknown`
  - Rule: (ADR-702) after a section of a pull request text no other heading is visible
  - Fix the message names: move the heading and its text into `<details>`
- Code: `section_repeated`
  - Rule: (ADR-702) each section of a pull request text once
  - Fix the message names: merge them into one
- Code: `section_too_long`
  - Rule: (ADR-702) at most six sentences or lines per section
  - Fix the message names: keep it short, move the rest into `<details>`
- Code: `section_line_missing`, `section_line_repeated`
  - Rule: (ADR-702 second amendment of 2026-12-14) each line the repository's `CONTRIBUTING.md` names for a section is shown there once as `- <name>: <answer>`
  - Fix the message names: write each line of the pull request template as that list item; the message names every such line
- Code: `section_line_empty`
  - Rule: (ADR-702 second amendment of 2026-12-14) a line has an answer after its colon, no placeholder or HTML comment
  - Fix the message names: answer the line; the message names every such line
- Code: `section_line_none_reason`
  - Rule: (ADR-702 second amendment of 2026-12-14) an answer `none` gives its reason in at least three more words
  - Fix the message names: write `none - <the reason>`; the message names every such line
- Code: `review_mixed`
  - Rule: the guard: `local CI report and review record must be separate comments`
  - Fix the message names: post them apart
- Code: `review_unmarked`
  - Rule: the guard: `review markers missing or duplicated` (and `review runs must be separate comments` for both runs)
  - Fix the message names: post each run as its own comment as docs/a38.md defines it, with `a38_review: true`
- Code: `local_ci_report_invalid`
  - Rule: the report block parses (`agent_cli.local_ci.parse_comment`); a pull request text carries no report marker ([KONZEPT E-80](../KONZEPT.md#e-80))
  - Fix the message names: post the generated report unchanged, as its own comment

The A38 review check keeps its own refusal (`params_invalid`, `The A38 guard would not count this comment …` with the
guard's reasons), and so does the report check of [KONZEPT E-80](../KONZEPT.md#e-80) (`params_invalid`, `The A38
guard would not accept this local CI report …` with the guard's reasons).
A failure to read the rule at GitHub is `upstream_error`; the session may request the operation
again.
No new error code: an older guest and the web client know `params_invalid`, and the codes travel in the
message.

### 5. Edits

The platform has no operation that edits a comment.
The edits it has - a pull request's text with
`github.update_pull_request` - pass the same gate.
A future type that writes a comment or a pull request text must be
listed in `text_gate.GATED`; a test compares that list with every `github.*` type whose parameters carry `body`
(issue texts stay outside the rule).

## Consequences

- A text that breaks the rules never reaches GitHub, and the session learns which rule it broke and how to fix it.
- A comment costs no extra request to GitHub (the team rule binds it, and an A38 review comment is read by the
  guard's check when it is posted); a pull request text costs one to four `GET` requests (the pull request's base
  branch, then the `CONTRIBUTING.md` paths) before it is refused or registered.
- The review-result test is a pattern over words, not an understanding of the text: an unusual wording of a result
  ("the first review is clean") passes as a text and is then still held to the visible rule.
- The rule of a repository is read from one line of its `CONTRIBUTING.md`.
  A repository that words its rule otherwise
  is judged by the team rule, which is stricter; its refusal names the team rule as the source, so the session sees
  why.
- Remaining risk: a visible text that wraps one sentence over several lines counts as several sentences, and so does a
  German ordinal or date (`am 1. Dezember`); the summary is meant to be short, and the refusal says how many it
  counted.
