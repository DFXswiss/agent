// The detail of a device on the page "Devices" (the dialog its name in the device table opens): helpers of the screen
// tests that read a device's card. `deviceCard` opens the device's detail - closing the detail of another device first -
// and returns its card; `deviceRow` is the device's row of the table.
import { fireEvent, screen, within } from '@testing-library/react';

const ofDevice = (id: string) => (node: HTMLElement) => node.dataset.device === id;

/** The device's row of the table (undefined while the table shows none). */
export const deviceRow = (id: string): HTMLElement | undefined =>
  screen.queryAllByTestId('devices.item').find((node) => ofDevice(id)(node) && node.dataset.detail === undefined);

/** The device's card in its open detail, opened from its table row when needed (undefined without such a row). */
export function deviceCard(id: string): HTMLElement {
  const card = () =>
    screen.queryAllByTestId('devices.item').find((node) => ofDevice(id)(node) && node.dataset.detail === 'true');
  const open = card();
  if (open !== undefined) return open;
  const dismiss = screen.queryByTestId('devices.detail.dismiss');
  if (dismiss !== null) fireEvent.click(dismiss);
  const row = deviceRow(id);
  if (row === undefined) return undefined as unknown as HTMLElement;
  fireEvent.click(within(row).getByTestId('devices.item.name'));
  return card()!;
}
