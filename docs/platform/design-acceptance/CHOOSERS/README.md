# Design acceptance of CHOOSERS: choosers of more than ten entries

The pictures of the searched choosers of the web client, as pull request #2862 built them.
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the components `AccessPicker`, `CheckPicker`, `PickerSelect`, `ActionDialog`, `FilterBar` and `OrgSwitcher` of the web client with the client's own stylesheet, on a page made only for the pictures.
The names are simulated data ("Workgroup 1", "Organization 1", …), 24 of each.
It is not the app against a hub: no screen of the app, no shell and no answer of the Agent API is in the pictures, and the titles of the dialogs and the list of devices belong to that page.
They were made at 390, 820 and 1470 CSS px, each light and dark, in a window 900 px high; only `06-small-window` was made at 390x600 alone, light and dark.

**File names.**
`<number>-<name>-<width>-<light|dark>.png`.

- Pictures: `01-access`
  - Screen: a dialog with the access of a new member per workgroup, searched for "2"
  - What it shows: the matches with their number, and both chosen workgroups named with their access although the search hides them
- Pictures: `02-check-boxes`
  - Screen: a dialog with several workgroups to tick, searched for "2"
  - What it shows: the matches with their number, and both ticked workgroups named although the search hides one
- Pictures: `03-select`
  - Screen: the one choice of a form field, opened and searched for "1"
  - What it shows: ten of twelve matches, the marked choice of the arrow keys, the chosen workgroup named, no control for more
- Pictures: `04-menu`
  - Screen: the menu of the organizations in the header, opened
  - What it shows: ten of 24 organizations, the search above them, "Create organization" below
- Pictures: `05-filter-row`
  - Screen: a filter bar above a list, its workgroup filter opened and not searched
  - What it shows: the choices lie over the list, so the fields beside them stay where they are; the chosen workgroup is the marked one
- Pictures: `06-small-window`
  - Screen: the form field of `03-select` in a window of 390x600, the arrow keys at the tenth choice
  - What it shows: the marked choice is scrolled into the window

## Access per workgroup

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Access per workgroup, 390 px, light](01-access-390-light.png) | ![Access per workgroup, 390 px, dark](01-access-390-dark.png) |
| 820 px | ![Access per workgroup, 820 px, light](01-access-820-light.png) | ![Access per workgroup, 820 px, dark](01-access-820-dark.png) |
| 1470 px | ![Access per workgroup, 1470 px, light](01-access-1470-light.png) | ![Access per workgroup, 1470 px, dark](01-access-1470-dark.png) |

## Check boxes

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Check boxes, 390 px, light](02-check-boxes-390-light.png) | ![Check boxes, 390 px, dark](02-check-boxes-390-dark.png) |
| 820 px | ![Check boxes, 820 px, light](02-check-boxes-820-light.png) | ![Check boxes, 820 px, dark](02-check-boxes-820-dark.png) |
| 1470 px | ![Check boxes, 1470 px, light](02-check-boxes-1470-light.png) | ![Check boxes, 1470 px, dark](02-check-boxes-1470-dark.png) |

## Choice of one

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Choice of one, 390 px, light](03-select-390-light.png) | ![Choice of one, 390 px, dark](03-select-390-dark.png) |
| 820 px | ![Choice of one, 820 px, light](03-select-820-light.png) | ![Choice of one, 820 px, dark](03-select-820-dark.png) |
| 1470 px | ![Choice of one, 1470 px, light](03-select-1470-light.png) | ![Choice of one, 1470 px, dark](03-select-1470-dark.png) |

## Organization menu

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Organization menu, 390 px, light](04-menu-390-light.png) | ![Organization menu, 390 px, dark](04-menu-390-dark.png) |
| 820 px | ![Organization menu, 820 px, light](04-menu-820-light.png) | ![Organization menu, 820 px, dark](04-menu-820-dark.png) |
| 1470 px | ![Organization menu, 1470 px, light](04-menu-1470-light.png) | ![Organization menu, 1470 px, dark](04-menu-1470-dark.png) |

## Filter row

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Filter row, 390 px, light](05-filter-row-390-light.png) | ![Filter row, 390 px, dark](05-filter-row-390-dark.png) |
| 820 px | ![Filter row, 820 px, light](05-filter-row-820-light.png) | ![Filter row, 820 px, dark](05-filter-row-820-dark.png) |
| 1470 px | ![Filter row, 1470 px, light](05-filter-row-1470-light.png) | ![Filter row, 1470 px, dark](05-filter-row-1470-dark.png) |

## Small window

| Window | Light | Dark |
|---|---|---|
| 390x600 | ![Small window, 390x600, light](06-small-window-390x600-light.png) | ![Small window, 390x600, dark](06-small-window-390x600-dark.png) |
