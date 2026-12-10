// E2E-53 (KONZEPT E-72, ADR-636; 05-runner.md section 12 step 3; 03-api.md sections 9, 10): a session's agent acts as
// the agent of its task, whoever instructs it. Ada owns a task and has connected her own GitHub account; Wendy (member,
// write access to the default workgroup, no GitHub) writes in Ada's task. While Ada's connection is released to no
// workgroup, Wendy's comment is refused `identity_unavailable` and the GitHub double receives no request - nobody's
// account acts. Ada releases the connection to her workgroups in the settings: Wendy's next comment runs at once with
// Ada's account, as does Ada's own later comment. Nothing waits for Wendy and no card asks her to connect GitHub; the
// `operation.result` events name the task owner's connection (`connection_of`), the person of the turn stays in the
// audit. Runs on T1.
import { readFileSync } from 'node:fs';
import { expect, test } from '../fixtures/test.ts';
import { expectNoPlaintext } from '../fixtures/guest.ts';
import {
  connectGitHubToken,
  expectGitHubOk,
  githubRepo,
  githubRoutes,
  openGitHubSettings,
  releaseGitHub,
  repository,
  seedGitHub,
} from '../fixtures/github.ts';
import {
  expectAnswerInChat,
  home,
  onboard,
  openChat,
  platformDevice,
  poolReady,
  sendPrompt,
  taskBodies,
} from '../fixtures/platform.ts';
import { inviteMember, joinAsNewUser } from '../fixtures/team.ts';
import { navigateInApp } from '../../../web/e2e/helpers/whiteboard.ts';
import { PageUser } from '../../../web/e2e/helpers/user.ts';

const scenario: unknown = JSON.parse(
  readFileSync(new URL('../scenarios/e2e-53-shared-task-github.json', import.meta.url), 'utf8'),
);
const SHARED = 'octo-org/shared';
const ADA_LOGIN = 'kz53-ada-h3v8';
/** Not GitHub-shaped on purpose: tokens of the double only. */
const ADA_TOKEN = ['kz53', 'ada', 'tok', 'm4q7z1c9'].join('-');
const WENDY_NAME = 'Wendy kz53-name-w4';
const FIRST = 'E2E53-ADA-FIRST kz53-prompt-a-g2s5: get ready for the review of the shared issue';
const WENDY_ONE = `E2E53-WENDY-ONE kz53-prompt-v-k8d1: note on issue 1 in ${SHARED} that I am looking at it`;
const WENDY_TWO = `E2E53-WENDY-TWO kz53-prompt-w-n7f3: comment on issue 1 in ${SHARED} that I reviewed it`;
const AGAIN = `E2E53-ADA-AGAIN kz53-prompt-d-y1h4: comment on issue 1 in ${SHARED} that I approve it`;
const EARLY_COMMENT = 'Early note kz53-comment-e-v3m8';
const WENDY_COMMENT = 'Reviewed by Wendy kz53-comment-w-t6r2';
const ADA_COMMENT = 'Approved by Ada kz53-comment-a-b5n7';

test.describe.configure({ mode: 'serial' });

test("@E2E-53 @needs-vm in a shared task every GitHub operation acts with the task's access, whoever asks for it", async ({
  page,
  browser,
  e2e,
  orchestrator,
  authenticator,
}) => {
  test.setTimeout(900_000);
  await orchestrator.loadScenario('model', scenario);
  await seedGitHub(orchestrator, {
    users: [
      {
        login: ADA_LOGIN,
        id: 7001,
        name: null,
        email: null,
        tokens: [{ token: ADA_TOKEN, kind: 'classic', scopes: ['repo', 'read:org'] }],
      },
    ],
    repositories: [repository(SHARED, { issues: [{ title: 'Shared issue kz53-issue-k3w9', user: ADA_LOGIN }] })],
  });
  await platformDevice(orchestrator);
  await poolReady(orchestrator);
  await authenticator('platform');
  const onboarded = await onboard(page, orchestrator, ADA_NAME);
  const org = onboarded.org;
  const ada = await PageUser.open(page, onboarded.recoveryCode);

  // Ada connects her own account and releases it to no workgroup yet; Wendy joins with write access to the default
  // workgroup and connects nothing.
  await connectGitHubToken(page, ADA_TOKEN, ADA_LOGIN);
  await releaseGitHub(page, []);
  const wendy = await joinAsNewUser(browser, e2e, org, await inviteMember(page, org, {}), WENDY_NAME);
  await expect(wendy.page.getByTestId('bell.link')).toBeVisible();
  await connectGitHubToken(wendy.page, WENDY_TOKEN, WENDY_LOGIN);

  // Ada's task, answered with text.
  await home(page);
  const task = await sendPrompt(page, FIRST);
  await expectAnswerInChat(page, 'Ready for the shared work kz53-answer-a-q4m8.');
  const beforeWendy = (await githubRoutes(orchestrator)).length;

  // Wendy asks for a comment while nothing is released: refused at once, no account acts, nothing waits for her.
  await navigateInApp(wendy.page, `/o/${org}/t/${task}`);
  await openChat(wendy.page); // the chat is the third tab (ADR-105)
  await wendy.page.getByTestId('chat.composer.prompt').fill(WENDY_ONE);
  await wendy.page.getByTestId('chat.composer.send').click();
  await expectAnswerInChat(wendy.page, 'The task may not act with that GitHub account here kz53-answer-r-p5v1.');
  await expect(wendy.page.getByTestId('waiting.card')).toHaveCount(0);
  expect(await githubRoutes(orchestrator, beforeWendy)).toEqual([]);

  // Ada releases her connection to her workgroups in the settings.
  await openGitHubSettings(page);
  await releaseGitHub(page);
  await navigateInApp(page, `/o/${org}/t/${task}`);
  await openChat(page);

  // Wendy asks again: the comment runs at once with Ada's account, the task's access.
  await wendy.page.getByTestId('chat.composer.prompt').fill(WENDY_TWO);
  await wendy.page.getByTestId('chat.composer.send').click();
  await expectAnswerInChat(wendy.page, "Wendy's comment is posted kz53-answer-w-c9j3.");
  const commentsBy = async (body: string) =>
    (await githubRepo(orchestrator, SHARED)).comments.filter((comment) => comment.body === body).map((c) => c.user);
  expect(await commentsBy(WENDY_COMMENT)).toEqual([ADA_LOGIN]);
  expect(await commentsBy(EARLY_COMMENT)).toEqual([]);

  // Ada asks for a comment: the same account.
  await page.getByTestId('chat.composer.prompt').fill(AGAIN);
  await page.getByTestId('chat.composer.send').click();
  await expectAnswerInChat(page, "Ada's comment is posted kz53-answer-d-x2k6.");
  await expect.poll(async () => (await orchestrator.doubleState('model')).ok, { timeout: 60_000 }).toBe(true);
  expect(await commentsBy(ADA_COMMENT)).toEqual([ADA_LOGIN]);

  // The task's record: nothing ever waited; the results name the task owner's connection.
  const waiting = (await taskBodies(page, orchestrator, onboarded, task, 'session.status')).filter(
    (body) => body.state === 'waiting',
  );
  expect(waiting).toEqual([]);
  const results = await taskBodies(page, orchestrator, onboarded, task, 'operation.result');
  expect(results.filter((body) => body.status === 'succeeded').map((body) => body.connection_of)).toEqual([
    ada.userId,
    ada.userId,
  ]);

  await expectGitHubOk(orchestrator);
  await expectNoPlaintext(orchestrator, [ADA_TOKEN, WENDY_COMMENT, ADA_COMMENT, 'kz53-prompt-w-n7f3']);
  await wendy.page.context().close();
});
