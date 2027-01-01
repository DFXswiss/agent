// Shared steps of the specs that read the situations of the open tasks (06-web.md section 4.0): their one place is the
// sub-page `/o/:org/situation?show=…`, which Home links once ("Situations"); every situation stands with its number in
// "More situations", open there; an entry of a list is one line whose other facts and next step are its detail, closed
// until it is asked for. Home itself (a calm landing page, rule E-70, ADR-796) shows the five task states of the
// organization card as its summary and the composer behind "New task with agent" once the organization has a task.
import { expect, type Locator, type Page } from '@playwright/test';

/** Opens the situations from Home the way a person does: the quiet link "Situations" below the cards. */
export async function openSituations(page: Page): Promise<void> {
  await page.getByTestId('home.situations').click();
  await expect(page.getByTestId('home.situation')).toBeVisible();
}

/**
 * Chooses a range of the start page's one period in the header (ADR-4707) in the form the width shows: the segmented
 * control, else the button with the chosen range and its menu.
 */
export async function choosePeriod(page: Page, range: string): Promise<void> {
  const wide = page.getByTestId(`home.period.${range}`);
  const compact = page.getByTestId('home.period.open');
  await expect(wide.or(compact).filter({ visible: true })).toHaveCount(1);
  if (await wide.isVisible()) return wide.click();
  await compact.click();
  await page.getByTestId(`home.period.menu.${range}`).click();
  await expect(page.getByTestId('home.period.menu')).toHaveCount(0);
}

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
 * The number of a situation of the overview (the switch of its list). Every situation stands behind "More situations",
 * built only while that control is open (it stands open on the sub-page): the step opens it first.
 */
export async function tileOf(page: Page, name: string): Promise<Locator> {
  await openMoreTiles(page);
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
