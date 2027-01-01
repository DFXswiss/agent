// The place of the open page in the header (ADR-4707, 06-web.md section 12.3a): directly after the organization
// switcher, a page may show the one control that sets the whole page. The shell only gives the place: `Header` renders
// the empty element while signed in, `Shell` (`layout.tsx`) keeps it and hands it down, and the page renders its
// control into it with `PageTools`. So the header imports no page, and the control goes with the page that rendered it.
//
// The place takes the width the switcher and the header items leave, never more, and is a size container: a control
// picks its form by that width with a container query, so a long organization name counts as well as a narrow window.
// From `lg` it asks for 27rem, the segmented control of the start page's period in the longest language. Where the bar
// has less, its parts give up width one after the other, by shrink factors a million apart so that a later part loses
// no visible fraction before its turn: the search of the header items (`PAGE_ITEMS_SHRINK`), this place, then the
// switcher's name.
// Below `lg` the search has a fixed width and the place takes only what is left, so no words are cut for it. Its
// smallest width (4.25rem) is the one a compact control has to fit; with a switcher and four items of 44 px each it is
// what a phone of 360 px has left.
import { createContext, type ReactNode, useContext } from 'react';
import { createPortal } from 'react-dom';

/** The element in the header: null until the header has it, undefined outside the shell. */
export const PageToolsSlot = createContext<HTMLElement | null | undefined>(undefined);

/** The look of the element: no place and no gap while empty. Its layer lies above the page and the bottom bar (`z-30`),
 *  as its menus open over them, and below every dialog (`z-40`, `Sheet`): one opened from the switcher stands before
 *  this element in the document, so on the same layer the control would paint and take clicks above its backdrop. */
export const PAGE_TOOLS_PLACE =
  'relative z-[35] flex min-w-[4.25rem] flex-1 items-center [container-type:inline-size] empty:hidden lg:shrink-[1000000] lg:basis-[27rem]';

/** The header items give up their width (the search's) before the place of the page does. */
export const PAGE_ITEMS_SHRINK = 'lg:shrink-[1000000000000]';

/** The page's control in the header; in place where a page is rendered without the shell. */
export function PageTools({ children }: { readonly children: ReactNode }) {
  const slot = useContext(PageToolsSlot);
  if (slot === undefined) return children;
  return slot === null ? null : createPortal(children, slot);
}
