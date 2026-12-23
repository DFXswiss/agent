# The files of the hub call inventory

This directory holds the entries and the routes of the [inventory of the hub calls under rule E-87](../hub-call-inventory.md), one file each.
Git merges by line, so two pull requests that add or change different entries or routes change different files and never conflict.
`tests/platform/hub_call_inventory.py` reads the files for every test, and `tests/platform/test_hub_call_inventory.py` checks them.

## Entries

- An entry is the file `<ID>.md`, named by its ID: a kind letter and a number without a leading zero, such as `V23.md` or `M3.md`.
- The kinds are `V` a violation, `M` a held call, `P` a partly measured call, `F` a finding, `A` a statement and `C` a candidate; [the index](../hub-call-inventory.md) describes each kind in its section.
- The file opens with the line `# <ID>` and a blank line, then the entry's list as before, one sentence per line.
- A violation has the lines `- Call: `, `- Cells over 100 ms`, `- Repair: `, a line of its source (`- Measured` or `- Volume and measurement`) and a figure; a held, partly measured or candidate entry has a line `- Call: `, `- Calls: ` or `- Calls of`; a finding has a line `- What: `.
- A link to another entry links to its file (`[V47](V47.md)`), a link to a section of the index to the index (`../hub-call-inventory.md#routes`).
- The next free ID of a kind is one above the highest number of that kind among the file names and the IDs the entries, the index and [coverage-history.md](coverage-history.md) name, so the ID of a removed entry is never given again; `python3 -m tests.platform.hub_call_inventory` prints it for every kind.
- Two pull requests that take the same next ID meet as an add/add conflict of the same file name: the one merged second takes the next free ID and names its earlier ID in its text, as before.

## Routes

- Every route of the hub and method is the file `routes/<METHOD>_<path>.md`: the path without its leading `/`, every further `/` as `_`, the braces of a parameter left out and a `:` as `-` (`GET /v1/tasks/{task}` is `routes/GET_v1_tasks_task.md`, `GET /` is `routes/GET_.md`).
- The file is the table header, the separator and the route's one row, exactly as `python scripts/hub_routes.py` prints it, with its state as the last cell.
- A state names an entry as a link to the entry's file, one directory up: `violation [V22](../V22.md)`, `holds [M40](../M40.md)`, `partly measured [P8](../P8.md)`.
- A new route adds its file, a removed route removes it, and a measured or repaired call changes the state in its file.

## Coverage

The counts of the routes by state are computed from the route files and never written by hand: `python3 -m tests.platform.hub_call_inventory` prints them.
[coverage-history.md](coverage-history.md) keeps the counts and notes the index held by hand until #2135, frozen.

## Moving an open pull request over

A pull request opened before #2135 that changed `docs/platform/hub-call-inventory.md` moves its change into the files when it takes `develop`:

- In the merge, take `develop`'s side of `docs/platform/hub-call-inventory.md`, then make again there your own changes to the text that stays in the index: the introduction and the preambles of its sections, such as the runs of the volume test under Violations and the preambles of Statements, Candidates and Routes.
- A new entry `### X<n>` becomes the file `X<n>.md` with the line `# X<n>`, a blank line and the entry's lines; a changed entry is changed in its file; a removed entry removes its file.
- In the moved text, a link `(#v47)` to another entry becomes `(V47.md)`, a link to a section of the index `(#routes)` becomes `(../hub-call-inventory.md#routes)`, and a relative link `(adr/...)` gains `../`.
- A new or changed row of the table Routes becomes or changes the file `routes/<METHOD>_<path>.md`, with the link of its state as `(../V22.md)` instead of `(#v22)`; a removed row removes its file.
- A link your pull request added outside the inventory to an entry's anchor, such as `hub-call-inventory.md#v47`, points to the entry's file instead, `hub-call-inventory/V47.md`.
- Lines the pull request added to the section Coverage are left out: the counts are computed now, and `coverage-history.md` stays as it is.
- The next free ID is the one `python3 -m tests.platform.hub_call_inventory` prints on `develop`: one above the highest number of its kind among the file names and the IDs the entries, the index and `coverage-history.md` name.
- `tests/platform/test_hub_call_inventory.py` fails until every file has its form, every link resolves and the index holds no entry heading and no table row.
