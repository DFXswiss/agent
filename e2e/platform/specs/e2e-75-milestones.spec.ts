// E2E-75 (07-testing.md section 2.1; ADR-1049): a milestone end to end, through the web client against the hub.
// 1. A task opens pull request #1 through the platform operations (checkout, branch, write a file, commit, push,
//    create_pull_request); its device registers the link of the pull request to the task.
// 2. The person creates a milestone of the organization in the web (title, goal, target, responsible: themselves): its
//    page shows it open with the reason that it has nothing to reach yet (`empty`).
// 3. The pull request is added by its address (the link row of the task), a checklist item is added and ticked: the
//    milestone is open, one pull request still open (reason `prs_open`), "1 of 1 checklist items done".
// 4. A second instruction lets the same session merge the pull request in the GitHub double (`github.merge` at the
//    pushed head); the platform learns the merge from what it keeps for the link (the device's outcome or the merge
//    watch, ADR-608), and the hub's job turns the milestone reached.
// 5. Exactly one notification "reached" reaches the responsible person, its sentence names the sealed title, and the
//    overview no longer lists the milestone among the open ones: the full list shows it among the ended ones.
// 6. Zero knowledge: the title, the goal and the checklist text never reach the hub side (plaintext scan).
// Runs on T1.
import { expect, test } from '../fixtures/test.ts';
import { expectNoPlaintext } from '../fixtures/guest.ts';
import { connectGitHub, githubRepo, hubOperations, repository, seedGitHub, worldOf } from '../fixtures/github.ts';
import { navigate } from '../fixtures/identity.ts';
import {
  expectAnswerInChat,
  home,
  onboard,
  platformDevice,
  poolReady,
  sendPrompt,
  uuid,
} from '../fixtures/platform.ts';

const LOGIN = 'kz75-octo-m4t8';
const OWNER = 'kz75-org';
const REPO = `${OWNER}/kz75-app-q2w6`;
const BRANCH = 'kz75-goal-v3n1';
const NAME = 'Ada kz75-name-x9b2';
const PROMPT = `E2E75-PR kz75-prompt-h5k7: open a pull request in ${REPO}`;
const MERGE = `E2E75-MERGE kz75-merge-r8d4: merge pull request #1 of ${REPO}`;
const OPENED = 'Pull request #1 is open kz75-answer-c6j2.';
const MERGED = 'Pull request #1 is merged kz75-merged-p1z9.';
const TITLE = 'Staff login kz75-title-w7e3';
const GOAL = 'Only hardware keys sign in kz75-goal-u2y5';
const ITEM = 'Rotate the old keys kz75-item-g4s8';
const CANARIES = [
  LOGIN,
  REPO,
  'kz75-app-q2w6',
  BRANCH,
  'kz75-name-x9b2',
  'kz75-prompt-h5k7',
  'kz75-merge-r8d4',
  'kz75-answer-c6j2',
  'kz75-merged-p1z9',
  'kz75-title-w7e3',
  'kz75-goal-u2y5',
  'kz75-item-g4s8',
  'kz75-notes-a1f6',
  'kz75-pr-title-l5o3',
];

const operation = (type: string, params: Record<string, unknown>) => ({
  type: 'tool_use',
  name: 'mcp__platform__request_operation',
  input: { type, params },
});

/** The model double's script: turn 1 opens pull request #1, turn 2 merges it at the pushed head. */
const scenario = {
  name: 'e2e-75-milestones',
  description:
    'E2E-75 (ADR-1049): turn 1 checks the repository out, branches, writes NOTES.md, commits, pushes and opens pull ' +
    'request #1; turn 2 merges it with github.merge at the pushed head. Canary texts for the plaintext scan.',
  steps: [
    {
      id: 'checkout',
      expect: { user_text_contains: 'E2E75-PR', has_tools: true, has_tool_result: false },
      reply: { content: [operation('github.checkout', { repo: REPO })] },
    },
    {
      id: 'branch',
      expect: { tool_result_contains: `"dir":"repos/${REPO}"` },
      reply: { content: [operation('github.create_branch', { repo: REPO, branch: BRANCH, from: 'main' })] },
    },
    {
      id: 'write',
      expect: { tool_result_contains: `"branch":"${BRANCH}"` },
      reply: {
        content: [
          {
            type: 'tool_use',
            name: 'Write',
            input: { file_path: `\${cwd}/repos/${REPO}/NOTES.md`, content: '# Notes\nkz75-notes-a1f6\n' },
          },
        ],
      },
    },
    {
      id: 'commit',
      expect: { tool_result_is_error: false },
      reply: { content: [operation('github.commit', { repo: REPO, branch: BRANCH, message: 'Add the notes.' })] },
    },
    {
      id: 'push',
      expect: { tool_result_contains: '"files_changed":1' },
      capture: { commit: { regex: '"commit_sha":"([0-9a-f]{40})","files_changed"', source: 'messages' } },
      reply: { content: [operation('github.push', { repo: REPO, branch: BRANCH, commit_sha: '${commit}' })] },
    },
    {
      id: 'pull-request',
      expect: { tool_result_contains: `"url":"https://github.example/${REPO}/tree/${BRANCH}"` },
      reply: {
        content: [
          operation('github.create_pull_request', {
            repo: REPO,
            head: BRANCH,
            base: 'main',
            title: 'Add the notes kz75-pr-title-l5o3',
            body: 'Written by the session.',
            draft: false,
          }),
        ],
      },
    },
    {
      id: 'opened',
      expect: { tool_result_contains: `"url":"https://github.example/${REPO}/pull/1"` },
      reply: { content: [{ type: 'text', text: OPENED }] },
    },
    {
      id: 'merge',
      expect: { user_text_contains: 'E2E75-MERGE', has_tool_result: false },
      reply: { content: [operation('github.merge', { repo: REPO, number: 1, head_sha: '${commit}' })] },
    },
    {
      id: 'merged',
      expect: { tool_result_contains: '"status":"succeeded"' },
      reply: { content: [{ type: 'text', text: MERGED }] },
    },
  ],
  side: [{ id: 'title', expect: { has_tools: false }, reply: { content: [{ type: 'text', text: 'Notes' }] } }],
};

test.describe.configure({ mode: 'serial' });

test('@E2E-75 @needs-vm a milestone is reached when its pull request is merged and its checklist is done, and its responsible person is told once', async ({
  page,
  orchestrator,
  authenticator,
}) => {
  test.setTimeout(1_500_000);
  await orchestrator.loadScenario('model', scenario);
  await seedGitHub(orchestrator, worldOf(LOGIN, OWNER, [repository(REPO)]));
  await platformDevice(orchestrator);
  await poolReady(orchestrator);
  await authenticator('platform');
  const onboarded = await onboard(page, orchestrator, NAME);
  await connectGitHub(page, orchestrator, LOGIN);
  const org = onboarded.org;

  // 1. The task opens pull request #1; the device registers its link to the task.
  await home(page);
  const task = await sendPrompt(page, PROMPT);
  await expectAnswerInChat(page, OPENED);
  await expect
    .poll(
      async () =>
        (
          await orchestrator.hubQuery<{ n: number }>(
            `SELECT count(*)::int AS n FROM hub.pr_link WHERE task_id = '${uuid(task)}' AND session_id IS NOT NULL`,
          )
        )[0]!.n,
      { timeout: 120_000, intervals: [1000] },
    )
    .toBe(1);

  // 2. A milestone of the organization, created in the web: open (reason empty) while it has nothing to reach.
  await navigate(page, `/o/${org}/milestones/new`);
  const form = page.getByTestId('milestone.new.form');
  await expect(form).toBeVisible({ timeout: 30_000 });
  await form.getByTestId('milestone.new.form.title').fill(TITLE);
  await form.getByTestId('milestone.new.form.goal').fill(GOAL);
  await form.getByTestId('milestone.new.form.day').fill('2999-12-31');
  await form.getByTestId('milestone.new.form.zone').selectOption('UTC');
  await form.getByTestId('milestone.new.form.submit').click();
  const screen = page.getByTestId('milestone.screen');
  await expect(screen).toHaveAttribute('data-milestone', /^[0-9a-f-]{36}$/, { timeout: 30_000 });
  const milestone = (await screen.getAttribute('data-milestone'))!;
  await expect(page.getByTestId('milestone.title')).toContainText(TITLE);
  await expect(page.getByTestId('milestone.goal')).toHaveText(GOAL);
  await expect(screen).toHaveAttribute('data-state', 'open');
  await expect(page.getByTestId('milestone.reasons')).toHaveText('No pull request and no checklist item yet');
  // the target day through Intl in its zone (06-web.md section 12.3c), not the stored ISO text
  await expect(page.getByTestId('milestone.target.text')).toHaveText('End of 12/31/2999 (UTC)');

  // 3. The pull request by its address, a checklist item, ticked: open, one pull request still open.
  await page.getByTestId('milestone.prs.section.toggle').click();
  await page.getByTestId('milestone.link-pr.input').fill(`${REPO}#1`);
  await page.getByTestId('milestone.link-pr.submit').click();
  const pr = page.getByTestId('milestone.pr');
  await expect(pr).toHaveCount(1, { timeout: 30_000 });
  await expect(pr).toHaveAttribute('data-pull', `${REPO}#1`);
  await expect(pr).toHaveAttribute('data-state', 'open');
  await page.getByTestId('milestone.items.section.toggle').click();
  await page.getByTestId('milestone.add-item.input').fill(ITEM);
  await page.getByTestId('milestone.add-item.submit').click();
  const item = page.getByTestId('milestone.checklist-item');
  await expect(item).toHaveCount(1, { timeout: 30_000 });
  await expect(item.getByTestId('milestone.item.text')).toHaveText(ITEM);
  await item.getByTestId('milestone.item.done').check();
  await expect(item).toHaveAttribute('data-done', 'true', { timeout: 30_000 });
  await expect(screen).toHaveAttribute('data-state', 'open');
  await expect(page.getByTestId('milestone.progress.items')).toHaveText('1 of 1 checklist items done');
  await expect(page.getByTestId('milestone.progress.prs')).toHaveText('0 of 1 pull requests merged');
  const rows = await orchestrator.hubQuery<{ state: string; reasons: string[] }>(
    `SELECT state, reasons FROM hub.milestone_transition WHERE milestone_id = '${uuid(milestone)}' ORDER BY seq`,
  );
  // open from the start (an empty milestone is open, reason `empty`): one transition, no notification
  expect(rows.map((row) => row.state)).toEqual(['open']);

  // 4. The same session merges the pull request; the hub learns it and the milestone is reached.
  await navigate(page, `/o/${org}/t/${task}`);
  await page.getByTestId('task.tabs.chat').click();
  await page.getByTestId('chat.composer.prompt').fill(MERGE);
  await page.getByTestId('chat.composer.send').click();
  await expectAnswerInChat(page, MERGED);
  expect((await githubRepo(orchestrator, REPO)).pulls.map((pull) => [pull.number, pull.state])).toEqual([
    [1, 'closed'],
  ]);
  expect((await hubOperations(orchestrator, task)).map((op) => [op.type, op.state]).at(-1)).toEqual([
    'github.merge',
    'succeeded',
  ]);
  await expect
    .poll(
      async () =>
        (
          await orchestrator.hubQuery<{ reached: boolean }>(
            `SELECT reached_at IS NOT NULL AS reached FROM hub.milestone WHERE id = '${uuid(milestone)}'`,
          )
        )[0]!.reached,
      { timeout: 300_000, intervals: [2000] },
    )
    .toBe(true);
  await navigate(page, `/o/${org}/milestones/${milestone}`);
  await expect(page.getByTestId('milestone.screen')).toHaveAttribute('data-state', 'reached', { timeout: 30_000 });
  await expect(page.getByTestId('milestone.progress.prs')).toHaveText('1 of 1 pull requests merged');

  // 5. One notification "reached" with the sealed title; the milestone left the open overview.
  const notices = await orchestrator.hubQuery<{ kind: string; ref: string }>(
    `SELECT kind, ref FROM hub.notification WHERE kind LIKE 'milestone.%' ORDER BY created_at`,
  );
  expect(notices.map((row) => row.kind)).toEqual(['milestone.reached']);
  expect(notices.every((row) => row.ref.startsWith(`${milestone}:`))).toBe(true);
  await navigate(page, '/notifications');
  await expect(page.getByTestId('notifications.text').filter({ hasText: `Milestone ${TITLE} is reached` })).toHaveCount(
    1,
    { timeout: 30_000 },
  );
  await navigate(page, `/o/${org}/milestones`);
  await expect(page.getByTestId('milestones.overview')).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(`[data-testid="milestones.row"][data-milestone="${milestone}"]`)).toHaveCount(0);
  await navigate(page, `/o/${org}/milestones/all?state=ended`);
  await expect(page.locator(`[data-testid="milestones.row"][data-milestone="${milestone}"]`)).toHaveAttribute(
    'data-state',
    'reached',
    { timeout: 30_000 },
  );

  // 6. Zero knowledge.
  await expectNoPlaintext(orchestrator, CANARIES);
});
