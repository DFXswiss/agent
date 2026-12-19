// The page "Devices" in the DFX Work design (the specs of the device page): a device is a row of the device table, and its name opens its detail -
// the dialog with the device's card (measured values, VM drill-down, charts, its actions).
import type { Locator, Page } from '@playwright/test';

/** The device's row of the table. */
export const deviceRow = (page: Page, id: string): Locator =>
  page.locator(`tr[data-testid="devices.item"][data-device="${id}"]`);

/** The device's card in its open detail (`openDevice` opens it). */
export const device = (page: Page, id: string): Locator =>
  page.locator(`[data-testid="devices.item"][data-device="${id}"][data-detail="true"]`);

/** Opens the detail of the device (closing the detail of another one first) and returns its card. */
export async function openDevice(page: Page, id: string): Promise<Locator> {
  const card = device(page, id);
  if ((await card.count()) > 0) return card;
  const dismiss = page.getByTestId('devices.detail.dismiss');
  if ((await dismiss.count()) > 0) await dismiss.click();
  await deviceRow(page, id).getByTestId('devices.item.name').click();
  await card.waitFor();
  return card;
}
