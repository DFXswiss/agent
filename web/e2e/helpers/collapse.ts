// The collapsible monitoring sections of the web client (06-web.md section 12.3c, `ui/calm/Disclosure.tsx`): a section
// is closed while what it shows is calm, so a spec that reads its values opens it first.
import type { Locator, Page } from '@playwright/test';
import { expect } from '../fixtures/test.ts';

/** Opens the section `testId` inside `scope` when it is closed (a section with a warning is open by itself). */
export async function openSection(scope: Locator | Page, testId: string): Promise<void> {
  const toggle = scope.getByTestId(`${testId}.toggle`);
  await expect(toggle).toBeVisible();
  if ((await toggle.getAttribute('aria-expanded')) === 'false') await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
}
