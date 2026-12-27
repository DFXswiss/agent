// E2E-38 (07-testing.md section 2.1; 03-api.md section 4.6.2; ADR-013, ADR-819, ADR-1452): device assignment and
// scheduling. Two devices – the run's platform device and a second runner instance with its own home on the runner
// device, a further certified platform device with the larger device ID – are assigned to the default workgroup by the
// admin in the device screen's assignment dialog. The deterministic scheduler (ADR-1452 amending ADR-819): the
// eligible device with the fewest work units at the placement - its sessions in a state that takes a place, of every
// organization -, among equal ones the lowest stored load score (`hub.device.load_score`, the copy of the newest row of
// the history `hub.device_load`), and among equal scores the devices in turn (the sequence `hub.placement_turn`).
// `allowed` predicts that order from the database as it stood at the placement (the newest transition of every
// session before it, the newest measurement before it); on a full tie both devices are allowed, since the turn is the
// hub's own counter. Both runners measure the same host, so no step can give a device a score: a step reads the stored
// scores while no measurement is due. The first task of the workgroup goes to an allowed device, estimate 3000 ms with a
// ready pool VM. Only devices assigned to a workgroup are candidates – a workgroup with only the second device runs
// there (3000 ms, pool VM). The estimate follows the workgroup's VM on the chosen device and nothing else: the next task
// of that workgroup runs in its running VM (2500 ms) and, once that VM has stopped (idle intervals of 60 s on that
// device), in the restarted VM (6500 ms). A running VM attracts nothing: once the run's platform device is assigned to
// that workgroup too, the next task goes to an allowed device by occupancy and score alone - on the platform device into
// a new VM (3000 ms), although the workgroup's VM runs on the other device. Runs on T1.
import { readFileSync } from 'node:fs';
import { expect, test } from '../fixtures/test.ts';
import {
  anonymousBudget,
  closingChecks,
  COST,
  deviceItem,
  enrollRunner,
  expectDevice,
  navigate,
  removeRunner,
  spawnRunner,
} from '../fixtures/identity.ts';
import { expectNoPlaintext, runnerStore } from '../fixtures/guest.ts';
import {
  expectAnswerInChat,
  home,
  invite,
  onboard,
  operator,
  platformDevice,
  poolReady,
  sendPrompt,
  uuid,
} from '../fixtures/platform.ts';
import { PageUser } from '../../../web/e2e/helpers/user.ts';

const scenario: unknown = JSON.parse(
  readFileSync(new URL('../scenarios/e2e-38-device-scheduling.json', import.meta.url), 'utf8'),
);
const WG_NAME = 'Second device only kz38-wg-w5e7r9';
// A stored score is read for a placement only while it is at most this old: the device measures with its regular
// heartbeat every 15 s (ADR-819 section 2), so the next measurement is at least 6 s away and the placement of the
// prompt sent right after the read uses the scores the step read. Two devices always have such a moment: right after
// the later of their two heartbeats the older measurement is at most half an interval old.
const QUIET_AGE_S = 9;

interface Placed {
  readonly device_id: string;
  readonly estimate_ms: number;
  readonly vm_id: string | null;
}

interface Score {
  readonly id: string;
  readonly score: number;
}

interface Stored {
  readonly id: string;
  readonly score: number | null;
  readonly newest: number | null;
  readonly age: number | null;
}

interface Unit {
  readonly id: string;
  readonly units: number;
  readonly score: number;
}

/** The order of ADR-1452 amending ADR-819 section 4: the fewest work units first, then the lowest stored score; the
 * devices left equal take turns by the hub's own counter, so every one of them is allowed. Both runners report the
 * same cores, so every device weighs the same. */
const allowedBy = (rows: readonly Unit[]): string[] => {
  const fewest = Math.min(...rows.map((row) => row.units));
  const least = rows.filter((row) => row.units === fewest);
  const lowest = Math.min(...least.map((row) => row.score));
  return least.filter((row) => row.score === lowest).map((row) => row.id);
};

/** The session states that take a place on a device (`agent_hub.scheduler.occupancy.OCCUPYING`). */
const OCCUPYING = `('requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting', 'prompt_delivering',
  'working', 'idle', 'resuming', 'stopping')`;

test('@E2E-38 @R-0.3 @R-0.4 @R-3.3 @R-7.8 @R-14.6 @R-P.5 @needs-vm the scheduler places by the fewest work units, then the lowest stored load score, a running VM attracts nothing and only assigned devices are candidates', async ({
  page,
  e2e,
  orchestrator,
  authenticator,
}) => {
  test.skip(e2e.topology !== 't1', 'E2E-38 runs on T1 (07-testing.md section 2.1)');
  test.setTimeout(1_200_000);
  await orchestrator.loadScenario('model', scenario);
  const shared = await platformDevice(orchestrator);
  await authenticator('platform');
  await anonymousBudget(COST.register);
  const onboarded = await onboard(page, orchestrator, 'Ada Scheduling');
  const org = onboarded.org;
  const user = await PageUser.open(page, onboarded.recoveryCode);
  const wg = (await user.log(org)).state.defaultWg;
  const sessionOf = async (task: string) =>
    (
      await orchestrator.hubQuery<Placed>(
        `SELECT device_id::text, estimate_ms, vm_id::text FROM hub.session WHERE task_id = '${uuid(task)}' AND depth = 0`,
      )
    )[0]!;
  const RUNNER = (
    await spawnRunner(orchestrator, {
      pool_size: 1,
      memory_reserve_mib: 0,
      session_idle_seconds: 60,
      vm_idle_seconds: 60,
    })
  ).name;
  try {
    // The second device: a further platform device (operator invitation, enrollment, certification).
    const own = await enrollRunner(orchestrator, RUNNER, (await invite(orchestrator, 'device')).code, true);
    expect(await operator(orchestrator, ['certify-pending', '--device', own])).toContain(`certified ${own}`);
    await expectDevice(orchestrator, own, { state: 'active', online: true });
    // Both join the default workgroup through the assignment dialog (candidates verified in the browser).
    await navigate(page, `/o/${org}/devices`);
    for (const device of [own, shared]) {
      await page.getByTestId('devices.assign.open').click();
      await page.getByTestId('devices.assign.wg').selectOption(wg);
      const candidate = page.locator(`[data-testid="devices.assign.candidate"][data-device="${device}"]`);
      await expect(candidate).toHaveAttribute('data-verified', 'true');
      await candidate.getByRole('radio').check();
      await page.getByTestId('devices.assign.confirm').click();
      await expect(page.getByTestId('devices.assign')).toHaveCount(0);
      await expect(deviceItem(page, device)).toBeVisible();
    }
    const log = await user.log(org);
    expect(log.state.assigned(own, wg) && log.state.assigned(shared, wg)).toBe(true);

    // The second device has the larger ID (enrolled later).
    expect(own > shared).toBe(true);
    const both = `('${uuid(own)}', '${uuid(shared)}')`;
    // The stored scores of both devices, read while no measurement is due (QUIET_AGE_S). The score on a device is the
    // copy of the newest row of its history (ADR-819 section 3).
    const settled = async (): Promise<Score[]> => {
      let rows: Stored[] = [];
      await expect
        .poll(
          async () => {
            rows = await orchestrator.hubQuery<Stored>(
              `SELECT d.id::text, d.load_score AS score,
                      (SELECT l.score FROM hub.device_load l WHERE l.device_id = d.id
                        ORDER BY l.measured_at DESC LIMIT 1) AS newest,
                      extract(epoch FROM now() - d.load_measured_at)::float8 AS age
                 FROM hub.device d WHERE d.id IN ${both}`,
            );
            return rows.length === 2 && rows.every((row) => row.score !== null && (row.age ?? Infinity) <= QUIET_AGE_S);
          },
          { timeout: 240_000, intervals: [250] },
        )
        .toBe(true);
      expect(rows.map((row) => row.newest)).toEqual(rows.map((row) => row.score));
      return rows.map((row) => ({ id: row.id, score: row.score! }));
    };
    // What the placement of the task's main session saw, at the hub's time of that placement (the hub stamps every
    // time with its own clock): each device's work units - the other sessions on it whose newest transition before
    // the placement (none: `requested`) takes a place - and its newest measurement before it; the devices it allowed.
    const allowed = async (task: string): Promise<string[]> =>
      allowedBy(
        await orchestrator.hubQuery<Unit>(
          `SELECT d.id::text,
                  (SELECT count(*) FROM hub.session o WHERE o.device_id = d.id AND o.id <> s.id
                    AND o.created_at < s.created_at
                    AND COALESCE((SELECT t.state FROM hub.session_transition t WHERE t.session_id = o.id
                                   AND t.received_at <= s.created_at ORDER BY t.seq DESC LIMIT 1), 'requested')
                        IN ${OCCUPYING})::int AS units,
                  (SELECT l.score FROM hub.device_load l WHERE l.device_id = d.id
                    AND l.measured_at <= s.created_at ORDER BY l.measured_at DESC LIMIT 1) AS score
             FROM hub.device d JOIN hub.session s ON s.task_id = '${uuid(task)}' AND s.depth = 0
            WHERE d.id IN ${both}`,
        ),
      );
    const vmState = async (vm: string | null) =>
      (await orchestrator.hubQuery<{ state: string }>(`SELECT state FROM hub.vm WHERE id = '${vm}'`))[0]?.state;
    const assign = async (device: string, to: string) => {
      await navigate(page, `/o/${org}/devices`);
      await page.getByTestId('devices.assign.open').click();
      await page.getByTestId('devices.assign.wg').selectOption(to);
      const candidate = page.locator(`[data-testid="devices.assign.candidate"][data-device="${device}"]`);
      await expect(candidate).toHaveAttribute('data-verified', 'true');
      await candidate.getByRole('radio').check();
      await page.getByTestId('devices.assign.confirm').click();
      await expect(page.getByTestId('devices.assign')).toHaveCount(0);
    };

    // The fewest work units decide, then the lowest stored score, then the turn; estimate with a ready pool VM (the
    // workgroup has no VM yet).
    await poolReady(orchestrator, 1);
    await home(page);
    await settled();
    const first = await sendPrompt(page, 'E2E38-FIRST kz38-prompt-a2s4d6: hello');
    await expectAnswerInChat(page, 'Lowest score kz38-answer-f1g3h5.');
    expect(await sessionOf(first)).toMatchObject({ estimate_ms: 3000 });
    expect(await allowed(first)).toContain((await sessionOf(first)).device_id);

    // Only assigned devices are candidates: a workgroup with only the second device assigned at its creation runs
    // there, whatever the order of both devices.
    await navigate(page, `/o/${org}/workgroups`);
    await page.getByTestId('workgroups.create.open').click();
    await page.getByTestId('workgroups.create.name').fill(WG_NAME);
    await page.getByTestId(`workgroups.create.device.${own}`).check();
    await page.getByTestId('workgroups.create.confirm').click();
    const created = (await page.getByTestId('workgroups.item').filter({ hasText: WG_NAME }).getAttribute('data-wg'))!;
    const after = await user.log(org);
    expect([after.state.assigned(own, created), after.state.assigned(shared, created)]).toEqual([true, false]);
    await poolReady(orchestrator, 1);
    await home(page);
    await page.getByTestId('home.wg').selectOption({ label: WG_NAME });
    await settled();
    const assigned = await sendPrompt(page, 'E2E38-ASSIGNED kz38-prompt-v5b7n9: hello');
    await expectAnswerInChat(page, 'Assigned device kz38-answer-p4q6r8.');
    // on the only candidate: no VM of the new workgroup yet, a ready pool VM
    expect(await sessionOf(assigned)).toMatchObject({ device_id: own, estimate_ms: 3000 });
    await expect.poll(async () => (await sessionOf(assigned)).vm_id, { timeout: 60_000 }).not.toBeNull();
    const vm = (await sessionOf(assigned)).vm_id;

    // The chosen device holds the workgroup's running VM: the next task runs in that VM, estimate 2500 ms.
    await home(page);
    await page.getByTestId('home.wg').selectOption({ label: WG_NAME });
    const second = await sendPrompt(page, 'E2E38-SAME-VM kz38-prompt-z8x1c3: hello');
    await expectAnswerInChat(page, 'Same VM kz38-answer-j7k9l2.');
    await expect.poll(async () => (await sessionOf(second)).vm_id, { timeout: 60_000 }).toBe(vm);
    expect(await sessionOf(second)).toMatchObject({ device_id: own, estimate_ms: 2500 });
    const local = await runnerStore<{ n: number }>(
      orchestrator,
      `SELECT count(*)::int AS n FROM runner.vm WHERE state <> 'deleted' AND wg_id = '${uuid(created)}'`,
      RUNNER,
    );
    expect(local).toEqual([{ n: 1 }]);

    // The workgroup's VM stops (both sessions suspended after 60 s idle, the VM 60 s later): the chosen device holds
    // the workgroup's stopped VM, which restarts, estimate 6500 ms.
    await expect.poll(() => vmState(vm), { timeout: 480_000, intervals: [5_000] }).toBe('stopped');
    await poolReady(orchestrator, 1);
    await home(page);
    await page.getByTestId('home.wg').selectOption({ label: WG_NAME });
    const restarted = await sendPrompt(page, 'E2E38-STOPPED kz38-prompt-k2l4m6: hello');
    await expectAnswerInChat(page, 'Restarted VM kz38-answer-m3n5b7.');
    await expect.poll(async () => (await sessionOf(restarted)).vm_id, { timeout: 60_000 }).toBe(vm);
    expect(await sessionOf(restarted)).toMatchObject({ device_id: own, estimate_ms: 6500 });

    // A running VM attracts nothing: the run's platform device joins the workgroup, and the next task goes to a
    // device the order allows by occupancy and score alone; on the platform device into a new VM (a ready pool VM),
    // although the workgroup's VM runs on the second device, on the second device into that running VM.
    await assign(shared, created);
    expect((await user.log(org)).state.assigned(shared, created)).toBe(true);
    await home(page);
    await page.getByTestId('home.wg').selectOption({ label: WG_NAME });
    await settled();
    expect(await vmState(vm)).toBe('running');
    const moved = await sendPrompt(page, 'E2E38-LOWER-SCORE kz38-prompt-o4p6q8: hello');
    await expectAnswerInChat(page, 'Lower score wins kz38-answer-t8y1u3.');
    const placed = await sessionOf(moved);
    expect(await allowed(moved)).toContain(placed.device_id);
    await expect.poll(async () => (await sessionOf(moved)).vm_id, { timeout: 60_000 }).not.toBeNull();
    if (placed.device_id === shared) {
      expect(placed.estimate_ms).toBe(3000);
      expect((await sessionOf(moved)).vm_id).not.toBe(vm);
    } else {
      expect(placed).toMatchObject({ device_id: own, estimate_ms: 2500 });
      expect((await sessionOf(moved)).vm_id).toBe(vm);
    }
    await expectNoPlaintext(orchestrator, [
      'kz38-prompt-a2s4d6',
      'kz38-prompt-z8x1c3',
      'kz38-prompt-k2l4m6',
      'kz38-prompt-v5b7n9',
      'kz38-prompt-o4p6q8',
      'kz38-answer-f1g3h5',
      'kz38-answer-j7k9l2',
      'kz38-answer-m3n5b7',
      'kz38-answer-p4q6r8',
      'kz38-answer-t8y1u3',
      'kz38-wg-w5e7r9',
    ]);
  } finally {
    await removeRunner(orchestrator, RUNNER).catch(() => undefined);
  }
  await closingChecks(orchestrator, true);
});

// KOR-14 (05-runner.md section 3.4, 03-api.md section 4.6.2, ADR-049): a device without RAM for a VM refuses a
// session with `capacity_exhausted` and the hub re-schedules. A further runner with RAM for one VM is the only
// device of two workgroups: workgroup A's VM has stopped (idle), workgroup B's VM runs and holds the RAM. A task of A
// goes to the device (a stopped VM of the workgroup is room for the session although no RAM is free, 03 section
// 4.6.2); restarting the VM needs RAM, B's session is not idle long enough to stop its VM, so the runner fails
// the session with `capacity_exhausted` - a real refusal, no database change. The hub starts the next attempt at once;
// the refusing device is left out for workgroup A until its next heartbeat (ADR-819 section 5, point 7), so the
// attempt waits and the browser shows the real reason. With that heartbeat the device is judged from its report
// again - still without room for a VM, still with A's stopped VM - so the attempt is placed there and refused again
// (from `AGENT_HUB_CAPACITY_REFUSALS` refusals in a row on the hub holds the next attempt back). Once B's VM has
// stopped an attempt starts on the restarted VM of A, the prompt is delivered once and answered. Runs on T1 and T2.
const REFUSAL_SCENARIO: unknown = JSON.parse(
  readFileSync(new URL('../scenarios/e2e-38-capacity-refusal.json', import.meta.url), 'utf8'),
);
const WG_A = 'Slot A kz38-wg-a6s8d1';
const WG_B = 'Slot B kz38-wg-b3n5m7';

interface Attempt {
  readonly state: string;
  readonly state_reason: string | null;
  readonly device_id: string | null;
  readonly first_reason: string | null;
  readonly task_state: string;
  readonly task_reason: string | null;
}

test('@E2E-38 @R-0.3 @R-3.12 @R-7.8 @needs-vm a device without RAM for a VM refuses a session, is left out until its next heartbeat and the session starts once the RAM is free', async ({
  page,
  orchestrator,
  authenticator,
}) => {
  test.setTimeout(1_500_000);
  await orchestrator.loadScenario('model', REFUSAL_SCENARIO);
  await authenticator('platform');
  await anonymousBudget(COST.register);
  const onboarded = await onboard(page, orchestrator, 'Ada Capacity');
  const org = onboarded.org;
  const RUNNER = (await spawnRunner(orchestrator, { pool_size: 0, session_idle_seconds: 60, vm_idle_seconds: 60 }))
    .name;
  try {
    const own = await enrollRunner(orchestrator, RUNNER, (await invite(orchestrator, 'device')).code, true);
    expect(await operator(orchestrator, ['certify-pending', '--device', own])).toContain(`certified ${own}`);
    // RAM for exactly one VM on every runner of the run (the runners restart with the same homes)
    await orchestrator.call('POST', '/runners/capacity', { slots: 1 });
    await expectDevice(orchestrator, own, { state: 'active', online: true });
    // one more VM of the run's size fits into the RAM the device reports free
    const { vms } = await orchestrator.call<{ vms: { vm_memory_mib: number } | null }>('GET', '/perf/load');
    expect(vms, 'Lima on the runner device').not.toBeNull();
    const vmFits = async () =>
      (
        await orchestrator.hubQuery<{ fits: boolean | null }>(
          `SELECT (capacity->>'memory_free_mib')::int >= ${vms!.vm_memory_mib} AS fits
             FROM hub.device WHERE id = '${uuid(own)}'`,
        )
      )[0]?.fits;
    await expect.poll(vmFits, { timeout: 120_000, intervals: [2000] }).toBe(true);

    // the device joins the org through the assignment dialog (default workgroup), then two workgroups with only it
    const user = await PageUser.open(page, onboarded.recoveryCode);
    await navigate(page, `/o/${org}/devices`);
    await page.getByTestId('devices.assign.open').click();
    await page.getByTestId('devices.assign.wg').selectOption((await user.log(org)).state.defaultWg);
    const candidate = page.locator(`[data-testid="devices.assign.candidate"][data-device="${own}"]`);
    await expect(candidate).toHaveAttribute('data-verified', 'true');
    await candidate.getByRole('radio').check();
    await page.getByTestId('devices.assign.confirm').click();
    await expect(page.getByTestId('devices.assign')).toHaveCount(0);
    await expect(deviceItem(page, own)).toBeVisible();
    const wgs: string[] = [];
    for (const name of [WG_A, WG_B]) {
      await navigate(page, `/o/${org}/workgroups`);
      await page.getByTestId('workgroups.create.open').click();
      await page.getByTestId('workgroups.create.name').fill(name);
      await page.getByTestId(`workgroups.create.device.${own}`).check();
      await page.getByTestId('workgroups.create.confirm').click();
      wgs.push((await page.getByTestId('workgroups.item').filter({ hasText: name }).getAttribute('data-wg'))!);
    }
    const [wgA, wgB] = wgs;
    const vmOf = async (wg: string) =>
      (
        await orchestrator.hubQuery<{ id: string; state: string }>(
          `SELECT id, state FROM hub.vm WHERE wg_id = '${uuid(wg)}' AND state <> 'deleted'`,
        )
      )[0] ?? null;
    const taskIn = async (wg: string, prompt: string) => {
      await home(page);
      await page.getByTestId('home.wg').selectOption({ label: wg });
      return sendPrompt(page, prompt);
    };

    // workgroup A runs once; its VM stops after the idle intervals and gives its RAM back
    await taskIn(WG_A, 'E2E38-CAP-A1 kz38-prompt-c2d4f6: hello');
    await expectAnswerInChat(page, 'Workgroup A ready kz38-answer-c1a2p3.');
    await expect.poll(async () => (await vmOf(wgA!))?.state, { timeout: 480_000, intervals: [5_000] }).toBe('stopped');
    const vmA = (await vmOf(wgA!))!.id;
    await expect.poll(vmFits, { timeout: 60_000, intervals: [2000] }).toBe(true);

    // workgroup B takes the RAM of the only VM
    await taskIn(WG_B, 'E2E38-CAP-B kz38-prompt-g8h1j3: hello');
    await expectAnswerInChat(page, 'Workgroup B holds the slot kz38-answer-c4b5s6.');
    await expect.poll(vmFits, { timeout: 60_000, intervals: [1000] }).toBe(false);

    // the next task of A: placed on the device (stopped VM of A), refused there, re-scheduled and waiting - the
    // refusing device is no candidate for A until its next heartbeat, although A's stopped VM stands there
    const refused = await taskIn(WG_A, 'E2E38-CAP-A2 kz38-prompt-k5l7z9: hello');
    const attempts = () =>
      orchestrator.hubQuery<Attempt>(
        `SELECT s.state, s.state_reason, s.device_id::text,
                (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1) AS first_reason,
                k.state AS task_state, k.state_reason AS task_reason
           FROM hub.session s JOIN hub.task k ON k.id = s.task_id
          WHERE s.task_id = '${uuid(refused)}' AND s.depth = 0 ORDER BY s.created_at, s.id`,
      );
    const refusedOnOwn = (row: Attempt) =>
      row.state === 'failed' && row.state_reason === 'capacity_exhausted' && row.device_id === own;
    const refusals = async () => (await attempts()).filter(refusedOnOwn).length;
    // one reading of the task and its attempts: every attempt but the newest was refused by the device, the newest
    // waits without a device and the task says why
    let waiting: Attempt[] = [];
    await expect
      .poll(
        async () => {
          waiting = await attempts();
          const newest = waiting.at(-1);
          return (
            waiting.length >= 2 &&
            waiting.slice(0, -1).every(refusedOnOwn) &&
            newest?.state === 'requested' &&
            newest.device_id === null &&
            newest.task_state === 'scheduling'
          );
        },
        { timeout: 120_000, intervals: [1000] },
      )
      .toBe(true);
    expect(waiting.map((row) => row.first_reason)).toEqual([null, ...waiting.slice(1).map(() => 'capacity_exhausted')]);
    expect(waiting.at(-1)!.task_reason).toBe('capacity_exhausted');
    // the browser shows the real reason while an attempt waits
    await expect(page.getByTestId('countdown.reason')).toHaveAttribute('data-reason', 'capacity_exhausted', {
      timeout: 60_000,
    });
    // left out until its next heartbeat, not until it reports free RAM: the device still has none (B's VM runs),
    // and with its next report the attempt is placed there again and refused again
    await expect.poll(refusals, { timeout: 120_000, intervals: [1000] }).toBeGreaterThanOrEqual(2);
    expect(await vmFits()).toBe(false);
    expect((await vmOf(wgB!))?.state).toBe('running');

    // B's session is suspended and its VM stops: the device reports the free RAM, an attempt starts on A's VM
    await expect(page.getByTestId('chat.output').filter({ hasText: 'kz38-answer-c7r8f9' })).toBeVisible({
      timeout: 600_000,
    });
    const done = await attempts();
    expect(done.length).toBeGreaterThanOrEqual(3);
    expect(done.slice(0, -1).every(refusedOnOwn)).toBe(true);
    expect(done.at(-1)).toMatchObject({ device_id: own, first_reason: 'capacity_exhausted' });
    expect(done.at(-1)!.state).not.toBe('failed');
    expect((await vmOf(wgA!))?.id).toBe(vmA);
    // the first prompt was accepted exactly once, and answered once
    const [working] = await orchestrator.hubQuery<{ n: number }>(
      `SELECT count(*)::int AS n FROM hub.session_transition t JOIN hub.session s ON s.id = t.session_id
        WHERE s.task_id = '${uuid(refused)}' AND t.state = 'working'`,
    );
    expect(working).toEqual({ n: 1 });
    await expect(page.getByTestId('chat.output').filter({ hasText: 'kz38-answer-c7r8f9' })).toHaveCount(1);
    await expectNoPlaintext(orchestrator, [
      'kz38-prompt-c2d4f6',
      'kz38-prompt-g8h1j3',
      'kz38-prompt-k5l7z9',
      'kz38-answer-c1a2p3',
      'kz38-answer-c4b5s6',
      'kz38-answer-c7r8f9',
      'kz38-wg-a6s8d1',
      'kz38-wg-b3n5m7',
    ]);
  } finally {
    await orchestrator.call('POST', '/runners/capacity', { slots: null }).catch(() => undefined);
    await removeRunner(orchestrator, RUNNER).catch(() => undefined);
  }
  await closingChecks(orchestrator, true);
});
