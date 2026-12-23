// The parts of the header shown only while signed in (`Header.tsx`): the discovered header items
// (`shell/header/<area>.tsx` – the organization switcher at the bar's left, the others at its right) and the account
// entry with its menu (`AccountMenu`). They load with the first signed-in screen, in the chunk of the screens a
// signed-in page loads anyway, not with the first load of the app (06-web.md section 12.2): the sign-in screen carries
// none of their code, and the header items load their own parts statically, as they are in that chunk already.
import { headerItems, type HeaderItem } from '../registries/header-items';
import { AccountMenu } from './AccountMenu';

/** The header item at the bar's left (the design's topbar starts with the organization switcher). */
export const START_ITEM = 'org-switcher';

interface Props {
  /** The header items; the discovered ones when absent. */
  readonly items?: readonly HeaderItem[] | undefined;
}

/** The bar's left: the organization switcher. */
export function HeaderStart({ items = headerItems() }: Props) {
  const Start = items.find((item) => item.id === START_ITEM)?.Component;
  return Start === undefined ? null : <Start />;
}

/** The bar's right: the further header items, then the account entry. */
export function HeaderEnd({ items = headerItems() }: Props) {
  return (
    <>
      {items
        .filter((item) => item.id !== START_ITEM)
        .map(({ id, Component }) => (
          <Component key={id} />
        ))}
      <AccountMenu />
    </>
  );
}
