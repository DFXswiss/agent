# Design acceptance of CHOOSERS-REPAIRS: repairs of the searched choosers and of two lists beside other content

The pictures of the places pull request #3443 changed after the reviews of #2862, as that pull request built them.
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the real screens and components of the web client with the client's own stylesheet, on a page made only for the pictures and fed by the simulated hub of the web tests.
Every name and number is simulated data ("Team 1", "Field 1", "repository-1", ...), twelve of each.
It is not the app against a hub: the shell with its header and navigation is not in the pictures.
In `01-situation-filter` the simulated hub answers no counts and holds no tasks, so the counts show a dash and the page says that they could not be loaded.
In `03-vault-policy` and `05-ignored-per-repository` the link's page is the next picture.
They were made at 390, 820 and 1470 CSS px, each light and dark; `05-ignored-per-repository` shows the card alone, `01-situation-filter` and `07-equal-names` the window, the others the whole page.

**File names.**
`<number>-<name>-<width>-<light|dark>.png`.

- Pictures: `01-situation-filter`
  - Screen: the task overview with "More filters and counts" opened
  - What it shows: the situation filter is the shared chooser `PickerSelect` now; with five choices it is a native select and looks as before, above ten it would become a searched field
- Pictures: `02-capture-fields`
  - Screen: the capture form with a topic of twelve custom fields
  - What it shows: ten fields, the search above them and the line that says ten of twelve are shown
- Pictures: `03-vault-policy`
  - Screen: the details of a vault entry released to twelve workgroups
  - What it shows: ten workgroups and the link to the page of all; it names no total, as the hub sends none and the client counts none itself
- Pictures: `04-vault-workgroups`
  - Screen: the page that link opens
  - What it shows: all twelve workgroups with a search, their number and the choice of the order
- Pictures: `05-ignored-per-repository`
  - Screen: the card "Ignored per repository" of an owner with twelve repositories
  - What it shows: ten rows and the link with the total
- Pictures: `06-ignored-repositories`
  - Screen: the page that link opens
  - What it shows: all twelve repositories with a search, their number and the choice of the order
- Pictures: `07-equal-names`
  - Screen: a searched choice of one, searched for "Team 1", which two workgroups are called and ten more contain
  - What it shows: the exact matches stand first and carry a number that tells them apart

## Situation filter

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Situation filter, 390 px, light](01-situation-filter-390-light.png) | ![Situation filter, 390 px, dark](01-situation-filter-390-dark.png) |
| 820 px | ![Situation filter, 820 px, light](01-situation-filter-820-light.png) | ![Situation filter, 820 px, dark](01-situation-filter-820-dark.png) |
| 1470 px | ![Situation filter, 1470 px, light](01-situation-filter-1470-light.png) | ![Situation filter, 1470 px, dark](01-situation-filter-1470-dark.png) |

## Custom fields of the capture form

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Custom fields of the capture form, 390 px, light](02-capture-fields-390-light.png) | ![Custom fields of the capture form, 390 px, dark](02-capture-fields-390-dark.png) |
| 820 px | ![Custom fields of the capture form, 820 px, light](02-capture-fields-820-light.png) | ![Custom fields of the capture form, 820 px, dark](02-capture-fields-820-dark.png) |
| 1470 px | ![Custom fields of the capture form, 1470 px, light](02-capture-fields-1470-light.png) | ![Custom fields of the capture form, 1470 px, dark](02-capture-fields-1470-dark.png) |

## Workgroups of a vault entry

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Workgroups of a vault entry, 390 px, light](03-vault-policy-390-light.png) | ![Workgroups of a vault entry, 390 px, dark](03-vault-policy-390-dark.png) |
| 820 px | ![Workgroups of a vault entry, 820 px, light](03-vault-policy-820-light.png) | ![Workgroups of a vault entry, 820 px, dark](03-vault-policy-820-dark.png) |
| 1470 px | ![Workgroups of a vault entry, 1470 px, light](03-vault-policy-1470-light.png) | ![Workgroups of a vault entry, 1470 px, dark](03-vault-policy-1470-dark.png) |

## Page of the workgroups of a vault entry

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Page of the workgroups of a vault entry, 390 px, light](04-vault-workgroups-390-light.png) | ![Page of the workgroups of a vault entry, 390 px, dark](04-vault-workgroups-390-dark.png) |
| 820 px | ![Page of the workgroups of a vault entry, 820 px, light](04-vault-workgroups-820-light.png) | ![Page of the workgroups of a vault entry, 820 px, dark](04-vault-workgroups-820-dark.png) |
| 1470 px | ![Page of the workgroups of a vault entry, 1470 px, light](04-vault-workgroups-1470-light.png) | ![Page of the workgroups of a vault entry, 1470 px, dark](04-vault-workgroups-1470-dark.png) |

## Ignored entries per repository

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Ignored entries per repository, 390 px, light](05-ignored-per-repository-390-light.png) | ![Ignored entries per repository, 390 px, dark](05-ignored-per-repository-390-dark.png) |
| 820 px | ![Ignored entries per repository, 820 px, light](05-ignored-per-repository-820-light.png) | ![Ignored entries per repository, 820 px, dark](05-ignored-per-repository-820-dark.png) |
| 1470 px | ![Ignored entries per repository, 1470 px, light](05-ignored-per-repository-1470-light.png) | ![Ignored entries per repository, 1470 px, dark](05-ignored-per-repository-1470-dark.png) |

## Page of the ignored entries per repository

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Page of the ignored entries per repository, 390 px, light](06-ignored-repositories-390-light.png) | ![Page of the ignored entries per repository, 390 px, dark](06-ignored-repositories-390-dark.png) |
| 820 px | ![Page of the ignored entries per repository, 820 px, light](06-ignored-repositories-820-light.png) | ![Page of the ignored entries per repository, 820 px, dark](06-ignored-repositories-820-dark.png) |
| 1470 px | ![Page of the ignored entries per repository, 1470 px, light](06-ignored-repositories-1470-light.png) | ![Page of the ignored entries per repository, 1470 px, dark](06-ignored-repositories-1470-dark.png) |

## Search with equal and overlapping names

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Search with equal and overlapping names, 390 px, light](07-equal-names-390-light.png) | ![Search with equal and overlapping names, 390 px, dark](07-equal-names-390-dark.png) |
| 820 px | ![Search with equal and overlapping names, 820 px, light](07-equal-names-820-light.png) | ![Search with equal and overlapping names, 820 px, dark](07-equal-names-820-dark.png) |
| 1470 px | ![Search with equal and overlapping names, 1470 px, light](07-equal-names-1470-light.png) | ![Search with equal and overlapping names, 1470 px, dark](07-equal-names-1470-dark.png) |
