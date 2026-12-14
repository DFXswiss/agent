# ADR-702: A pull request text may show the sections Production impact and Depends on

Status: Accepted (2026-12-03)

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
