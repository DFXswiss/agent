// The model of a task (ADR-641 section 7, 06-web.md sections 4.1 and 5.2b) against the real hub and the device double:
// the hub's list (`GET /v1/orgs/{org}/models`, built from contracts/model-catalog.example.json and the caller's
// accesses) in the form "New task" – without any access every Claude model says "no access", the retirement day of a
// model and the withheld models with their reasons; with an own API key the models can be chosen and a task created
// with one sends `model_id`; the tab "Details" changes the task's model (`PUT /v1/tasks/{task}/model`) and clears it.
// The used-up quota of a model is covered by the unit tests (`tests/ui/task-model.test.tsx`): it needs a measured
// subscription.
import type { Page, Request } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { pick, search } from '../helpers/picker.ts';
import { freshUser, sendPrompt } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

const API_KEY = 'api-key-not-real';
/** The default entry while the hub has `task_handling` on ("Default (settings)" only while it is off). */
const DEFAULT = 'Default';
/** The sentence behind the (i) of the model of "New task" while `task_handling` and `multi_agent` are on
 *  (`model.task.default.order`, 06-web.md section 4.1). */
const DEFAULT_ORDER =
  "Without a chosen model: the model of the workgroup's default agent, else the organization's model for how the task is handled, else the model of your settings.";
/** The sentence behind the (i) of the model of the tab "Details" for a task whose agent has started (`model.task.default.started`, 06-web.md
 *  section 5.2b). */
const STARTED_ORDER =
  "Without a chosen model: the model of your settings; the organization's model for how a task is handled applies only to a new task and to the first agent of a to-do.";
/** The organization's role model of a task handled by one session while it has no setting of its own
 *  (`session_model` of `agent_hub.handling.settings.DEFAULTS`, ADR-1012 section 4 and its amendments: the 5.6 Opus
 *  model), and its label. */
const ROLE_MODEL = 'claude-opus-5-6';
const ROLE_LABEL = 'Claude Opus 5.6';
/** The most matches the searched field shows (`PICKER_LIMIT` of `src/ui/lists/Picker.tsx`). */
const SHOWN = 10;
/** The words of each reason a model is withheld for (`model.task.withheld.*`). */
const WITHHELD: Readonly<Record<string, string>> = {
  verified_organizations_only: 'only for organizations the provider verified',
  retired: 'retired',
};

/** What the test reads of the hub's list of models. */
interface HubModels {
  readonly models: readonly { readonly model_id: string; readonly label: string; readonly retires: string | null }[];
  readonly withheld: readonly { readonly model_id: string; readonly label: string; readonly reason: string }[];
}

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

/** The choice of the model `id` in the open field "Model": more than ten models are searched. */
const option = (page: Page, id: string) => page.getByTestId('composer.model.list').locator(`[data-value="${id}"]`);

test('the form "New task" lists the models with their reasons and sends the chosen one', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const select = page.getByTestId('composer.model');
  await expect(select).toHaveAttribute('data-value', '');
  // the suite's hub has `task_handling` (and `multi_agent`) on: the default entry is "Default", and the (i) beside the
  // select names what applies without a chosen model (06-web.md section 4.1, ADR-1012 sections 4 and 7, ADR-1027)
  await expect(select).toHaveValue(DEFAULT);
  await page.getByTestId('composer.model.info').click();
  await expect(page.getByTestId('composer.model.info.text')).toHaveText(DEFAULT_ORDER);
  await page.getByTestId('composer.model.info.close').click();
  // no access of the person serves a Claude model yet: listed, not selectable, with the reason
  await search(page, 'composer.model', 'opus');
  await expect(option(page, 'claude-opus-5-5')).toHaveText('Claude Opus 5.5 – no access');
  await expect(option(page, 'claude-opus-5-5')).toHaveAttribute('aria-disabled', 'true');
  // the hub's list says what the field has to show: on its end day a model moves from the offered to the withheld ones
  const listed = (await (
    await PageUser.open(page, user.recoveryCode)
  ).request('GET', `/v1/orgs/${user.org}/models`)) as HubModels;
  expect([...listed.models, ...listed.withheld].map((item) => item.model_id)).toContain('claude-opus-4-5');
  for (const { model_id, label, retires } of listed.models) {
    if (retires === null) continue;
    const text = `${label} – retires ${retires}`;
    await search(page, 'composer.model', text);
    await expect(option(page, model_id)).toContainText(text);
  }
  // the models the provider withholds, with their reasons: the field shows at most ten matches, so each is searched by
  // its name, and the number of all matches says that the field has no other one
  expect(new Set(listed.withheld.map((item) => item.reason))).toEqual(new Set(Object.keys(WITHHELD)));
  for (const { model_id, label, reason } of listed.withheld) {
    const text = `Not offered by the provider – ${label} – ${WITHHELD[reason]}`;
    await search(page, 'composer.model', text);
    await expect(option(page, model_id)).toContainText(text);
    await expect(option(page, model_id)).toHaveAttribute('aria-disabled', 'true');
  }
  await search(page, 'composer.model', 'Not offered by the provider');
  const total = listed.withheld.length;
  await expect(page.getByTestId(`composer.model.${total > SHOWN ? 'more' : 'count'}`)).toHaveText(
    total > SHOWN ? `Showing ${SHOWN} of ${total} – type to narrow the list` : `Matches: ${total}`,
  );
  // an own API key offers them
  await storeApiKey(page, user.org);
  await search(page, 'composer.model', 'opus');
  await expect(option(page, 'claude-opus-5-5')).toHaveText('Claude Opus 5.5');
  await expect(option(page, 'claude-opus-5-5')).toHaveAttribute('aria-disabled', 'false');
  // a model that is never the role model, so the select below shows the chosen model and not the hub's default
  await select.press('Escape');
  await pick(page, 'composer.model', 'Claude Sonnet 5.5');
  const created = page.waitForRequest(isCreate);
  await sendPrompt(page, 'Summarize the release notes', 'terminal');
  expect((await created).postDataJSON()).toMatchObject({ model_id: 'claude-sonnet-5-5' });
  await page.getByTestId('task.tabs.details').click();
  // the owner's select "Model" of the card "Agent" names the chosen model
  await expect(page.getByTestId('task.model.select')).toHaveValue('Claude Sonnet 5.5');
});

test('the tab "Details" changes the model of a task and clears it', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  await storeApiKey(page, user.org);
  await expect(page.getByTestId('composer.model')).toHaveAttribute('data-value', '');
  const created = page.waitForRequest(isCreate);
  await sendPrompt(page, 'Write a short plan', 'terminal');
  // "Default": no model_id
  expect((await created).postDataJSON()).not.toHaveProperty('model_id');
  await page.getByTestId('task.tabs.details').click();
  // the owner's select "Model" (the DFX Work design): saved at once, no sentence about the next session
  const select = page.getByTestId('task.model.select');
  // a new task without a chosen model is stored with the organization's role model of its handling (ADR-1012
  // section 4; the hub's defaults: `session_model` ROLE_MODEL), and the select names the stored model
  // (`task_row.model_id`, 06-web.md section 5.2b)
  await expect(select).toHaveAttribute('data-value', ROLE_MODEL);
  await expect(select).toHaveValue(ROLE_LABEL);
  await expect(page.getByTestId('task.model.next-turn')).toHaveCount(0);
  const chosenChange = page.waitForRequest(isModelChange);
  await pick(page, 'task.model.select', 'Claude Sonnet 5.5');
  expect((await chosenChange).postDataJSON()).toEqual({ model_id: 'claude-sonnet-5-5' });
  // after a reload the hub's task row names it
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(select).toHaveAttribute('data-value', 'claude-sonnet-5-5');
  const cleared = page.waitForRequest(isModelChange);
  await pick(page, 'task.model.select', DEFAULT);
  expect((await cleared).postDataJSON()).toEqual({ model_id: null });
  // cleared: the default entry of section 4.1 (06-web.md section 5.2b), "Default" while `task_handling` is on; the
  // task's agent has started (the prompt started its main session), so the (i) beside the select names the settings'
  // model (a role model is stored only with a new task, a to-do's first agent or a change of the role, ADR-1012
  // section 4)
  await expect(select).toHaveAttribute('data-value', '');
  await expect(select).toHaveValue(DEFAULT);
  await page.getByTestId('task.model.info').click();
  await expect(page.getByTestId('task.model.info.text')).toContainText(STARTED_ORDER);
  await page.getByTestId('task.model.info.close').click();
  // a touch target of at least 44 px (06-web.md section 12.1)
  expect((await select.boundingBox())!.height).toBeGreaterThanOrEqual(44);
});
