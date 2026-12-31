// The place of the open page in the header (ADR-4707, 06-web.md section 12.3a): directly after the organization switcher,
// a page may show the one control that sets the whole page. The shell only gives the place: `Header` renders the empty
// element while signed in, `Shell` (`layout.tsx`) keeps it and hands it down, and the page renders its control into it
// with `PageTools`. So the header imports no page, and the control goes with the page that rendered it.
//
// The place takes the width the switcher and the header items leave, never more, and is a size container: a control picks
// its form by that width with a container query, so a long organization name counts as well as a narrow window. Its
// smallest width (4.25rem) is the one a compact control has to fit; with a switcher and four items of 44 px each it is
// what a phone of 360 px has left.
import { createContext, type ReactNode, useContext } from 'react';
import { createPortal } from 'react-dom';

/** The element in the header: null until the header has it, undefined outside the shell. */
export const PageToolsSlot = createContext<HTMLElement | null | undefined>(undefined);

/** The look of the element: no place and no gap while empty; above the page, as its menus open over it. */
export const PAGE_TOOLS_PLACE =
  'relative z-40 flex min-w-[4.25rem] flex-1 items-center [container-type:inline-size] empty:hidden';

/** The page's control in the header; in place where a page is rendered without the shell. */
export function PageTools({ children }: { readonly children: ReactNode }) {
  const slot = useContext(PageToolsSlot);
  if (slot === undefined) return children;
  return slot === null ? null : createPortal(children, slot);
}
