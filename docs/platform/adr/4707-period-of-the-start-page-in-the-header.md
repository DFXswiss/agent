# ADR-4707: The period of the start page stands in the header, in the place of the open page

Status: Accepted (2026-12-31), a decision of that day.
It amends [ADR-3861](3861-start-page-overview-only.md) decisions 2, 4 and 5 (where the one period of the page stands), and with it the texts of [ADR-1189](1189-start-page-net-free.md) and [ADR-796](796-calm-pages.md) that name that place.

- [KONZEPT](../KONZEPT.md): [E-61](../KONZEPT.md#e-61), [E-70](../KONZEPT.md#e-70)
- Deviates from DESIGN.md: no
- Summary: The one period of the start page `/o/:org` stands in the header directly after the organization switcher and takes no row of the page any more.
  The shell gives every page one place there; what stands in it belongs to the page and goes with it.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The period filter of both forms of the start page had a row of its own under the head, with one control in it.
- The header beside the sidebar has free room between the organization switcher and its items at most widths.
- The header must import no page: its parts load before the pages, and it shows no page's control on another page.

## Decision

1. **The place.**
   The period stands in the header directly after the organization switcher, on both forms of the start page (`HomeScreen.tsx`, `NetFreeScreen.tsx`) and on no other page.
   The first tile follows the head of the page directly.
   The visible word "Time range" is left out; it stays the accessible name.
2. **A place of the page, not a control of the header.**
   The shell renders one empty element after the switcher and hands it down (`PageToolsSlot` in `web/src/ui/shell/PageTools.tsx`); a page renders its control into it with `PageTools`.
   The header knows no page, and the control goes with the page that rendered it.
   Empty, the place takes no room.
   It holds the one control that sets the whole page, no navigation ([ADR-765](765-header-without-navigation.md)) and no second one.
3. **The available width picks the form.**
   The place takes the width the switcher and the header items leave and is a size container.
   From 27rem of it, the width of the longest texts of a language (German, 428 px), the period is the segmented control of before; below, it is one button with the chosen range that opens the same ranges one below the other.
   So a long organization name counts as well as a narrow window, and nothing is measured in a script or moves after the first paint.
4. **The bar never wraps and nothing in it overlaps.**
   Where it is too narrow for everything, the name in the organization switcher is cut first, and from 640 px the words of the credit too, each down to a touch target of 44 px.
   The search, "Create", the bell and the account entry keep their size and place, and the bar its 64 px.
5. **Everything else of the period stays.**
   The ranges, the default of 24 hours, the address `?range=` and what follows the period are those of ADR-3861.
   No request is added or changed.

## Alternatives

- **The header imports the filter and shows it on the start page's address.**
  The header would know a page and its state, and every further page would add a case.
- **A breakpoint of the window picks the form.**
  The free room depends on the name of the organization, the credit and the actions of work management as well.
- **A script measures the free room.**
  It gives the same answer as the container query one paint later, with an observer to keep.

## Consequences

- The start page is one row lower in height, and the period stays at the same place while the page loads another organization.
- The period scrolls away with the header, as it scrolled away with its row.
- A further page that has one control for everything on it can use the same place.
