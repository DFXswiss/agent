// Shared steps of the task specs: onboarding with a fresh platform device and sending a prompt from the home screen.
import { expect, type Page } from '@playwright/test';
import { addAuthenticator } from './authenticator.ts';
import { newDevice, TASK_PATH } from './director.ts';
import { type Onboarded, onboard } from './onboard.ts';

export const START_STEPS = [
  'vm_assigning',
  'vm_ready',
  'sandbox_ready',
  'agent_starting',
  'prompt_delivering',
] as const;

/** A new user in a private org; a new platform device is the first candidate (options of `newDevice`). */
export async function freshUser(
  page: Page,
  origin: string,
  device: Parameters<typeof newDevice>[0] = {},
): Promise<Onboarded & { device: string }> {
  await addAuthenticator(page);
  const id = await newDevice(device);
  const onboarded = await onboard(page, { origin });
  return { ...onboarded, device: id };
}

/**
 * Makes the composer of the current page usable. On the start page and on the landing page of a workgroup it stands
 * behind "New task" (calm pages, ADR-796): open by itself only while the organization has no task yet (start page),
 * otherwise opened by its control. The step works for both states and for a page whose composer is always shown; it
 * tries again when the page's first counters change the state while it acts.
 */
export async function openComposer(page: Page): Promise<void> {
  const prompt = page.getByTestId('composer.prompt');
  const toggle = page.getByTestId('home.new.toggle').or(page.getByTestId('tasks.new.toggle'));
  await expect(prompt.or(toggle).first()).toBeVisible();
  await expect(async () => {
    if (!(await prompt.isVisible())) await toggle.click({ timeout: 2000 });
    await expect(prompt).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 20_000 });
}

/**
 * Sends `prompt` from the composer on the current page (opening "New task" when it is closed) and returns the task ID
 * of the task page it lands on. The page
 * opens on the tab "Claude Code" (`?tab=terminal`: the person started an agent; the plain link of a task opens "Details",
 * ADR-105 addendum of 2026-12-02); with `tab` `chat` (the default) the step then opens the Chat tab, where
 * the specs read prompts, outputs and cards.
 */
export async function sendPrompt(page: Page, prompt: string, tab: 'chat' | 'terminal' = 'chat'): Promise<string> {
  await openComposer(page);
  await page.getByTestId('composer.prompt').fill(prompt);
  await withoutDefaultMode(page);
  await page.getByTestId('composer.send').click();
  await expect(page).toHaveURL(TASK_PATH);
  const task = TASK_PATH.exec(page.url())![1]!;
  await expect(page.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
  if (tab === 'chat') await openChat(page);
  return task;
}

/**
 * Leaves the field "Working modes" of a task that starts an agent without the chosen default `coordinator` (ADR-1417,
 * addendum "The chosen default"): the test hub has every feature on, `coordinator_default` too, and the field ticks
 * `coordinator` only once the hub's catalogue has answered. The step waits for the field's `coordinator` (always in the
 * catalogue) and unticks it, so every spec's task is an ordinary one whatever the timing; the default itself is tested
 * in `web/tests/ui/modes.test.tsx`. Not for "To-do only", whose form shows no field and sends no mode.
 */
export async function withoutDefaultMode(page: Page): Promise<void> {
  const check = page
    .locator('[data-testid="composer.mode"][data-mode="coordinator"]')
    .getByTestId('composer.mode.check');
  await expect(check).toBeVisible();
  await check.uncheck();
  await expect(check).not.toBeChecked();
}

/** Opens the Chat tab of the task page (the third tab, after "Details" and "Claude Code"; ADR-105). */
export async function openChat(page: Page): Promise<void> {
  await page.getByTestId('task.tabs.chat').click();
  await expect(page.getByTestId('chat')).toBeVisible();
}

/** "More filters and counts" of the Tasks page (the DFX Work design): one card below the filter card that opens its
 *  controls in place (`MoreFilters` of `ui/screens/tasks/TasksFilterCard.tsx`). */
const TASKS_MORE = 'tasks.filters.more';

/**
 * Opens "More filters" of a task list unless it is open: on the Tasks page the card "More filters and counts", in
 * place; on another list the sheet of its filter bar (ADR-796 C5) with every filter the bar does not show – filters of
 * the bar and the ones with their own controls.
 */
export async function openMoreFilters(page: Page): Promise<void> {
  const card = page.getByTestId(TASKS_MORE);
  if (await card.isVisible()) {
    if ((await card.getAttribute('data-open')) !== 'true') await page.getByTestId(`${TASKS_MORE}.toggle`).click();
    await expect(page.getByTestId(`${TASKS_MORE}.panel`)).toBeVisible();
    return;
  }
  const sheet = page.getByTestId('calm.filter.sheet');
  if (await sheet.isVisible()) return;
  await page.getByTestId('calm.filter.more').click();
  await expect(sheet).toBeVisible();
}

/** Closes "More filters": the card of the Tasks page with its control, the sheet of a filter bar with "Done" (the
 *  sheet is modal, so the list behind it is used once it is closed). */
export async function closeMoreFilters(page: Page): Promise<void> {
  const card = page.getByTestId(TASKS_MORE);
  if (await card.isVisible()) {
    if ((await card.getAttribute('data-open')) === 'true') await page.getByTestId(`${TASKS_MORE}.toggle`).click();
    await expect(page.getByTestId(`${TASKS_MORE}.panel`)).toBeHidden();
    return;
  }
  await page.getByTestId('calm.filter.done').click();
  await expect(page.getByTestId('calm.filter.sheet')).toHaveCount(0);
}

/** No spinner anywhere in the countdown panel (06-web.md sections 1 and 4.4). */
export async function expectNoSpinner(page: Page): Promise<void> {
  const panel = page.getByTestId('countdown.panel');
  await expect(panel.locator('.animate-spin, .animate-pulse, [role="progressbar"]')).toHaveCount(0);
}
