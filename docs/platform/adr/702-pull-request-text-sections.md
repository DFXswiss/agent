# ADR-702: A pull request text may show the sections Production impact and Depends on

Status: Accepted (2026-12-03); amended 2026-12-14 (owner decision): where the repository's `CONTRIBUTING.md` requires them, the sections, the title prefix and the docs-only impact are required and enforced on create, update, merge and auto-merge (section "Amendment of 2026-12-14");
amended again 2026-12-14 (owner decision on pull request 1184): every line of the pull request template is answered (section "Amendment of 2026-12-14: every line of the template is answered");
amended 2026-12-26: the summary is required in English and in German (section "Amendment of 2026-12-26: both summary blocks are required")

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-37](../KONZEPT.md#e-37)
- Deviates from DESIGN.md: no
- Summary: Amends ADR-382: after its summary a pull request text may show the two sections `Production impact` and `Depends on` (also headed `Depends on / conflicts with`), in either order, each once and each at most six sentences or lines; every other visible text stays refused as before, and comments are unchanged

## Context

- The owner reviews pull requests in batches and decided on 2026-12-03 that every pull request text shows two
  sections without unfolding anything: `Production impact` (what changes in production when it is merged) and
  `Depends on` (what must be merged or applied first).
  The rule is written in the team's toolbox, whose PR template
  heads them `## Production impact` and
  `## Depends on / conflicts with`, with five and three bullets, and lets a pull request that changes only Markdown
  show the single line `Production impact: none - docs only` instead.
- The comment gate (ADR-382) lets a pull request text show only its summary; everything else must be inside
  `<details>`.
  A session of the platform could therefore not follow the new rule: the gate refused the sections with
  `summary_too_long`.
  The interim rule had sessions put both sections first inside `<details>`, where the owner does
  not see them at a glance.

## Decision

1. **Only pull request texts.**
   `github.create_pull_request` and `github.update_pull_request` (the texts the gate
   judges with `pull`) may show the sections; a comment keeps the team rule of ADR-382 unchanged.
2. **Which sections.**
   Exactly two: `Production impact` and `Depends on`; `Depends on / conflicts with` is the same
   section as `Depends on`.
   A section starts at a line that is no list item (`- Depends on: #12.` with any bullet
   is text of the section or summary it is in), does not continue a list item or a block quote (a wrapped or lazy line
   is the item's or quote's text; a `#` or HTML heading ends them) and is not indented by four spaces or a tab below a
   paragraph line (it continues that paragraph), and reads, without heading marks (also a closing `##`),
   emphasis and tags (`text_rules._text`), as its name in any case, optionally followed by `:` and text:
   `## Production impact`, `## Depends on ##`, `**Depends on**`, `_Depends on_`, `<h3>Depends on</h3>`, a setext
   heading, `Depends on:` and `Production impact: none - docs only` all start one; a sentence that merely begins with
   the words (`Depends on whether ...`) does not.
3. **Where.**
   After the summary, in either order, each once (`section_repeated`).
   The summary is everything visible
   before the first section and is judged exactly as before (labels, sentence counts).
   A section ends at the next
   section or where a closed `<details>` outside any other starts; visible text after that `<details>` belongs to the
   summary, as before ADR-702.
   A closed `<details>` inside a `<details open>` hides its content but does not end the
   section, whose open block stays visible.
   After the first section no other heading may be visible
   (`section_unknown`): a `#` heading, an HTML heading `<h1>` to `<h6>`, or a setext heading (a line of `=` or `-`
   directly below a paragraph line).
   Below a blank line, a `#` or HTML heading, a thematic break (also a spaced one,
   `- - -`, which is no list item), code, a list item or a block quote - also below a line that continues the item or
   quote, wrapped, lazy or as the item's next paragraph after a blank line, as CommonMark reads it - such a line is a
   thematic break or text and counts as a line.
   Only a list item or block quote whose text is a paragraph is continued
   by the lines below it; one that is empty or holds a heading or a rule is not (`> ## Q`, `>`, `> ---`) - the line
   directly below it is still a thematic break or text, but a later paragraph line may carry a heading, except a list
   item's indented next paragraph after a blank line, which still belongs to the item - and an
   ordered item other than `1.` directly below a paragraph line is text of that paragraph, as in CommonMark.
   The refusal of a setext heading names the line of `=` or `-` and the fix (a blank line above it, or no such line);
   an `EN:` / `DE:` label after a section gets its own message.
   A line indented by four spaces or a tab below a
   paragraph line - also one with `#` marks - continues that paragraph and counts as a line.
   A line of `=` or `-`
   directly below a section's own paragraph heading (`**Depends on**`, also continued over lines) is that heading's
   underline and counts nothing; below a section's own `#` or HTML heading it counts as a line.
   Nor may an `EN:` /
   `DE:` label (`summary_labels`).
   A text whose only visible text is a section has no summary (`summary_missing`, as
   before); a section before a summary that follows later is `summary_missing` with the fix to move the summary above
   the sections.
4. **How long.**
   Each section shows at most six sentences or lines (`SECTION_LIMIT`), counted like the summary
   (ADR-382 section 3: each non-blank visible line at least one sentence; the heading line counts only the text after
   its `:`); more is `section_too_long`.
   Six is the template's longest section (five bullets of one sentence) plus one,
   for a `none` with its one-line reason; like the summary, the detail belongs into `<details>`.
   The bound is fixed,
   not taken from the repository's `Visible summary:` line: the sections have the same shape in every repository,
   and a repository whose rule allows one English sentence still needs room for five bullets.
5. **Refusals.**
   Three new codes, added to ADR-382's table after `summary_too_long`, with their fix in the message:

   | Code | Rule | Fix the message names |
   | --- | --- | --- |
   | `section_unknown` | after a section only the two sections are visible | move the heading and its text into `<details>` |
   | `section_repeated` | each section once | merge them into one |
   | `section_too_long` | at most six sentences or lines per section | keep it short, move the rest into `<details>` |

   The error stays `params_invalid` with the pointer `/params/body` (ADR-382 section 4).

The gate does not require the sections: whether a pull request needs them is the rule of the repository and of the
toolbox, not of the platform, and a draft opened before any code is written has nothing to say yet.
(Superseded on 2026-12-14 for every repository whose `CONTRIBUTING.md` requires them: section "Amendment of
2026-12-14".)
*Rejected:*
taking the section names from the target repository's PR template (one more GitHub read per text, and a template
names its bullets, not a bound); allowing any visible heading after the summary (the gate would no longer keep pull
request texts short); a per-repository bound in `CONTRIBUTING.md` (no repository states one, and the sections have one
shape).

## Consequences

- Sessions of the platform can follow the toolbox rule: both sections visible between the summary and `<details>`.
  The
  interim rule of the toolbox (both sections first inside `<details>`) is no longer needed once this is deployed.
- A visible pull request text grows by at most two section headings and twelve sentences or lines; everything else
  stays hidden.
- A line that starts a section is now read as one also inside a labelled summary: `EN:`, `Depends on: #12.`, `DE:` ...
  used to pass and is now refused with `summary_labels` (the `DE:` block follows a section).
  Such a line belongs into
  the section after the summary.
- Remaining risk: a line that is no heading but looks like one (`**Notes**`) after a section is counted into that
  section, within its bound, rather than refused as `section_unknown`; a paragraph line that is only inline code,
  underlined, is read as code and counted the same way, and so is a heading that does not start its line (`text <h2>Notes</h2>`, `- ## Notes`, `> ## Notes`).
  A section heading written as an HTML heading over several lines
  (`<h2>`, the name, `</h2>`) starts the section at its name line: the `<h2>` line before it counts as a summary line
  (after another section it is `section_unknown`), and the `</h2>` line counts into the section.
  The gate reads a list
  item's next paragraph by its indent alone (two spaces or a tab after a blank line), not by the item's content
  column, and an indented line below a list item as that item's text; a `#` line indented by four spaces below a `#`
  heading is code in CommonMark but is refused here as a heading.
  A line of `-` below a line the gate reads as a
  paragraph but CommonMark does not - an HTML block (`<div>`), a link reference definition (`[a]: http://x`), an empty
  bullet followed by an indented line - is refused as a setext heading, and `Notes`, `    ---`, `===` passes, because
  the gate judges the stripped indented line.
  These cases are rare and err on the strict side or within a section's
  bound.

## Amendment of 2026-12-14: the rule is required and enforced

Context: pull request 1135 changed runner code and showed neither `Production impact` nor `Depends on`; 21 of 31 open pull requests lacked them.
The owner: the hub must have blocked it, because the text did not meet the requirements.
The gate only allowed the sections (point 5 above), nothing checked a text edited on GitHub, and the merge and auto-merge never read the text.

1. **One written rule.**
   `CONTRIBUTING.md`, section "Pull request text", is the single binding definition.
   The gate reads it at the base branch (`pull_text.rule_at`, `text_rules.repo_rule`).
   Besides the `Visible summary:` line, the line `Title: the first eight characters of the session id, then ` - `, then the title.` requires the title prefix (`text_rules.TITLE`: eight lower-case hexadecimal characters, ` - `, the title; which session's id is not checked).
   A line starting `Required sections: `Production impact` and `Depends on`` requires the sections.
   A repository without these lines keeps the rules above unchanged.
2. **Required parts** (`text_rules.required`, `title_of`).
   A pull request that is not Markdown-only shows both sections, each with text (`section_missing`, also for a heading without text) and not the docs-only impact (`docs_only_impact`).
   A Markdown-only pull request shows `Production impact: none - docs only` (an en or em dash is accepted, `DOCS_ONLY`; `docs_only_impact` otherwise) and may show `Depends on`.
   A title without the prefix is `title_prefix`.
   The new codes follow `section_too_long` in the codes of ADR-382 (`text_rules.CODES`).
3. **Markdown-only** is the guard's definition (`agent_cli.readme_only`): every changed path, and the old path of a rename or copy, ends with `.md`, and at least one path changed.
   The platform reads the changed files at GitHub (`pull_text`).
   For a new pull request it reads GitHub's compare of the base with the head branch (the identity's fork's branch when the repository check routed it there); a list of 300 files or more may be cut and is not Markdown-only.
   For an existing one it reads its file list, compared with `changed_files`.
   A pull request with 500 or more changed files (`readme_only.MAX_FILES`, the guard's ceiling) is not Markdown-only without a read, and shows both sections; a list that runs past the page cap is cut, not a read failure.
   A draft without a changed file is not Markdown-only: it is opened before the code and shows the sections it will need.
4. **Release pull requests** of the release automation (`develop` -> `staging`, `staging` -> `main`, from the repository's own branch, opened by a bot) are exempt from every rule (`pull_text.release_of`).
   A session's new pull request is never one.
5. **Create and update** (`text_gate`): only the parts the operation sets are judged.
   An update of the title alone is judged for the title (it may be the fix of a title while the text still breaks the rule).
   An update of the text needs a text that keeps the whole rule; an update of labels or the draft state alone is not judged.
   The pointers are `/params/title` and `/params/body`, the error `params_invalid`, the message `comment_rules=<codes>: ...` as before.
6. **Fail closed.**
   A rule or a file list that does not read is `upstream_error`; an update of a pull request GitHub does not know whose text needs the sections is `not_found`.
   Nothing passes on a read that failed.
7. **Merge** (`merge.text_refusal`): `github.merge` judges the current title and text in its pre-check and again right before the merge call, also a text edited on GitHub outside the platform, and refuses with `rights_denied` and `comment_rules=<codes>: ...`.
   **Auto-merge** reports such a pull request as `criteria` false (the nearest fact, as for a protected base, ADR-695; no change of the contract), and its attempt runs the same check right before the call (`refused` `rights_denied`).
8. **Existing and outside pull requests.**
   The central watch (ADR-608) judges the title and text of every linked open pull request whenever the head, the base branch, the content of the rule on the base, the title or the text changed, so a rule changed on the base is applied in the next round too.
   The rule is read once per base branch, tip and identity for all pull requests of that base read with that identity (`watch._rule_of`); the tip is read from the branch itself (`merge_base._tip`, from the round's batch), not from the pull request's `base.sha`, which GitHub does not move with the base branch.
   A move of the base therefore costs one shared read of the rule per base, and a pull request's changed files are read again only when the rule or the pull request changed (ADR-809 section 3).
   It reports the codes with the link (`text`, empty when it keeps the rule) and hands a text that breaks the rule to the task's live main session as a notice of the platform, once per text and verdict (the pull request's own head, base branch, title, text and author's kind and the codes; a base that only moved tells nothing again).
   The hub keeps the codes on the link's watch row (`hub.pr_link_watch.text_codes`, `text_at`; hub migration `20261214113029_pr_watch_text`) and shows them as `watch.text`.
   The hub's central pull request state (ADR-1137, in progress) reads them with `agent_hub.contexts.watch.nonconforming`.
9. **Reviews.**
   Review 1 and Review 2 count a title or text that breaks the rule as a defect (`REVIEW.md`, "The pull request text"; `docs/a38.md` rule 4; the skill `pr-review`).

*Rejected:* a switch to turn the requirement off (it is a fix, not a feature); a dedicated auto-merge reason
(`pull_text`) - it needs a change of the contract, the hub's reasons and the web; the nearest fact keeps the hub from
ordering a merge `github.merge` refuses, and the link's `watch.text` names the codes; requiring the prefix of the
calling session's own id (a subagent may open the pull request of its main session's task).

## Amendment of 2026-12-14: every line of the template is answered

Context: pull request 1184 showed both headings, but its sections were free prose without the lines of the team's pull request template.
The owner: the hub must block the creation of such non-conforming pull request texts and prevent it technically.
The team's norm requires the bullet lines of the template, each answered, `none` only with a reason; the amendment above required only the headings.

1. **The template.**
   `.github/PULL_REQUEST_TEMPLATE.md` holds both sections with the lines of the team's template: `Running processes`, `Customers and partners`, `Data changes`, `Deploy concerns`, `Who has to act after the merge` under `## Production impact`, and `Companion PRs`, `PRs touching the same files or functions`, `Merge order` under `## Depends on / conflicts with`.
   Each line's placeholder is an HTML comment, which the check reads as no answer, so the template left unedited is refused.
2. **The lines are written in `CONTRIBUTING.md`.**
   The lines ``Lines of `Production impact`: ...`` and ``Lines of `Depends on`: ...`` of the section "Pull request text" name them (`text_rules.lines_of`, read with the other lines by `text_rules.repo_rule`), so the single binding rule stays the one file; a repository whose `CONTRIBUTING.md` requires the sections but names no lines keeps the amendment above unchanged.
   The template is not read by the check (rejected below).
3. **What a line needs** (`text_rules.unanswered`).
   Each named line is a list item `- <name>: <answer>` (`-`, `*` or `+`, the name in any case, also in bold or in `_..._`) in its own section, shown exactly once there (`section_line_missing`, `section_line_repeated`).
   Its answer follows the colon on the same line or, when nothing follows the colon, is the item's continuation: its indented sub-items or lazy lines up to the next item at the same level.
   The answer is no placeholder: nothing, an HTML comment or another tag, only punctuation, `TODO`, `TBD`, `TBA` or `n/a` (`section_line_empty`); an autolink (`<https://...>`) is an answer.
   An answer that starts with a bare negative - `none`, `nope`, `no`, `nothing`, `nobody`, `not applicable`, `not needed`, `nein`, `kein`, `keine`, `keiner` or `nichts` - gives its reason in at least three more words (`NONE_REASON`; `section_line_none_reason`).
   The negative is found also behind punctuation or emphasis (`(none)`, `_none_`, `- none`, `"none"`), and an answer that is only inline code is judged on its text (`` `none` ``).
   Further lines may follow within the section's limit.
   A missing or empty section stays `section_missing` alone.
4. **Markdown-only.**
   The single line `Production impact: none - docs only` stands for the lines of `Production impact`; `Depends on` stays optional there, and when it is shown it answers its lines like any other.
5. **The limit stays six.**
   Five lines of `Production impact` and three of `Depends on`, each one sentence, fit `SECTION_LIMIT`; an answer of two sentences uses the one spare sentence.
   A list item that is a required line of its section with nothing after its colon (`- Running processes:` with its answer as a sub-item) counts nothing; its sub-items count instead.
   Every other list item that ends in a colon counts as before, so further label items cannot pass the limit.
6. **Refusals.**
   Four new codes follow `section_missing` in `text_rules.CODES`; each refusal names every line it concerns as `<section> / <name>` and the fix.
   They take effect wherever the amendment above judges a text: create, update, merge (pre-check and executor), auto-merge and the watch, whose codes the hub keeps (`pr_text_codes`, `watch.TEXT_CODES`; hub migration `20261214164540_pr_watch_text_lines` widens the check of `hub.pr_link_watch.text_codes`).
   Release pull requests stay exempt.

*Rejected:* reading the line names from the template (one more GitHub read per text and a second place of the rule; `CONTRIBUTING.md` names them once); accepting a section of prose that mentions the names (the norm asks for the lines, and the owner for a hard check); a switch (it is a fix).

## Amendment of 2026-12-23: the page line stands before the summary

The concept [pull request records](../pull-request-records.md), section "The link at the top of the pull request text", puts the address of a pull request's page on the platform as the first line of the text of every pull request of a coordinated repository (pull request #2279, behind the switch `pull_page_link` of `src/agent_hub/features.json`).

1. **The line, behind the switch.**
   Only while the switch `pull_page_link` is on: the hub's copy reads the hub's switches, and the device's copy takes the state the hub publishes in its device state (`limits.pull_page_link`); a device that does not know it judges as before.
   The first line of a pull request text that is exactly such an address, `https://<host>/github/<owner>/<repo>/pull/<number>` (`http` too, for a hub outside the three environments), alone on the line and up to a trailing carriage return, space or tab, stands before the summary.
2. **It counts for no limit.**
   The summary, its labels and the sections are judged on the rest of the text, as if the line were not there (`text_rules.unlinked`, `PAGE_LINE`).
   An address anywhere else, or a first line with anything beside the address, is judged as before.
3. **Both copies change together.**
   The device's rule (`agent_runner.github.text_rules`) and the hub's copy (`agent_hub.automerge.rules.text`) skip the same line, and their parity test covers texts with and without it.
4. **Who writes it.**
   The platform writes the line: the runner when it creates a pull request or changes its text, on the hub's answer at the registration (`agent_hub.operations.pullpage`).
   A text opened or edited on GitHub itself gets the line from the hub's job `pulls.page_link` (pull request #2319), which reads the current text right before it writes it with the line first; an edit of a person between that read and that write is overwritten, an accepted gap, and GitHub keeps the earlier text in the edit history of the description.
   A session never writes it; a text without it keeps the rule as before, and with the switch off a text with it is judged as before.
5. **No new refusal code.**
   The codes of `text_rules.CODES` stay as they are.

## Amendment of 2026-12-26: both summary blocks are required

Every pull request text starts with the same short summary in English and in German; until now the `DE:` block was optional, so most pull requests had none.

1. **The line in `CONTRIBUTING.md`.**
   A line that starts with ``Required summary: both `EN:` and `DE:` `` beside the line `Visible summary:` requires both blocks (`text_rules.Rule.both`); a repository without it keeps the rules above unchanged.
   The line `Visible summary:` stays word for word, because a device or hub of an earlier release reads its limits from it.
2. **The form.**
   Under that rule a label starts its line in bold or plain, with its text behind it or on the next line: `**EN:** <text>`, a blank line, `**DE:** <the same in German>`, then the sections.
   The labels alone on their lines stay valid.
3. **What a missing block holds.**
   A missing `DE:` block is `summary_missing` and a text without a label `EN:` is `summary_labels`, both marked as holding no merge (`text_rules.Broken.holds` false).
   A label without words under it (nothing, or only tags, punctuation, list or quote marks, a link or image without text, or a placeholder) and a text without any summary are a missing block as well; a wholly empty text holds the merge as before.
   A text that reports review results, misplaces its labels or leaves a `<details>` open is held for that as before, and a missing block is named beside it.
   A new text or a change of the text without a block is refused, as for every broken rule.
   The pull request does not leave draft: the hub keeps the fact `summary_both` (`hubfacts.SUMMARY_BOTH`), sets no Ready without it and refuses a requested one with `ready_rule=summary_missing`.
   That holds for the listed, coordinated core repositories, whose facts the hub keeps; the Ready of a pull request outside them (`agent_hub.records.outside_ready`) judges no text.
   `github.merge`, auto-merge and the hub's own merge do not ask it, so a pull request that is ready already merges as before.
   It is no review finding: the task that owns the pull request adds the block on the spot.
   Every other broken rule holds the merge as before, in a repository that also states the line `Required sections:`.
   Where a repository requires only the summary, no broken rule of a text holds a merge: its open pull requests were written before it stated any rule, and wording alone never stops their merge.
4. **Open pull requests.**
   The watch tells the task of a linked open pull request once per text and verdict, as point 8 of the amendment of 2026-12-14 says; its notice says that the pull request does not leave draft and that no merge waits.
   The version of the check (`hubfacts.TEXT_VERSION`) is part of `text_mark`, so every open pull request is judged once more when a release brings a new rule of the check.
   The hub names its own judgement that a text keeps the rule (`text_kept`, `agent_hub.contexts.watch_text`) only when the facts `wording` and `summary_both` are both true and were judged with the current version of the check, so a missing block is never passed over because it holds no merge.
5. **What the check cannot judge.**
   It finds the block, not its language or quality; that the German says the same as the English is the author's duty.

*Rejected:* a new refusal code (it needs a migration of the codes the hub keeps, and `summary_missing` says it); holding the merge as well (wording alone would stop a merge every other rule allows).
