# ADR-4707: The period of the start page stands in the header, in the place of the open page

Status: Accepted (2026-12-31), a decision of that day.
It amends [ADR-3861](3861-start-page-overview-only.md) decisions 2, 4 and 5 (where the one period of the page stands), and with it the texts of [ADR-1189](1189-start-page-net-free.md) and [ADR-796](796-calm-pages.md) that name that place.
Amended on 2026-12-31 ([#4760](https://github.com/DFXswiss/agent/pull/4760)): the layer of the place (decision 2), what the button announces, its height and what a change of the form does (decision 3), which form the credit leaves at 1280 px (decision 4) and what the end of the loading leaves alone (decision 5).
Amended on 2027-01-01 ([#5116](https://github.com/DFXswiss/agent/pull/5116)): the hit area of the button, at least 44 px high also from `md`, where the button is visibly 36 px high (decision 3).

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
   Its layer lies above the page and the bottom bar, because its menu opens over them, and below every dialog, whose backdrop covers the control too.
3. **The available width picks the form.**
   The place takes the width the switcher and the header items leave and is a size container.
   From 24rem of it the period is the segmented control, below one button with the chosen range that opens the same ranges one below the other.
   From 27rem, the width of the longest texts of a language (German, 428 px), its ranges keep the 12 px at their sides; from 24rem to there they have 8 px (German, 380 px), each still at least 44 px wide.
   So a long organization name counts as well as a narrow window, and no script picks the form and nothing moves after the first paint.
   The ranges of the segmented control stand in one row and never wrap.
   The menu of the button and the one of the organization switcher close on a press or a focus outside of them (`web/src/ui/hooks/useLeave.ts`), so one of the two is open at a time and neither knows the other.
   A second click on the button closes its menu, also in a browser that gives a clicked button no focus.
   When the width changes the form, an open menu closes, and a focus in the form that went moves to the other one: to the chosen range, or to the button.
   A `ResizeObserver` only notices that change; the styles alone pick the form.
   The button is visibly 44 px high below `md` and 36 px from there, as the organization switcher beside it, also on a touch screen.
   Its hit area is at least 44 px high and 44 px wide at every width (06-web.md §12.1): from `md` it reaches 4 px above and below the visible button, is no wider than it and changes no layout.
   From `md` the sizes of the design hold (06-web.md §12.3a), and no control has another height for a coarse pointer.
   The button is a disclosure: it has `aria-expanded`, names the menu with `aria-controls` while it is open, and has no `aria-haspopup`.
   What it opens is a radio group, and `aria-haspopup` can name only a menu, a list box, a tree, a grid or a dialog, so every value would announce a wrong popup.
   The radio group stays, because both forms are the same choice with the same keys.
4. **The bar never wraps, nothing in it overlaps, and its parts give up width in a fixed order.**
   On a page with such a control, first the search of the header, from the breakpoint `lg` (1101 px): from 256 px down to 160 px.
   So a window of 1280 px without a credit in the bar shows the segmented control beside a short organization name ("DFX") in every language.
   The credit, at most 160 px wide, takes its width from the same bar, so there its balance counts too.
   Beside "DFX" at 1280 px the segmented control stays in English with a balance of two digits before the point ("Credit $12.34").
   A large one in English, as "Credit $123,456.78", and in German already "Guthaben 12,34 $" leave less than 24rem, and the period is its button.
   Then the control itself, down to its button.
   Last the name in the organization switcher and, from 640 px and below `lg`, the words of the credit, each down to a touch target of 44 px.
   "Create", the bell and the account entry keep their size and place, and the bar its 64 px.
   On a page without such a control the search keeps its 256 px unless the bar would not fit otherwise.
5. **Everything else of the period stays.**
   The ranges, the default of 24 hours, the address `?range=` and what follows the period are those of ADR-3861.
   No request is added or changed.
   The filter is the same element while the page loads and after it, so an open menu and the focus in it outlast the end of the loading.

## Alternatives

- **The header imports the filter and shows it on the start page's address.**
  The header would know a page and its state, and every further page would add a case.
- **A breakpoint of the window picks the form.**
  The free room depends on the name of the organization, the credit and the actions of work management as well.
- **A script measures the free room.**
  It gives the same answer as the container query one paint later, with an observer to keep.

## Consequences

- The start page is one row lower in height, and the period stays at the same place while the page loads another organization.
- Beside a long organization name the search of the start page is narrower although the button leaves room: the styles alone cannot know that the segmented control does not fit in the end.
- The period scrolls away with the header, as it scrolled away with its row.
- A further page that has one control for everything on it can use the same place.
