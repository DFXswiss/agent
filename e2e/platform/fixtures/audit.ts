// The filters of the audit screen (06-web.md section 9.2), as E2E-15 and E2E-22 set them.
import { expect, type Page } from '@playwright/test';
import { pick } from '../../../web/e2e/helpers/picker.ts';

/** What the specs filter by: the action or its group (a searched choice), a task and a session (typed IDs). */
export interface AuditFilter {
  readonly action?: string;
  readonly task?: string;
  readonly session?: string;
}

/**
 * The open audit screen with exactly these filters. Each applies as it is set; "Reset" is there only while one is set,
 * and the typed IDs stand behind "More filters".
 */
export async function filterAudit(page: Page, { action, task, session }: AuditFilter): Promise<void> {
  await expect(page.getByTestId('audit.filters')).toBeVisible({ timeout: 30_000 });
  const reset = page.getByTestId('audit.filter.reset');
  if ((await reset.count()) > 0) await reset.click();
  if (action !== undefined) await pick(page, 'audit.filter.action', action);
  for (const [name, id] of Object.entries({ task, session })) {
    if (id === undefined) continue;
    const more = page.getByTestId('audit.filter.more');
    if ((await more.getAttribute('open')) === null) await more.locator('summary').click();
    await page.getByTestId(`audit.filter.${name}`).fill(id);
  }
  await expect(page.getByTestId('audit.loading')).toHaveCount(0, { timeout: 30_000 });
}
