# The files of the hub call inventory

This directory holds the entries and the routes of the [inventory of the hub calls under rule E-87](../hub-call-inventory.md), one file each.
Git merges by line, so two pull requests that add or change different entries or routes, or add to the same entry, change different files here and never conflict in them.
`tests/platform/hub_call_inventory.py` reads the files for every test, and `tests/platform/test_hub_call_inventory.py` checks them.

## Entries

- An entry is the file `<ID>.md`, named by its ID: a kind letter and the number of the pull request that adds it, such as `M-PR2142.md`, and `M-PR2142-b.md`, `M-PR2142-c.md` for further entries of the same kind of that pull request.
- So two pull requests never add the same file; the entries numbered before this rule, such as `V23.md` or `M4.md`, keep their names, and `tests/platform/test_hub_call_inventory.py` refuses a new numbered one.
- What you add to an entry that is already on `develop` is a file of its own beside it, never a line more in the entry: `<ID>.PR<your number>.md`, such as `V7.PR3427.md` or `F-PR2752.PR3427.md` ([ADR-3427](../adr/3427-an-addition-to-an-inventory-entry-is-a-file-of-its-own.md)).
  It opens with the line `# V7.PR3427` and a blank line, then the list items you add.
  Whoever reads an entry reads its additions with it; they stand right beside it and count as its text for every test.
  An addition to a former entry that another entry took over, which lists it as `- <ID>: ...` (such as V57 in `M-PR4525.md`), is read with the entry that took it over.
- Lines of an entry that are no longer true, such as its `- Repair: `, are replaced in the entry itself, without making it longer.
- `scripts/inventory_additions.py` refuses an entry that grew, in the light check; a branch that began before that script is exempt.
- The kinds are `V` a violation, `M` a held call, `P` a partly measured call, `F` a finding, `A` a statement and `C` a candidate; [the index](../hub-call-inventory.md) describes each kind in its section.
- The file opens with the line `# <ID>` and a blank line, then the entry's list as before, one sentence per line.
- A violation has the lines `- Call: `, `- Cells over the maximum` (`- Cells over 100 ms` in the entries from before 2026-12-30), `- Repair: `, a line of its source (`- Measured` or `- Volume and measurement`) and a figure; a held, partly measured or candidate entry has a line `- Call: `, `- Calls: ` or `- Calls of`; a finding has a line `- What: `.
- A link to another entry links to its file (`[V47](V47.md)`, `[M-PR2142](M-PR2142.md)`), a link to a section of the index to the index (`../hub-call-inventory.md#routes`).
- An open pull request that still adds a numbered entry such as `M74.md` renames it when it takes `develop`: the file becomes `<kind>-PR<its number>.md` with the heading `# <kind>-PR<its number>`, and every link and state naming the old ID, in the route files and elsewhere, names the new one.

## Routes

- Every route of the hub and method is the file `routes/<METHOD>_<path>.md`: the path without its leading `/`, every further `/` as `_`, the braces of a parameter left out and a `:` as `-` (`GET /v1/tasks/{task}` is `routes/GET_v1_tasks_task.md`, `GET /` is `routes/GET_.md`).
- The file is the table header, the separator and the route's one row, exactly as `python scripts/hub_routes.py` prints it, with its state as the last cell.
- A state names an entry as a link to the entry's file, one directory up: `violation [V23](../V23.md)`, `holds [M40](../M40.md)`, `partly measured [P8](../P8.md)`.
- A new route adds its file, a removed route removes it, and a measured or repaired call changes the state in its file.
- After a route file is added or removed, `python3 scripts/response_times.py --routes` adds or removes the route's row in [response-times.csv](../measurements/response-times.csv).
  That file is shared: on a conflict in it, take the base side, run the command again and enter the lines of your own measurements again.

## Coverage

The counts of the routes by state are computed from the route files and never written by hand: `python3 -m tests.platform.hub_call_inventory` prints them.
[coverage-history.md](coverage-history.md) keeps the counts and notes the index held by hand until #2135, frozen.

## Moving an open pull request over

A pull request opened before #2135 that changed `docs/platform/hub-call-inventory.md` moves its change into the files when it takes `develop`:

- In the merge, take `develop`'s side of `docs/platform/hub-call-inventory.md`, then make again there your own changes to the text that stays in the index: the introduction and the preambles of its sections, such as the runs of the volume test under Violations and the preambles of Statements, Candidates and Routes.
- A new entry `### X<n>` becomes the file `X-PR<your number>.md` with the line `# X-PR<your number>`, a blank line and the entry's lines; a changed entry is changed in its file; a removed entry removes its file.
- In the moved text, a link `(#v47)` to another entry becomes `(V47.md)`, a link to a section of the index `(#routes)` becomes `(../hub-call-inventory.md#routes)`, and a relative link `(adr/...)` gains `../`.
- A new or changed row of the table Routes becomes or changes the file `routes/<METHOD>_<path>.md`, with the link of its state as `(../V22.md)` instead of `(#v22)`; a removed row removes its file.
- A link your pull request added outside the inventory to an entry's anchor, such as `hub-call-inventory.md#v47`, points to the entry's file instead, `hub-call-inventory/V47.md`.
- Lines the pull request added to the section Coverage are left out: the counts are computed now, and `coverage-history.md` stays as it is.
- `tests/platform/test_hub_call_inventory.py` fails until every file has its form, every link resolves and the index holds no entry heading and no table row.
