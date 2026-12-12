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

`scripts/check_markdown.py` runs in `make platform-lint`, so the light job `platform-static` runs it, without a new workflow and without a heavy suite.
It reads every git-tracked `*.md` file (`git ls-files -z -- '*.md'`; outside a git checkout every `*.md` file below the root but `.git` and `node_modules`) and prints one line `<file>:<line>: <rule>: <reason>` per finding.
The exit code is 1 when there is one.
Its rules, exactly:

- `line-length`: a line has more than 400 characters (Unicode code points).
  Exempt are the lines of fenced and indented code blocks, and a line whose content behind its block quote and list markers is a single token without whitespace, such as a long URL.
- `one-sentence-per-line`: a prose line holds a sentence boundary.
  A boundary is a `.`, `!` or `?` outside code spans, link destinations (with their title), HTML tags and autolinks, optionally followed by closing quotes, brackets or emphasis markers (`)]"'”’»*_`), then a space or tab, then the start of a new sentence: an upper-case letter or a backtick, optionally behind opening quotes, brackets or emphasis markers (`*_"“„‘'([«`).
  A `.` is no boundary when the word before it is an abbreviation of the check's list (`e.g`, `i.e`, `vs`, `cf`, `z` and `B` of `z. B.` as single letters, `bzw`, `ggf`, `vgl`, `Nr`, month names and others), a single letter (initials) or a number of one or two digits (German ordinals and dates such as `12. Dezember`); an escaped `\.` never is.
  A prose line is a line of a paragraph as CommonMark parses it: headings, table rows, HTML blocks, code, front matter and link reference definitions are no prose lines.
  The block scanner of the check follows CommonMark with GitHub tables; it classified every line of the 842 tracked files exactly like `markdown-it-py` (CommonMark preset with tables), apart from the front matter of six skill files, which `markdown-it-py` does not know without a plugin.
- `table-prose`: a cell of a table has more than 120 characters or holds a sentence boundary.
- `data-table`: an entry of the list of data tables (below) names a table the file no longer has.

The heuristic finds the boundaries that matter and almost no false ones; it misses a boundary before a digit or a lower-case word, and the bound is the backstop for what it misses.

Exemptions, each named in the check:

- **Protected names** (`EXEMPT_NAMES`): every file named `agents.md` in any case (`AGENTS.md`, `docs/platform/agents.md`, `web/public/agents.md`), which a platform session can neither check out nor write nor commit (ADR-045, ADR-492).
- **Legacy files** (`EXEMPT_FILES`, `EXEMPT_PREFIXES`): the 21 Markdown files outside the platform areas of ADR-001 that `tests/platform/test_legacy_untouched.py` keeps unchanged unless the owner orders a change:
  `README.md`, `PROTOCOL.md`, `KEY-PROTOCOL.md`, `RECORD-PROTOCOL.md`, six files of `docs/` (`a38-job-adapters.md`, `conflict-mandate.md`, `device-protocol.md`, `github-accounts.md`, `github-app-company-identity.md`, `team-record.md`), the six legacy skills (`skills/session-store/SKILL.md`, `src/agent_cli/skills/*/SKILL.md`) and the Browser Use pilot `pilots/browser_use/`,
  whose benchmark prompts also keep the bytes its recorded results were measured with.
  A file leaves the list in the change that converts it by such an order.
  The legacy files the owner already allowed to change (the `ORDERED_*` sets of that test, among them `CONTRIBUTING.md`, `REVIEW.md` and `DESIGN.md`) are converted and checked.
- **Data tables** (`DATA_TABLES`): a table that a test reads row by row as data keeps its form, and the rules `table-prose` and `line-length` skip its rows.
  Each entry names the file, the header row and the test that reads it; the list may only shrink, and an entry leaves it in the change that makes its test read a list.
  The 19 entries: the tables Actions, Routes and Without a person of `agent-parity.md` (`test_agent_parity.py`, `test_without_person.py`), the summary and the modules of `runner-logic-inventory.md` (`test_runner_decisions.py`), the five kinds of requirement tables of `spec/01-requirements.md` (`test_konzept.py`), the rules and the concordance of `key-model.md` (`test_key_model.py`),
  the register of `spec/15-prerequisites.md` (`test_prerequisites.py`), the metrics of `spec/08-monitoring.md` section 3 (`monitoring/test_assets.py`), the [open deviations](../KONZEPT.md#d-offen) of part D of `KONZEPT.md` (`test_konzept_part_d.py`, one table by ADR-835), the workflow table of ADR-902 and the adopter's files of `docs/a38.md` (`test_ci_start_rule.py`),
  and the activity catalog and the refused draft ideas of `DESIGN.md` (`tests/test_order_docs.py`, a legacy test that stays as it is).
  Their rows still conflict as before; turning them into lists needs a change of each reading test and is open.

### 3. The conversion

`scripts/reflow_markdown.py` converted every tracked Markdown file once, and it is the tool for every later reflow.
It changes line breaks only:

1. A table that breaks `table-prose` or `line-length` and is no data table becomes a list as rule 3 describes.
   An escaped pipe `\|` of a cell becomes `|`, as the table showed it.
   A pipe inside a code span stays inside its cell: GitHub splits a row at such a pipe and drops the cells beyond the header's, so the text behind it was in the file but not on the page (rows of `spec/03-api.md` such as `POST /v1/tasks`); the list shows it now.
2. A prose line with a sentence boundary is split there; the new line keeps the block quote markers and the indentation of the list item's content.
3. A prose line still longer than the bound is split at the last clause boundary that fits: after `;`, `:` or `,`, before an en or em dash between spaces, at a space, and as the last resort at a space inside a code span (a line break inside a code span renders as a space).
   It never splits inside a link destination or an HTML tag and never where the next line would start a block of its own.

The conversion was verified file by file, with the results in the pull request:
the text with every run of whitespace as one space is identical before and after (for a converted table: identical after the table's own conversion), and the converter is idempotent;
independently of the converter, the token sequence of every line behind its block quote markers is identical for every file without a converted table, and for a file with one every token of the old file is in the new one;
the HTML of `markdown-it-py` (CommonMark with tables) is identical modulo whitespace for every file but the seven whose tables held the 99 rows with a pipe inside a code span, which now show the text GitHub dropped.

### 4. Branches older than the conversion

A pull request that changed a converted file conflicts once with `develop`.
Merge `develop` as usual, then run `python3 scripts/reflow_markdown.py --resolve <file>...` with the conflicting Markdown files: it reads base, ours and theirs from git's index, reflows each and merges them again with `git merge-file`.
Changes in different sentences then merge; what remains is a conflict of the same sentence, marked as usual.
Lines of the branch that merged without a conflict keep their old form: run `python3 scripts/check_markdown.py` and reflow every file it names with `python3 scripts/reflow_markdown.py <file>...`.
On #982 (the case of the context) the merge of the conversion conflicted in `spec/02-data-model.md`, `spec/03-api.md` and `spec/04-crypto.md`; `--resolve` merged all three without a conflict left, also the clause #960 and #982 had both changed in the row `POST /v1/tasks`, and the reflow of the branch's own lines left the check without a finding.

## Consequences

- Every new or changed Markdown text follows the rules; `platform-static` fails with `file:line` and the rule's name otherwise.
  The guide (`src/agent_platform/guide.md`) and `CONTRIBUTING.md` state the rule for everyone who writes documentation.
- The gate `ci after review 1` dispatches `platform-static` only for a change that touches its paths (`scripts/`, `src/`, `tests/platform/`, `Makefile` and others, not `docs/`), so a pull request that changes only Markdown gets the check on its push to `develop`, not before; closing that gap needs a change of the gate's pinned script and is a person's decision.
- Open: the data tables of `DATA_TABLES` stay tables until their tests read lists.
- Open: the 21 legacy files of `EXEMPT_FILES` and `EXEMPT_PREFIXES` stay as they are until the owner orders their conversion (ADR-001, `tests/platform/test_legacy_untouched.py`).
- Tests that read Markdown read it without its line breaks where a sentence or an entry may now span lines: the digest of part A of `KONZEPT.md` covers the wording with every run of whitespace as one space (`test_konzept.py`), an ADR's index entries may continue on indented lines (`test_docs.py`), and the summary of ADR-902 is read with its continuation lines (`test_ci_start_rule.py`).
