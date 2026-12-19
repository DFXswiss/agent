// The sheet of a row of the session table (the tab "Sessions" and the card "Sessions" of the session page): its row
// menu's "Details" with what the row does not show itself - the device, the runtime, the usage, the role, who triggered
// the session, why the hub ended it, a subagent's identity and purpose.
import { fireEvent, screen, within } from '@testing-library/react';

/** Opens the sheet of the session row `node` and returns it. */
export function sessionSheet(node: HTMLElement): HTMLElement {
  fireEvent.click(within(node).getByTestId('sessions.menu.more'));
  fireEvent.click(within(node).getByTestId('sessions.details'));
  return screen.getByTestId('sessions.sheet');
}

/** Closes the open sheet of a session row. */
export function closeSessionSheet(): void {
  fireEvent.click(screen.getByTestId('sessions.sheet.dismiss'));
}
