// The choice of an option of a `PickerSelect` (`src/ui/lists/PickerSelect.tsx`), as a person makes it: from the native
// select while the options are few, by a search in the field when there are more than ten.
import type { Locator, Page } from '@playwright/test';

/** Searches the choices of the searched field `testId` for `text`; the field stays open. */
export async function search(page: Page, testId: string, text: string): Promise<void> {
  const field = page.getByTestId(testId);
  await field.click();
  await field.fill(text);
}

/** Chooses the option named `label` of the field `testId`; the search names it exactly. */
export async function pick(page: Page, testId: string, label: string): Promise<void> {
  const field: Locator = page.getByTestId(testId);
  if ((await field.evaluate((element) => element.tagName)) === 'SELECT') {
    await field.selectOption({ label });
    return;
  }
  await search(page, testId, label);
  await page.getByTestId(`${testId}.option`).getByText(label, { exact: true }).click();
}
