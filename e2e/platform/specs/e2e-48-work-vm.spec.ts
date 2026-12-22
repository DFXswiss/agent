// E2E-48 (KOR-29; docs/platform/spec/13-work-vm.md, ADR-059): the work VM on request. The runner offers work
// VMs in self mode (TEST_MODE, no fixed number of VMs, a warm pool of one) from the run's work image cache. The
// session checks out a repository through the platform, requests a work VM of 1 core (no size), runs the
// failing tests as root, fixes the code in its workspace, runs them green and opens a draft pull request through
// the GitHub operations. A follow-up prompt of the same task uses the same VM: it starts a program as a service,
// reads its page with the browser of the VM and shows the VM's status; a work VM of 4 cores is offered nowhere (owner
// decision of 2026-12-22, KONZEPT E-97, ADR-2054: a work VM has exactly 1 core), so the guest rejects it with
// `vm_size_invalid` and the rule's sentence. The warm pool holds 4-core entries only, which no work VM request takes
// any more: the VM is cloned on demand. The chat shows every run; closing the task tears the VM down at once (`task_closed`, or `session_ended` when the stop of
// the session came first; KOR-43). The measured
// times (assignment, cold start of a pool entry) go to the iteration's artefacts (`e2e-48/work-vm.json`). T1 only.
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test } from '../fixtures/test.ts';
import { expectNoPlaintext, runnerStore } from '../fixtures/guest.ts';
import { allowRepositories, connectGitHub, githubRepo, repository, seedGitHub, worldOf } from '../fixtures/github.ts';
import {
  expectAnswerInChat,
  home,
  mainSessions,
  onboard,
  platformDevice,
  poolReady,
  sendPrompt,
  taskBodies,
  uuid,
} from '../fixtures/platform.ts';

const scenario: unknown = JSON.parse(
  readFileSync(new URL('../scenarios/e2e-48-work-vm.json', import.meta.url), 'utf8'),
);
const LOGIN = 'kz48-octo-a6s2d9';
const REPO = 'octo-org/calc';
const PROMPT = 'E2E48-FIX kz48-prompt-w7e3r5t1: run the tests of octo-org/calc, fix the failure and open a draft PR';
const FOLLOW_UP = 'E2E48-SERVICE kz48-follow-y4u8i2o6: start a small web service and tell me what its page says';
const CANARIES = [
  LOGIN,
  'kz48-prompt-w7e3r5t1',
  'kz48-follow-y4u8i2o6',
  'kz48-file-m2n6b8v4',
  'kz48-page-r5t8y2u4',
  'kz48-answer-h3j7k1l5',
  'kz48-answer-p8o2i6u3',
  'kz48-name-q1w5e9r3',
];
const FILES = {
  'calc.py': 'def add(a, b):\n    return a - b\n',
  'test_calc.py':
    'import unittest\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n' +
    '        self.assertEqual(add(2, 3), 5)\n\n\nunittest.main()\n',
};

// Closing the task deletes the VM at once: by the closed task, or by the end of its session when that came first.
const CLOSED = new Set(['task_closed', 'session_ended']);

interface WorkvmRow {
  readonly state: string;
  readonly delete_reason: string | null;
  readonly cpus: number;
}

test.describe.configure({ mode: 'serial' });

test('@E2E-48 @needs-vm @needs-workvm the session gets a work VM, runs and fixes the tests, serves and browses a page, and the VM goes with the task', async ({
  page,
  orchestrator,
  authenticator,
  e2e,
}) => {
  test.skip(e2e.topology !== 't1', 'E2E-48 is a T1 test (work VMs in self mode on the runner device)');
  test.setTimeout(1_200_000);
  await orchestrator.loadScenario('model', scenario);
  await seedGitHub(
    orchestrator,
    worldOf(LOGIN, 'octo-org', [
      repository(REPO, { branches: [{ name: 'main', commits: [{ message: 'Add calc.', files: FILES }] }] }),
    ]),
  );
  await platformDevice(orchestrator);
  await orchestrator.call('POST', '/runners/workvm', { enable: true, pool_size: 1 });
  await poolReady(orchestrator);
  // the warm pool: one entry is started only to measure its cold start (below); no work VM request takes it, since
  // its entries have 4 cores and a work VM has exactly 1 (ADR-2054)
  await expect
    .poll(
      async () =>
        (
          await runnerStore<{ n: number }>(
            orchestrator,
            "SELECT count(*)::int AS n FROM runner.workvm_pool WHERE state = 'ready'",
          )
        )[0]!.n,
      { timeout: 600_000, intervals: [5_000] },
    )
    .toBe(1);
  const [cold] = await runnerStore<{ s: number }>(
    orchestrator,
    "SELECT extract(epoch FROM ready_at - created_at)::float AS s FROM runner.workvm_pool WHERE state = 'ready'" +
      ' ORDER BY created_at LIMIT 1',
  );

  await authenticator('platform');
  const onboarded = await onboard(page, orchestrator, 'Ada kz48-name-q1w5e9r3');
  await connectGitHub(page, orchestrator, LOGIN);
  const [org] = await orchestrator.hubQuery<{ default_wg: string }>(
    `SELECT default_wg FROM hub.org WHERE id = '${uuid(onboarded.org)}'`,
  );
  await allowRepositories(page, onboarded.org, org!.default_wg, [REPO]);

  // 1. Tests red → fix → green → draft pull request, all through the platform.
  await home(page);
  const task = await sendPrompt(page, PROMPT);
  await expectAnswerInChat(page, 'draft pull request #1 is open kz48-answer-h3j7k1l5.');
  const repo = await githubRepo(orchestrator, REPO);
  expect(repo.pulls.map((pull) => [pull.number, pull.draft, pull.head])).toEqual([[1, true, 'e2e48/fix']]);

  // 2. The follow-up uses the same VM: a service, the browser, the status, and a work VM of 4 cores, offered nowhere.
  await page.getByTestId('chat.composer.prompt').fill(FOLLOW_UP);
  await page.getByTestId('chat.composer.send').click();
  await expectAnswerInChat(
    page,
    'A work VM of 4 cores is not offered, a work VM has exactly 1 core kz48-answer-p8o2i6u3.',
  );
  await expect.poll(async () => (await orchestrator.doubleState('model')).ok, { timeout: 60_000 }).toBe(true);
  const [session] = await mainSessions(orchestrator, task);

  // The request was answered with a VM cloned on demand; the operations as the user decrypts them.
  const results = await taskBodies(page, orchestrator, onboarded, task, 'operation.result');
  const requested = results.filter(
    (body) => (body.result as { workvm_id?: string } | null)?.workvm_id !== undefined,
  ) as { result: { created: boolean; ready_ms: number; cpus: number; memory_mib: number; size?: string } }[];
  // ADR-2054: the request named no size, the work VM has exactly 1 core and 2 GiB and no size name; the 4-core pool
  // entry serves no work VM, so the VM was cloned on demand and its time is recorded, not bounded
  expect(
    requested.map((body) => [body.result.created, body.result.cpus, body.result.memory_mib, body.result.size]),
  ).toEqual([[true, 1, 2048, undefined]]);
  const readyMs = requested[0]!.result.ready_ms;
  // the request of 4 cores was rejected by the guest with the rule's sentence, never executed
  const refused = results.filter((body) => body.status === 'failed' || body.status === 'rejected') as {
    error: { code: string; message: string };
  }[];
  expect(refused.map((body) => body.error.code)).toEqual(['vm_size_invalid']);
  expect(refused[0]!.error.message).toContain('A work VM has exactly 1 CPU core, 2 GiB RAM and 15 GiB disk');

  // Every run is recorded (command, final state, exit code) and shown in the chat; one VM was created.
  const runs = (await taskBodies(page, orchestrator, onboarded, task, 'workvm.run')).filter(
    (body) => body.state !== 'running',
  );
  expect(runs.map((body) => [body.kind, body.state, body.exit_code])).toEqual([
    ['exec', 'exited', 1],
    ['exec', 'exited', 0],
    ['exec', 'exited', 0],
    ['browse', 'exited', 0],
  ]);
  // the hub stores no output (owner decision of 2026-12-12): only its size; the session read it from the VM
  expect(runs.map((body) => body.output)).toEqual([undefined, undefined, undefined, undefined]);
  expect(Number(runs[2]!.output_bytes)).toBeGreaterThan(0);
  await expect(page.getByTestId('chat.workvm.run')).toHaveCount(4, { timeout: 30_000 });
  const created = (await taskBodies(page, orchestrator, onboarded, task, 'workvm.state')).filter(
    (body) => body.state === 'created',
  );
  expect(created.length).toBe(1);
  expect(created[0]!.workvm_id).toBe(runs[0]!.workvm_id);
  expect(new Set(runs.map((body) => body.workvm_id)).size).toBe(1);

  // 3. Closing the task ends the session; the VM goes with it.
  await page.getByTestId('task.close').click();
  await page.getByTestId('task.close.confirm').click();
  await expect
    .poll(
      async () =>
        (
          await runnerStore<WorkvmRow>(
            orchestrator,
            `SELECT state, delete_reason, cpus FROM runner.workvm WHERE task_id = '${uuid(task)}'`,
          )
        ).map((row) => ({ ...row, delete_reason: CLOSED.has(row.delete_reason ?? '') ? 'closed' : row.delete_reason })),
      { timeout: 180_000, intervals: [2_000] },
    )
    .toEqual([{ state: 'deleted', delete_reason: 'closed', cpus: 1 }]);
  await expect
    .poll(
      async () =>
        (await taskBodies(page, orchestrator, onboarded, task, 'workvm.state')).map((body) => [
          body.state,
          CLOSED.has(String(body.reason)) ? 'closed' : body.reason,
        ]),
      { timeout: 60_000 },
    )
    .toEqual([
      ['created', null],
      ['deleted', 'closed'],
    ]);

  const dir = join(e2e.iterationDir, 'e2e-48');
  mkdirSync(dir, { recursive: true });
  const measured = { session: session!.id, assignment_ready_ms: readyMs, pool_cold_start_s: cold!.s };
  writeFileSync(join(dir, 'work-vm.json'), JSON.stringify(measured, null, 1));
  await expectNoPlaintext(orchestrator, CANARIES);
});
