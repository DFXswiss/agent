// E2E-58 (KOR-39, ADR-076, ADR-2911; 06-web.md section 4.0): the open steps and the situation view of an organization's
// home with the whole chain. A real Claude Code session tries to ask a person through the operation `human.question` and
// is refused; it goes on and records what only the person can do as an open step (`person.request` for the task owner).
// The step stands under the open steps of Home with its title (sealed in `task.meta`, opened in the browser), the owner
// gets one `task.attention` notification, and once they close it the step is gone and the platform wakes the same
// session, which finishes its work (a missing connection and refused operations are covered by the hub and web suites:
// GitHub operations are held, ADR-066). A main agent that handed work to a subagent and ended its turn shows under
// "Running" with the phase "Helpers are working" and its subagent in the expandable tree. The hub holds none of the
// texts (plaintext scan). Runs on T1.
import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { PageUser } from '../../../web/e2e/helpers/user.ts';
import { expect, test } from '../fixtures/test.ts';
import { expectNoPlaintext } from '../fixtures/guest.ts';
import type { Orchestrator } from '../fixtures/orchestrator.ts';
import {
  expectAnswerInChat,
  home,
  mainSessions,
  onboard,
  platformDevice,
  poolReady,
  sendPrompt,
  uuid,
} from '../fixtures/platform.ts';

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

/** The number of `session.output` events of a task (sealed; the hub counts only the rows). */
const outputs = async (orchestrator: Orchestrator, task: string): Promise<number> => {
  const rows = await orchestrator.hubQuery<{ count: number }>(
    `SELECT count(*)::int AS count FROM hub.event WHERE task_id = '${uuid(task)}' AND kind = 'session.output'`,
  );
  return rows[0]!.count;
};

test.describe.configure({ mode: 'serial' });

test('@E2E-58 @R-6.6 @needs-vm a session asks nothing and its open step waits on Home until the person closes it', async ({
  page,
  orchestrator,
  authenticator,
}) => {
  test.setTimeout(900_000);
  await orchestrator.loadScenario('model', scenario);
  await platformDevice(orchestrator);
  await poolReady(orchestrator);
  await authenticator('platform');
  const onboarded = await onboard(page, orchestrator, NAME);

  // 1. The question is refused; the agent records the open step and ends its turn.
  const asked = await sendPrompt(page, ASK);
  await expectAnswerInChat(page, 'Everything else is done; one step is open for the person.');
  const operations = await orchestrator.hubQuery<{ type: string; state: string; error_code: string | null }>(
    `SELECT type, state, error_code FROM hub.operation WHERE task_id = '${uuid(asked)}' ORDER BY created_at`,
  );
  expect(operations).toEqual([
    { type: 'human.question', state: 'rejected', error_code: 'question_needs_reason' },
    { type: 'person.request', state: 'succeeded', error_code: null },
  ]);
  await home(page);
  const step = page.getByTestId('home.steps.card').getByTestId('home.steps.open');
  await expect(step).toHaveText(STEP, { timeout: 60_000 });
  await expect(page.getByTestId('home.steps.urgency')).toHaveAttribute('data-urgency', 'high');
  const task = (await step.getAttribute('data-task'))!;
  expect(task).not.toBe(asked);
  await expect
    .poll(async () => (await attentionNotifications(orchestrator, task)).map((row) => row.ref))
    .toEqual([expect.stringMatching(/^needs_decision:assigned:\d+$/)]);

  // 2. The person closes the step: it leaves Home, and the same session is woken and finishes its work.
  const before = await outputs(orchestrator, asked);
  const user = await PageUser.open(page, onboarded.recoveryCode);
  await user.request('PUT', `/v1/tasks/${uuid(task)}/fields`, { status: 'completed' });
  await expect(page.getByTestId('home.steps.card')).toHaveCount(0, { timeout: 60_000 });
  await expect.poll(() => outputs(orchestrator, asked), { timeout: 180_000 }).toBeGreaterThan(before);
  expect(await mainSessions(orchestrator, asked)).toHaveLength(1);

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
