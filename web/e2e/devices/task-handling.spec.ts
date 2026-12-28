// How a task is handled (ADR-1012, 06-web.md section 8.6) against the real hub and the device double, with the
// feature `task_handling` on (the test hub has every feature on, scripts/hub_test_server.py): the form "New task"
// offers the three choices preselected with the organization's setting; "Orchestrator session" sends `handling` and
// the tab "Details" names it; "To-do only" captures the task with `handling: "todo"`; the page "Task handling" of the
// organization shows the hub's defaults, an admin saves another preselection that the form then preselects, and "Back
// to the defaults" with "Save" restores them.
import type { Page, Request } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { pick } from '../helpers/picker.ts';
import { freshUser } from '../helpers/tasks.ts';

const isCreate = (request: Request) => request.method() === 'POST' && /\/v1\/tasks$/.test(request.url());
const isSave = (request: Request) =>
  request.method() === 'PUT' && /\/v1\/orgs\/[^/]+\/task-handling$/.test(request.url());
const TASK_PATH = /\/o\/[^/]+\/t\/([^/?]+)/;
/** DFX's executor and single-session model and its label (`agent_hub.handling.settings.DEFAULTS`, ADR-1012 section 4
 *  and its amendments: the 5.6 Opus model). */
const OPUS = 'claude-opus-5-6';
const OPUS_LABEL = 'Claude Opus 5.6';

/** The page "Task handling" of `org`, signed in again after the navigation. */
async function openSettings(page: Page, org: string): Promise<void> {
  await page.goto(`/o/${org}/settings/task-handling`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('task-handling.form')).toBeVisible();
}

/** The form "New task" of `org`, signed in again after the navigation. */
async function openComposer(page: Page, org: string): Promise<void> {
  await page.goto(`/o/${org}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('composer.prompt')).toBeVisible();
}

test('the form "New task" offers the three choices and sends the chosen handling', async ({ page, baseURL }) => {
  await freshUser(page, baseURL!);
  const choice = page.getByTestId('composer.handling');
  await expect(choice).toBeVisible();
  await expect(page.getByTestId('composer.handling.option')).toHaveText([
    /^To-do only/,
    /^One session/,
    /^Orchestrator session/,
  ]);
  // the organization's preselection of the hub (no setting of its own: DFX's default)
  await expect(choice).toHaveAttribute('data-value', 'session');
  await expect(page.getByTestId('composer.handling.session')).toBeChecked();
  await page.getByTestId('composer.handling.orchestrator').check();
  const created = page.waitForRequest(isCreate);
  await page.getByTestId('composer.prompt').fill('Coordinate the release notes');
  await page.getByTestId('composer.send').click();
  expect((await created).postDataJSON()).toMatchObject({ handling: 'orchestrator' });
  await expect(page).toHaveURL(TASK_PATH);
  await page.getByTestId('task.tabs.details').click();
  // the writer's select "Task handling" names the hub's handling
  await expect(page.getByTestId('task.handling.choice')).toHaveValue('orchestrator');
});

test('"To-do only" captures the task with its handling and starts nothing', async ({ page, baseURL }) => {
  await freshUser(page, baseURL!);
  await page.getByTestId('composer.handling.todo').check();
  // the fields only an agent's start takes are not offered
  await expect(page.getByTestId('composer.model')).toHaveCount(0);
  const created = page.waitForRequest(isCreate);
  await page.getByTestId('composer.prompt').fill('Review the November invoices\n\nAll of them.');
  await page.getByTestId('composer.send').click();
  const body = (await created).postDataJSON() as { events: unknown[]; handling: string };
  expect(body.handling).toBe('todo');
  expect(body.events).toHaveLength(1);
  await expect(page).toHaveURL(TASK_PATH);
  await expect(page.getByTestId('task.handling.choice')).toHaveValue('todo');
});

test('the page "Task handling" shows the defaults, saves a preselection and goes back to the defaults', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  await openSettings(page, user.org);
  await expect(page.getByTestId('task-handling.form')).toHaveAttribute('data-admin', 'true');
  await expect(page.getByTestId('task-handling.stored')).toHaveText('The organization uses the defaults.');
  await expect(page.getByTestId('task-handling.orchestratorModel.default')).toHaveText('Default: Claude Fable 5.2');
  // DFX's defaults: one Opus model for the executor and the single session
  await expect(page.getByTestId('task-handling.executorModel.default')).toHaveText(`Default: ${OPUS_LABEL}`);
  await expect(page.getByTestId('task-handling.sessionModel.select')).toHaveAttribute('data-value', OPUS);
  await expect(page.getByTestId('task-handling.defaultHandling.choice')).toHaveAttribute('data-value', 'session');
  // an admin saves another single-session model and "To-do only" as the preselection
  await pick(page, 'task-handling.sessionModel.select', 'Claude Sonnet 5.5');
  await page.getByTestId('task-handling.defaultHandling.choice').selectOption('todo');
  const saved = page.waitForRequest(isSave);
  await page.getByTestId('task-handling.save').click();
  expect((await saved).postDataJSON()).toEqual({
    orchestrator_model: 'claude-fable-5-2',
    executor_model: OPUS,
    session_model: 'claude-sonnet-5-5',
    default_handling: 'todo',
    default_modes: [],
  });
  await expect(page.getByTestId('task-handling.saved')).toBeVisible();
  await expect(page.getByTestId('task-handling.stored')).toContainText('Set by the organization:');
  // the form "New task" preselects it
  await openComposer(page, user.org);
  await expect(page.getByTestId('composer.handling')).toHaveAttribute('data-value', 'todo');
  // after a reload of the page the hub's row is shown, and "Back to the defaults" with "Save" restores them
  await openSettings(page, user.org);
  await expect(page.getByTestId('task-handling.sessionModel.select')).toHaveValue('Claude Sonnet 5.5');
  await expect(page.getByTestId('task-handling.defaultHandling.choice')).toHaveAttribute('data-value', 'todo');
  await page.getByTestId('task-handling.reset').click();
  const restored = page.waitForRequest(isSave);
  await page.getByTestId('task-handling.save').click();
  expect((await restored).postDataJSON()).toEqual({
    orchestrator_model: 'claude-fable-5-2',
    executor_model: OPUS,
    session_model: OPUS,
    default_handling: 'session',
    default_modes: [],
  });
  await expect(page.getByTestId('task-handling.saved')).toBeVisible();
  await expect(page.getByTestId('task-handling.defaultHandling.choice')).toHaveAttribute('data-value', 'session');
});
