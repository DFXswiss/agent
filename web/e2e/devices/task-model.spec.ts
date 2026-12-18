// The model of a task (ADR-641 section 7, 06-web.md sections 4.1 and 5.2b) against the real hub and the device double:
// the hub's list (`GET /v1/orgs/{org}/models`, built from contracts/model-catalog.example.json and the caller's
// accesses) in the form "New task" – without any access every Claude model says "no access", the retirement day of a
// model and the withheld models with their reasons; with an own API key the models can be chosen and a task created
// with one sends `model_id`; the tab "Details" changes the task's model (`PUT /v1/tasks/{task}/model`) and clears it.
// The used-up quota of a model is covered by the unit tests (`tests/ui/task-model.test.tsx`): it needs a measured
// subscription.
import type { Page, Request } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { freshUser, sendPrompt } from '../helpers/tasks.ts';

const API_KEY = 'api-key-not-real';
/** The default entry while the hub has `task_handling` on ("Default (settings)" only while it is off). */
const DEFAULT = 'Default';
/** The line below the select of "New task" while `task_handling` and `multi_agent` are on
 *  (`model.task.default.order`, 06-web.md section 4.1). */
const DEFAULT_ORDER =
  "Without a chosen model: the model of the workgroup's default agent, else the organization's model for how the task is handled, else the model of your settings.";
/** The line of the tab "Details" for a task whose agent has started (`model.task.default.started`, 06-web.md
 *  section 5.2b). */
const STARTED_ORDER =
  "Without a chosen model: the model of your settings; the organization's model for how a task is handled applies only to a new task and to the first agent of a to-do.";

const isCreate = (request: Request) => request.method() === 'POST' && /\/v1\/tasks$/.test(request.url());
const isModelChange = (request: Request) =>
  request.method() === 'PUT' && /\/v1\/tasks\/[^/]+\/model$/.test(request.url());

/** Stores an own Anthropic API key on the page "Model access" (06-web.md section 8.2, ADR-642), then returns to the
 *  home screen of `org`. */
async function storeApiKey(page: Page, org: string): Promise<void> {
  await page.goto('/subscriptions/access');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('api-key.input').fill(API_KEY);
  await page.getByTestId('api-key.save').click();
  await expect(page.getByTestId('api-key.saved')).toBeVisible();
  await page.goto(`/o/${org}`);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('composer.prompt')).toBeVisible();
}

const option = (page: Page, id: string) => page.getByTestId('composer.model').locator(`option[value="${id}"]`);

test('the form "New task" lists the models with their reasons and sends the chosen one', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const select = page.getByTestId('composer.model');
  await expect(select).toHaveValue('');
  // the suite's hub has `task_handling` (and `multi_agent`) on: the default entry is "Default", and the line below the
  // select names what applies without a chosen model (06-web.md section 4.1, ADR-1012 sections 4 and 7, ADR-1027)
  await expect(select.locator('option').first()).toHaveText(DEFAULT);
  await expect(page.getByTestId('composer.model.default-order')).toHaveText(DEFAULT_ORDER);
  // no access of the person serves a Claude model yet: listed, not selectable, with the reason
  await expect(option(page, 'claude-opus-5-5')).toHaveText('Claude Opus 5.5 – no access');
  await expect(option(page, 'claude-opus-5-5')).toBeDisabled();
  await expect(option(page, 'claude-opus-4-5')).toContainText('retires 2027-01-22');
  // the models the provider withholds, with their reasons
  const withheld = page.getByTestId('composer.model.withheld');
  await expect(withheld).toHaveAttribute('label', 'Not offered by the provider');
  await expect(withheld.locator('option[value="claude-mythos-5-2"]')).toHaveText(
    'Claude Mythos 5.2 – only for organizations the provider verified',
  );
  await expect(withheld.locator('option[value="claude-opus-4-1-20250805"]')).toHaveText('Claude Opus 4.1 – retired');
  await expect(withheld.locator('option:not([disabled])')).toHaveCount(0);
  // an own API key offers them
  await storeApiKey(page, user.org);
  await expect(option(page, 'claude-opus-5-5')).toHaveText('Claude Opus 5.5');
  await expect(option(page, 'claude-opus-5-5')).toBeEnabled();
  await select.selectOption('claude-opus-5-5');
  const created = page.waitForRequest(isCreate);
  await sendPrompt(page, 'Summarize the release notes', 'terminal');
  expect((await created).postDataJSON()).toMatchObject({ model_id: 'claude-opus-5-5' });
  await page.getByTestId('task.tabs.details').click();
  await expect(page.getByTestId('task.model.chosen')).toHaveText('Claude Opus 5.5');
});

test('the tab "Details" changes the model of a task and clears it', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  await storeApiKey(page, user.org);
  await expect(page.getByTestId('composer.model')).toHaveValue('');
  const created = page.waitForRequest(isCreate);
  await sendPrompt(page, 'Write a short plan', 'terminal');
  // "Default": no model_id
  expect((await created).postDataJSON()).not.toHaveProperty('model_id');
  await page.getByTestId('task.tabs.details').click();
  const chosen = page.getByTestId('task.model.chosen');
  // the default entry of section 4.1 (06-web.md section 5.2b), "Default" while `task_handling` is on; the task's
  // agent has started (the prompt started its main session), so the line names the settings' model (ADR-1012
  // section 4, `on_first_start`)
  await expect(chosen).toHaveText(DEFAULT);
  // what the default runs on is named in the picker, not as a sentence under the card's value (the DFX Work design)
  await expect(page.getByTestId('task.model.chosen.order')).toHaveCount(0);
  await page.getByTestId('task.model.change').click();
  await expect(page.getByTestId('task.model.select.default-order')).toHaveText(STARTED_ORDER);
  await expect(page.getByTestId('task.model.next-turn')).toContainText("applies to the task's next session");
  await page.getByTestId('task.model.select').selectOption('claude-sonnet-5-5');
  const chosenChange = page.waitForRequest(isModelChange);
  await page.getByTestId('task.model.save').click();
  expect((await chosenChange).postDataJSON()).toEqual({ model_id: 'claude-sonnet-5-5' });
  await expect(chosen).toHaveText('Claude Sonnet 5.5');
  // after a reload the hub's task row names it
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(chosen).toHaveText('Claude Sonnet 5.5');
  await page.getByTestId('task.model.change').click();
  await page.getByTestId('task.model.select').selectOption('');
  const cleared = page.waitForRequest(isModelChange);
  await page.getByTestId('task.model.save').click();
  expect((await cleared).postDataJSON()).toEqual({ model_id: null });
  await expect(chosen).toHaveText(DEFAULT);
  // a touch target of at least 44 px (06-web.md section 12.1)
  expect((await page.getByTestId('task.model.change').boundingBox())!.height).toBeGreaterThanOrEqual(44);
});
