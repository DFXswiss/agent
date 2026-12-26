// What a page explains behind an (i) (`src/ui/calm/Info.tsx`): opens the symbol with this test id, reads its text and
// closes it again with Escape, which leaves a dialog the symbol stands in open.
import { expect, type Page } from '@playwright/test';

export async function explained(page: Page, testId: string): Promise<string> {
  await page.getByTestId(testId).click();
  const sheet = page.getByTestId(`${testId}.sheet`);
  await expect(sheet).toBeVisible();
  const text = await page.getByTestId(`${testId}.text`).innerText();
  await page.keyboard.press('Escape');
  await expect(sheet).toHaveCount(0);
  return text;
}
