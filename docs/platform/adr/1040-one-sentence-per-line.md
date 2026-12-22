# ADR-1040: One sentence per line in Markdown, no prose in table cells, checked in the static job

Status: Accepted (2026-12-12; order of the task owner).
Applies to every git-tracked Markdown file of this repository.

- [KONZEPT](../KONZEPT.md): [E-23](../KONZEPT.md#e-23)
- Deviates from DESIGN.md: no
- Summary: Markdown prose has one sentence per line, no physical line is longer than 400 characters, and a table holds short facts only; a table whose cells hold prose is a list with one entry per row.
  `scripts/check_markdown.py` enforces it in `make platform-lint` (the light job `platform-static`) over every tracked `*.md` file, and `scripts/reflow_markdown.py` converts a file and merges a conflicting file of an older branch sentence by sentence.

(Numbered after its pull request, `adr/README.md`.)

## Context

Git merges by line.
Many pull requests change the same documents at the same time, and the documents of this repository held whole paragraphs, and whole table rows of prose, on one physical line: the endpoint table of `spec/03-api.md` held rows of 1,800 to 2,700 characters, and its longest line had about 17,000.
Two pull requests that changed different facts of the same row conflicted.
The case that led to this ADR: #960 changed one clause of the row `POST /v1/tasks`, #982 appended another clause to the same row, and `git merge-tree --write-tree` of develop and #982 reported a conflict in `docs/platform/spec/03-api.md` and nowhere else.
The same pattern stood in the specification, the ADRs, `KONZEPT.md`, the guide, `agent-parity.md` and `CONTRIBUTING.md`, whose CI paragraph was one line.

## Decision

### 1. The rules

1. **One sentence per line.**
   A line of Markdown prose (a paragraph, also inside a list item or a block quote) holds at most one sentence.
   A long sentence may be broken further at a clause boundary (semantic line breaks); a sentence never shares a line with the next one.
2. **A bound on every line.**
   No physical line of a Markdown file is longer than 400 characters.
3. **Tables hold short facts.**
   No table cell holds more than 120 characters or more than one sentence.
   A table whose cells hold prose is a list instead: one entry per row, the row's first cell as the entry (`<header>: <cell>`), every other non-empty cell as a nested entry `<header>: <cell>`, each with one sentence per line.
4. **An addition is a line of its own.**
   What a work package adds to an existing statement ("WM-16a adds …") is a new line or a new list entry, never a clause appended inside an existing sentence.
   The check enforces this only indirectly: a new sentence must start a new line, and the bound stops a sentence from growing without end.
   A clause appended inside one sentence still passes the check; the review rejects it.

Two pull requests that change different sentences, or different entries of the same list, then merge without conflict.
Changes to the same line, or to two directly neighbouring lines, still conflict: git joins changes that touch each other into one conflict.

### 2. The check

`scripts/check_markdown.py` runs in the required check `platform-pr-check` (step `python3 -I scripts/check_markdown.py`) on ordinary pull requests, including Markdown-only changes, and on pushes to `develop`, `staging` and `main`.
For an ordinary pull request the gate `ci after review 1` reuses a matching dispatch for the current branch and head or starts the check if it is missing (ADR-902).
It also runs in `make platform-lint` (the light job `platform-static` and the platform check `static`, which runs for a change of Markdown files too: `MARKDOWN_PATHS` of `scripts/agent_ci_check.py`).
No heavy suite runs it; the gate's pinned script and the start rule of ADR-902 are unchanged.
It reads every git-tracked `*.md` file (`git ls-files -z -- '*.md'`; outside a git checkout every `*.md` file below the root but `.git` and `node_modules`) and prints one line `<file>:<line>: <rule>: <reason>` per finding.
The exit code is 1 when there is one.
Its rules, exactly:

- `line-length`: a line has more than 400 characters (Unicode code points).
  Exempt are the lines of fenced and indented code blocks, and a line whose content behind its block quote and list markers is a single token without whitespace, such as a long URL.
- `one-sentence-per-line`: a prose line holds a sentence boundary.
  A boundary is a `.`, `!` or `?` outside code spans, link destinations (with their title), HTML tags and autolinks, optionally followed by closing quotes, brackets or emphasis markers (`)]"'“”’»*_`, with the German closing quote `“`),
  then a space or tab, then the start of a new sentence: an upper-case letter or a backtick, optionally behind opening quotes, brackets or emphasis markers (`*_"“„‘'([«`).
  A `.` is no boundary when the word before it is an abbreviation of the check's list (`e.g`, `i.e`, `vs`, `cf`, `z` and `B` of `z. B.` as single letters, `bzw`, `ggf`, `vgl`, `Nr`, month names and others) or a single letter (initials).
  Nor is it after a number of one or two digits that a German month name or its abbreviation follows (a date such as `12. Dezember` or `1. Dez.`, the list `MONTHS`), or that opens the text of the line behind emphasis markers only (a numbering such as `**2. Title**`); after every other number it is a boundary (`ADR-027 section 3. Additive only.`).
  An escaped `\.` never is one.
  A prose line is a line of a paragraph as CommonMark parses it: headings, table rows, HTML blocks, code, front matter and link reference definitions are no prose lines.
  The block scanner of the check follows CommonMark with GitHub tables.
  A list item has to be non-empty and, if ordered, start at 1 only where it would interrupt a paragraph of its own container; a line that leaves the container of the open paragraph ends it with any list item, so `2.` after the paragraph of item `1.` is the next item, and a table ends at any list item.
  It reads every tracked Markdown file, the exempt ones included, exactly like `markdown-it-py` (CommonMark preset with tables): the kind of every line, the list items that open on each line and the text of every prose line behind its container markers; the front matter of six skill files, which `markdown-it-py` does not know without a plugin, is compared as blank lines.
- `table-prose`: a cell of a table has more than 120 characters or holds a sentence boundary.
- `data-table`: an entry of the list of kept tables (below) names a table the file no longer has.
- `html-in-paragraph`: a line right after a line of a paragraph starts with the start tag of a block-level HTML element (`<pre>`, `<script>`, `<style>`, `<textarea>` and the block tags of CommonMark such as `<h2>`, `<div>`, `<dir>`).
  CommonMark ends the paragraph there and reads the lines up to the next blank line as raw HTML, so they are neither rendered as Markdown nor checked; a hard-wrapped code span such as `` `--dir <dir>` `` broke that way.
  A closing tag (`</details>`), a comment and an HTML block after a blank line are no finding.

The heuristic finds the boundaries that matter and almost no false ones; the bound is the backstop for what it misses.
It misses, exactly:
a boundary whose next sentence starts with anything but an upper-case letter or a backtick behind the opening marks (a digit, a lower-case word);
a `.` after a word of the abbreviation list, a single letter, a German date or a numbering in emphasis as above;
a `.`, `!` or `?` behind which, after the listed closing marks, no space or tab follows (`end.Next`, `end.}`);
and every `.`, `!` or `?` inside a code span, a link destination, an HTML tag or an autolink, or escaped by a backslash.
A sentence that ends with `:` or `;` has no boundary by design.

Exemptions, each named in the check:

- **Protected names** (`EXEMPT_NAMES`): every file named `agents.md` in any case (`AGENTS.md` and the former copies of the guide in `docs/platform/` and `web/public/`), which a platform session can neither check out nor write nor commit (ADR-045, ADR-492).
- **Legacy files** (`EXEMPT_FILES`, `EXEMPT_PREFIXES`): the 27 Markdown files outside the platform areas of ADR-001 that `tests/platform/test_legacy_untouched.py` freezes, 16 named files and the 11 of the pilot:
  `README.md`, `PROTOCOL.md`, `KEY-PROTOCOL.md`, `RECORD-PROTOCOL.md`, six files of `docs/` (`a38-job-adapters.md`, `conflict-mandate.md`, `device-protocol.md`, `github-accounts.md`, `github-app-company-identity.md`, `team-record.md`),
  the six legacy skills (`skills/session-store/SKILL.md`, `src/agent_cli/skills/*/SKILL.md`) and the 11 tracked Markdown files of the Browser Use pilot `pilots/browser_use/` (six of them `bench/prompts/*.md`).
  The task asked for every tracked Markdown file; these stay because that test refuses any change of them, and converting one needs an `ORDERED_*` entry for it in that test.
  Frozen, they get no parallel changes and so no conflicts of parallel pull requests; the Browser Use pilot also keeps the exact prompt bytes its recorded results were measured with.
  A file leaves the list in the change that converts it.
  The legacy files that test already lets change (its `ORDERED_*` sets, among them `CONTRIBUTING.md`, `REVIEW.md` and `DESIGN.md`) are converted and checked.
- **Kept tables** (`DATA_TABLES`): a table a concrete rule forces to stay a table; `table-prose` skips its rows, `line-length` holds for them like for every line.
  A test that reads a table as data is no such rule: it reads the list through `tests/platform/doc_rows.py`, which reads a table as well.
  The two entries: the activity catalog and the refused draft ideas of `DESIGN.md`, whose rows `tests/test_order_docs.py` matches as whole lines; that legacy test may not change (ADR-001).
  The two rows of the catalog longer than 400 characters (`usage.snapshot`, `lane.run`) stand in a list right below it.
  `test_the_exemptions_only_shrink` of `tests/platform/test_check_markdown.py` keeps both lists from growing.
  Every other table that tests read as data is a list now: the actions, routes, hosted orchestrator and steps without a person of `agent-parity.md`, the summary and the modules of `runner-logic-inventory.md`, the requirement tables of `spec/01-requirements.md`, the rules and the concordance of `key-model.md`, the register of `spec/15-prerequisites.md`, the metrics of `spec/08-monitoring.md`,
  the workflow table of ADR-902, the adopter's files of `docs/a38.md`
  and the [open deviations](../KONZEPT.md#d-offen) of part D of `KONZEPT.md`; ADR-835 asked that they stay one block without a gap (a blank line ended the former table), and `test_konzept_part_d.py` now checks that the list has no line between its entries that belongs to none.

### 3. The conversion

`scripts/reflow_markdown.py` converted every tracked Markdown file once, and it is the tool for every later reflow.
It changes line breaks, and the prefix of lazy continuation lines, only:

1. A table that breaks `table-prose` or `line-length` and is no kept table becomes a list as rule 3 describes.
   An escaped pipe `\|` of a cell becomes `|`, as the table showed it.
   A pipe inside a code span stays inside its cell: GitHub splits a row at such a pipe and drops the cells beyond the header's, so the text behind it was in the file but not on the page (rows of `spec/03-api.md` such as `POST /v1/tasks`); the list shows it now.
2. A prose line with a sentence boundary is split there; the new line keeps the block quote markers and the indentation of the list item's content.
3. A prose line still longer than the bound is split at the last clause boundary that fits: after `;`, `:` or `,`, before an en or em dash between spaces, at a space, and as the last resort at a space inside a code span (a line break inside a code span renders as a space).
   It never splits inside a link destination or an HTML tag and never where the next line would start a block of its own.
4. A lazy continuation line (a line of the paragraph of a list item or block quote without that container's indentation or markers) gets the prefix of its paragraph's continuation lines, unless it would then become a setext underline or a table's delimiter row, or it starts with an HTML tag.
   Anchor lines such as `<a id="a-1"></a>` so stay at the start of the line, where part C of `KONZEPT.md` and its test keep them.
   It renders the same.
   The first conversion read every list item numbered 2 or higher after the paragraph of the item before as that paragraph's continuation and left the lines it split there without indentation; 3,253 such lines in 340 files got their indentation afterwards, and a reflow of an older version of a file now gives the lines of the converted file, which `--resolve` (section 4) needs.

The conversion was verified file by file, with the results in the pull request:
the text with every run of whitespace as one space is identical before and after (for a converted table: identical after the table's own conversion), and the converter is idempotent;
independently of the converter, the token sequence of every line behind its block quote markers is identical for every file without a converted table, and for a file with one every token of the old file is in the new one;
the HTML of `markdown-it-py` (CommonMark with tables) is identical modulo whitespace for every file but the seven whose tables held the 99 rows with a pipe inside a code span, which now show the text GitHub dropped.
Every later reflow of the pull request (the lines the corrected check found, the indentation of point 4) was verified the same way: the text of every changed file is identical modulo whitespace, and so is its HTML, with two deliberate exceptions.
The table of run objects in `docs/local-ci-v1.md` became a list because a cell held two sentences.
In the three paragraphs `html-in-paragraph` found (ADR-702, `spec/16-ci-runners.md`, `images/harness/RULES.md`) a code span wrapped before `<h2>` or `<dir>` had made the rest of the paragraph raw HTML; rewrapped, it renders as Markdown.

### 4. Branches older than the conversion

A pull request that changed a converted file conflicts once with `develop`.
Merge `develop` as usual, then run `python3 scripts/reflow_markdown.py --resolve <file>...` with the conflicting Markdown files: it reads base, ours and theirs from git's index, reflows each and merges them again with `git merge-file`.
Changes in different sentences then merge; what remains is a conflict of the same sentence, marked as usual.
Lines of the branch that merged without a conflict keep their old form: run `python3 scripts/check_markdown.py` and reflow every file it names with `python3 scripts/reflow_markdown.py <file>...`.
On #982 (the case of the context) the merge of the conversion conflicted in `spec/02-data-model.md`, `spec/03-api.md` and `spec/04-crypto.md`; `--resolve` merged all three without a conflict left, also the clause #960 and #982 had both changed in the row `POST /v1/tasks`, and the reflow of the branch's own lines left the check without a finding.

## Consequences

- Every new or changed Markdown text follows the rules; the required check `platform-pr-check` fails with `file:line` and the rule's name otherwise, before the merge of every pull request.
  The guide (`src/agent_platform/guide.md`) and `CONTRIBUTING.md` state the rule for everyone who writes documentation.
- The step in `.github/workflows/platform-pr-check.yml` is a change of a workflow file and needs a person's review (ADR-692, ADR-902 section "limits").
- Open: the 27 legacy files of `EXEMPT_FILES` (16 named files) and `EXEMPT_PREFIXES` (the 11 of the pilot) stay as they are until an `ORDERED_*` entry of `tests/platform/test_legacy_untouched.py` lets one change.
- Tests that read Markdown read it without its line breaks where a sentence or an entry may now span lines: the digest of part A of `KONZEPT.md` covers the wording with every run of whitespace as one space (`test_konzept.py`), an ADR's index entries may continue on indented lines (`test_docs.py`), and the summary of ADR-902 is read with its continuation lines (`test_ci_start_rule.py`).
  Tests that read a table as data read its list through `tests/platform/doc_rows.py` (`test_agent_parity.py`, `test_without_person.py`, `test_runner_decisions.py`, `test_konzept.py`, `test_key_model.py`, `test_prerequisites.py`, `monitoring/test_assets.py`, `test_konzept_part_d.py`, `test_runner_only_hosts_vms.py`).
