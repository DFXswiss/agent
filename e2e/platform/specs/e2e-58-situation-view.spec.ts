// E2E-58 (KOR-39, ADR-076, ADR-2911; 06-web.md section 4.0): the open steps and the situation view of an organization's
// home with the whole chain. A real Claude Code session tries to ask a person through the operation `human.question`
// and to hand them a step through `person.request`; both are refused, so it decides itself, finishes and names in one
// sentence what it did not do: no task is captured and nothing waits for a person. A person still assigns a task to
// another: that person's Home counts it (ADR-3861) and its tile leads to the open steps, which show it with its title
// (sealed in `task.meta`, opened in the browser), they get one `task.attention` notification, and the step is gone once
// they close it. A main agent that
// handed work to a subagent and ended its turn shows under "Running" with the phase "Helpers are working" and its
// subagent in the expandable tree. The hub holds none of the texts (plaintext scan). Runs on T1.
import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { expectNoPlaintext } from '../fixtures/guest.ts';
import { inviteMember, joinAsNewUser, personOf, visit } from '../fixtures/identity.ts';
import type { Orchestrator } from '../fixtures/orchestrator.ts';
import { expectAnswerInChat, home, platformDevice, poolReady, sendPrompt, uuid } from '../fixtures/platform.ts';

const scenario: unknown = JSON.parse(
  readFileSync(new URL('../scenarios/e2e-58-situation-view.json', import.meta.url), 'utf8'),
);
const ASK = 'E2E58-ASK kz58-prompt-a8d2f5: design the logo';
const STEP = 'Publish the logo kz58-title-t2k8';
const SUB = 'E2E58-SUB kz58-sub-e6y1: get a long review';
const NAME = 'Ada kz58-name-g7u3';
const CANARIES = [
  'kz58-prompt-a8d2f5',
  'kz58-question-r3t8w1',
  'kz58-title-t2k8',
  'kz58-step-c4v9',
  'kz58-done-p6q3z9',
  'kz58-sub-e6y1',
  'kz58-purpose-h4',
  'kz58-name-g7u3',
];

/** The entry of `task` in the group `category` of the situation view. */
const entry = (page: Page, category: string, task: string) =>
  page.getByTestId(`attention.group.${category}`).locator(`[data-testid="attention.item"][data-task="${task}"]`);

/** The hub's `task.attention` notifications of a task (content-free rows). */
const attentionNotifications = (orchestrator: Orchestrator, task: string) =>
  orchestrator.hubQuery<{ ref: string }>(
    `SELECT ref FROM hub.notification WHERE task_id = '${uuid(task)}' AND kind = 'task.attention' ORDER BY created_at`,
  );

test.describe.configure({ mode: 'serial' });

test('@E2E-58 @R-6.6 @needs-vm a session hands nothing to a person, and a task a person assigns waits on Home until it is closed', async ({
  page,
  browser,
  e2e,
  orchestrator,
  authenticator,
}) => {
  test.setTimeout(900_000);
  await orchestrator.loadScenario('model', scenario);
  await platformDevice(orchestrator);
  await poolReady(orchestrator);
  const ada = await personOf(page, await authenticator('platform'), orchestrator, NAME);
  const org = ada.onboarded.org;

  // 1. The question and the step are refused; the session decides itself and finishes. Nothing waits for a person.
  const asked = await sendPrompt(page, ASK);
  await expectAnswerInChat(page, 'I did not publish it, because only its owner may release it');
  const operations = await orchestrator.hubQuery<{ type: string; state: string; error_code: string | null }>(
    `SELECT type, state, error_code FROM hub.operation WHERE task_id = '${uuid(asked)}' ORDER BY created_at`,
  );
  expect(operations).toEqual([
    { type: 'human.question', state: 'rejected', error_code: 'question_needs_reason' },
    { type: 'person.request', state: 'rejected', error_code: 'question_needs_reason' },
  ]);
  const tasks = await orchestrator.hubQuery<{ id: string }>(`SELECT id FROM hub.task WHERE org_id = '${uuid(org)}'`);
  expect(tasks).toEqual([{ id: asked }]);
  expect(await attentionNotifications(orchestrator, asked)).toEqual([]);
  await home(page);
  await expect(page.getByTestId('home.steps')).toHaveAttribute('data-count', '0');

  // 2. A person assigns a task to another: Home of that person counts it and leads to it until they close it.
  const bob = await joinAsNewUser(browser, e2e, await inviteMember(page, org, { role: 'member' }), 'Bob Member');
  const wg = (await ada.user.log(org)).state.defaultWg;
  const [task] = await ada.user.captureTasks(org, wg, [STEP], { assignee_id: bob.user.userId });
  await visit(bob.page, `/o/${org}`);
  const steps = bob.page.getByTestId('home.steps');
  await expect(steps).toHaveAttribute('data-count', '1', { timeout: 60_000 });
  await steps.click();
  const step = bob.page.getByTestId('home.steps.page').getByTestId('home.steps.open');
  await expect(step).toHaveText(STEP, { timeout: 60_000 });
  await expect(step).toHaveAttribute('data-task', task!);
  await expect
    .poll(async () => (await attentionNotifications(orchestrator, task!)).map((row) => row.ref))
    .toEqual([expect.stringMatching(/^needs_decision:assigned:\d+$/)]);
  await bob.user.request('PUT', `/v1/tasks/${uuid(task!)}/fields`, { status: 'completed' });
  await expect(bob.page.getByTestId('home.steps.empty')).toBeVisible({ timeout: 60_000 });
  await home(page);

  // 3. The main agent hands the work to a subagent and ends its turn: "Running", helpers working, the tree.
  const sub = await sendPrompt(page, SUB);
  await expectAnswerInChat(page, 'A helper reviews it; I am done for now.');
  await home(page);
  const running = entry(page, 'working', sub);
  await expect(running).toBeVisible({ timeout: 60_000 });
  await expect(running.getByTestId('attention.item.reason')).toHaveText('Helpers are working', { timeout: 30_000 });
  await running.getByTestId('attention.item.toggle').click();
  await expect(running.getByTestId('attention.tree.node')).toHaveCount(2);
  await expect(entry(page, 'done', sub)).toBeVisible({ timeout: 180_000 });

  await expectNoPlaintext(orchestrator, CANARIES);
});
