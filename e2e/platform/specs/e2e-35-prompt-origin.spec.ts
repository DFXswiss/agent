// E2E-35 (07-testing.md section 2.1; 05-runner.md section 5.4): prompt origin since KONZEPT E-52. Text typed straight
// into the session's tmux pane (test hook) is no longer refused: the UserPromptSubmit hook accepts it as a turn of no
// platform prompt (`session.hook` `allow`, no `session.prompt_refused`), the model answers it, and it is no signed
// `prompt` event of the task. The test hook types with no terminal attached, so no person held a `write` terminal on
// the pane and the runner gives the turn no acting person (KONZEPT E-58, ADR-680: a typed turn acts for the one person
// attached writing; with a window attached, `tests/platform/runner/github/test_acting_user.py` shows its GitHub step
// running as that person). A further prompt from the chat is accepted as usual; the identical prompt event sent to
// the hub again is replayed and never delivered twice. Runs on T1.
import { readFileSync } from 'node:fs';
import { expect, test } from '../fixtures/test.ts';
import { auditRows, expectNoPlaintext, sessionState, typeIntoPane } from '../fixtures/guest.ts';
import {
  expectAnswerInChat,
  mainSessions,
  onboard,
  platformDevice,
  poolReady,
  sendPrompt,
  taskBodies,
} from '../fixtures/platform.ts';
import { PageUser } from '../../../web/e2e/helpers/user.ts';

const scenario: unknown = JSON.parse(
  readFileSync(new URL('../scenarios/e2e-35-prompt-origin.json', import.meta.url), 'utf8'),
);
const FIRST = 'E2E35-FIRST kz35-prompt-l4q8w1n6: say hello';
const SECOND = 'E2E35-SECOND kz35-second-j7d3m9b2: say hello again';
const TYPED = 'E2E35-TYPED kz35-typed-s5c1t8r4: say hi from the terminal';
const CANARIES = [
  'kz35-prompt-l4q8w1n6',
  'kz35-second-j7d3m9b2',
  'kz35-typed-s5c1t8r4',
  'kz35-answer-t4p8x2c6',
  'kz35-answer-a1f6u3e8',
  'kz35-answer-z9k2o5i7',
  'kz35-name-y2g7h4k1',
];

test.describe.configure({ mode: 'serial' });

// E2E-35 is a T1 test (07-testing.md section 2.1): the T2 run leaves it out.
test.beforeEach(({ e2e }) => {
  test.skip(e2e.topology !== 't1', 'E2E-35 is a T1 test (07-testing.md section 2.1)');
});

test('@E2E-35 @R-6.12 @R-P.5 @needs-vm text typed into the pane runs as a turn without author; platform prompts as before', async ({
  page,
  orchestrator,
  authenticator,
}) => {
  test.setTimeout(420_000);
  await orchestrator.loadScenario('model', scenario);
  await platformDevice(orchestrator);
  await poolReady(orchestrator);
  await authenticator('platform');
  const onboarded = await onboard(page, orchestrator, 'Ada kz35-name-y2g7h4k1');
  const task = await sendPrompt(page, FIRST);
  await expectAnswerInChat(page, 'First platform prompt kz35-answer-a1f6u3e8.');
  const [session] = await mainSessions(orchestrator, task);
  await expect.poll(() => sessionState(orchestrator, session!.id), { timeout: 60_000 }).toBe('idle');

  // Typed into the pane (E-52): the hook accepts it, the model answers it, nothing is refused or audited as refused.
  await typeIntoPane(orchestrator, session!.id, TYPED);
  await expect
    .poll(async () => (await orchestrator.doubleState('model')).consumed, { timeout: 60_000 })
    .toEqual(['first', 'typed']);
  await expectAnswerInChat(page, 'Typed prompt kz35-answer-t4p8x2c6.');
  await expect.poll(() => sessionState(orchestrator, session!.id), { timeout: 60_000 }).toBe('idle');
  expect(await auditRows(orchestrator, task, 'session.prompt_refused')).toEqual([]);
  // KONZEPT E-58: no terminal was attached, so the typed turn acts for nobody and its audit row says so.
  await expect
    .poll(async () => (await auditRows(orchestrator, task, 'session.typed_turn')).map((row) => row.detail), {
      timeout: 60_000,
    })
    .toEqual([{ triggered_by: null, writers: 0 }]);

  // A platform prompt from the chat is accepted.
  await page.getByTestId('chat.composer.prompt').fill(SECOND);
  await page.getByTestId('chat.composer.send').click();
  await expectAnswerInChat(page, 'Second platform prompt kz35-answer-z9k2o5i7.');
  await expect.poll(async () => (await orchestrator.doubleState('model')).ok, { timeout: 60_000 }).toBe(true);
  const state = await orchestrator.doubleState('model');
  expect(state.failures).toEqual([]);
  expect((await taskBodies(page, orchestrator, onboarded, task, 'prompt')).map((body) => body.text)).toEqual([
    FIRST,
    SECOND,
  ]);
  const hooks = await taskBodies(page, orchestrator, onboarded, task, 'session.hook');
  const prompts = hooks.filter((body) => body.event === 'UserPromptSubmit').map((body) => body.decision);
  expect(prompts.filter((decision) => decision === 'block')).toHaveLength(0);
  expect(prompts.filter((decision) => decision === 'allow' || decision === 'none').length).toBeGreaterThanOrEqual(3);

  // The platform repeats the registered second prompt (the identical signed event sent again): the hub replays it
  // and nothing is delivered a second time.
  const user = await PageUser.open(page, onboarded.recoveryCode);
  const [row] = await orchestrator.hubQuery<{ wg_id: string }>(`SELECT wg_id FROM hub.task WHERE id = '${task}'`);
  const listing = (await user.request('GET', `/v1/scopes/${row!.wg_id}/events?task=${task}&kinds=prompt`)) as {
    events: { event: unknown }[];
  };
  const repeated = (await user.request('POST', '/v1/events', { events: [{ event: listing.events[1]!.event }] })) as {
    results: { replayed: boolean }[];
  };
  expect(repeated.results.map((result) => result.replayed)).toEqual([true]);
  await page.waitForTimeout(5000);
  expect((await orchestrator.doubleState('model')).consumed).toEqual(['first', 'typed', 'second']);
  expect(await auditRows(orchestrator, task, 'session.prompt_refused')).toEqual([]);
  expect(await sessionState(orchestrator, session!.id)).toBe('idle');

  await expectNoPlaintext(orchestrator, CANARIES);
});
