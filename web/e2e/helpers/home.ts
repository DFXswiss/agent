// Shared steps of the specs that read the start page (06-web.md section 4.0), a calm landing page (rule E-70,
// ADR-796): six situations are figures of the summary, the others stand behind "More situations"; an entry of a list
// is one line whose other facts and next step are its detail, closed until it is asked for; the composer stands
// behind "New task" once the organization has a task.
import { expect, type Locator, type Page } from '@playwright/test';

/** The situations behind "More situations" (`MORE_TILES` of `ui/screens/home/Overview.tsx`). */
const MORE_TILES: readonly string[] = ['paused', 'todo', 'working', 'done'];

/** Opens "More situations" of the overview when it is closed. */
export async function openMoreTiles(page: Page): Promise<void> {
  const toggle = page.getByTestId('overview.more.toggle');
  await expect(async () => {
    if ((await toggle.getAttribute('aria-expanded', { timeout: 2000 })) !== 'true')
      await toggle.click({ timeout: 2000 });
    await expect(toggle).toHaveAttribute('aria-expanded', 'true', { timeout: 2000 });
  }).toPass({ timeout: 20_000 });
}

/**
 * The number of a situation of the overview (the switch of its list). A situation behind "More situations" is built
 * only while that control is open: the step opens it first.
 */
export async function tileOf(page: Page, name: string): Promise<Locator> {
  if (MORE_TILES.includes(name)) await openMoreTiles(page);
  return page.getByTestId(`overview.count.${name}`);
}

/** Shows the list of one situation of the overview and waits until its number is the pressed one. */
export async function showTile(page: Page, name: string): Promise<void> {
  await (await tileOf(page, name)).click();
  // choosing a situation behind "More situations" keeps that control open, so the pressed number stays in the page
  await expect(page.getByTestId(`overview.count.${name}`)).toHaveAttribute('aria-pressed', 'true');
}

/**
 * Opens the detail of an entry (`attention.item`, or `agents.item` with `prefix`): the other columns of the task, its
 * pull requests, its next step and the agent tree stand there, closed until they are asked for.
 */
export async function openDetail(entry: Locator, prefix = 'attention.item'): Promise<void> {
  const toggle = entry.getByTestId(`${prefix}.detail.toggle`);
  await expect(async () => {
    if ((await toggle.getAttribute('aria-expanded', { timeout: 2000 })) !== 'true')
      await toggle.click({ timeout: 2000 });
    await expect(toggle).toHaveAttribute('aria-expanded', 'true', { timeout: 2000 });
  }).toPass({ timeout: 20_000 });
}
