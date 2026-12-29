// Volume gate (ADR-086 §4): the chat of a task with 10 000 items of every chat kind (prompts, messages, tool calls,
// files and file groups, denied hooks, status items, operation cards and results, subagent items, work-VM jobs and
// states, test runs, browser sessions) plus items at the event bound and very long lines; the scaling check against a
// task with 1 000 items per kind.
import { reportTimes } from '../helpers/time-report.ts';
import { expect, orgPath, test } from './fixtures.ts';
import { BUDGET, type Measurement, record } from './budget.ts';
import { knownGap, UNSEEDABLE } from './gaps.ts';
import { measureHere, openView } from './views.ts';

/** The chat kinds of `src/ui/chat-items/*.tsx` (each rendered in the measured window of the big task). */
const KINDS = [
  'browser.state',
  'countdown',
  'file-group',
  'mac.state',
  'operation.params',
  'operation.result',
  'pr.fix_instruction',
  'prompt',
  'session.error',
  'session.file',
  'session.hook',
  'session.output',
  'session.status',
  'session.tool',
  'test.run',
  'workvm.run',
  'workvm.state',
] as const;

export const COVERS = [
  'route:/o/:org/t/:task',
  'tab:chat',
  'list:task.chat',
  'list:chat.files',
  'route:/o/:org/t/:task/sessions/:session/files',
  'chat:browser.state',
  'chat:countdown',
  'chat:file-group',
  'chat:mac.state',
  'chat:operation.params',
  'chat:operation.result',
  'chat:pr.fix_instruction',
  'chat:prompt',
  'chat:session.error',
  'chat:session.file',
  'chat:session.hook',
  'chat:session.input',
  'chat:session.output',
  'chat:session.status',
  'chat:session.tool',
  'chat:test.run',
  'chat:workvm.run',
  'chat:workvm.state',
  'chat:subagent',
  'scale:chat',
];

const chatView = (task: string, id: string, also: readonly string[] = []) => ({
  id,
  // the chat is a tab of its own; the plain link of a task opens "Details" (ADR-105 addendum of 2026-12-02)
  path: `${task}?tab=chat`,
  ready: (page: import('@playwright/test').Page) => page.getByTestId('chat.item').first(),
  primary: (page: import('@playwright/test').Page) => page.getByTestId('chat.composer.prompt'),
  also,
});

// the scaling check compares the two measurements above it: the file runs in one worker, in order
test.describe.configure({ mode: 'serial' });

let small: Measurement | null = null;
let bigResult: Measurement | null = null;
/** The list page of the newest run of file changes the chat of the volume task shows ("Show all" of the group). */
let filesHref: string | null = null;

test('scale:chat.1000', async ({ volume }, info) => {
  knownGap(info, 'scale:chat.1000');
  small = await openView(
    volume,
    info,
    chatView(orgPath(volume.data, `/t/${volume.data.small_task}`), 'scale:chat.1000'),
  );
});

test('route:/o/:org/t/:task', async ({ volume }, info) => {
  knownGap(info, 'route:/o/:org/t/:task');
  const view = chatView(orgPath(volume.data, `/t/${volume.data.big_task}`), 'route:/o/:org/t/:task', [
    'tab:chat',
    'list:task.chat',
  ]);
  const since = await volume.open(view.path);
  const page = volume.page;
  // every chat kind is rendered in the view as it opens (its first window holds the newest rows of every kind);
  // counted before `measure` moves the window
  const shown: string[] = [];
  let ownTime = 0;
  if (
    await view
      .ready(page)
      .waitFor({ timeout: 60_000 })
      .then(
        () => true,
        () => false,
      )
  ) {
    // the user's prompts of the newest page may arrive a moment after the session events (this wait and the counting
    // are the test's own time: left out of "usable")
    const waited = Date.now();
    await page
      .locator('[data-testid="chat.item"][data-kind="prompt"]')
      .first()
      .waitFor({ timeout: 15_000 })
      .catch(() => undefined);
    for (const kind of KINDS) {
      const count = await page.locator(`[data-testid="chat.item"][data-kind="${kind}"]`).count();
      if (count > 0) shown.push(`chat:${kind}`);
    }
    // a file group lists its files when opened; on slow devices the group may render a moment after the first
    // window and the list may expand a moment after the click, so wait for both instead of checking once. The newest
    // group is the one of more than ten files (`Seeder.grouped_files`): only it leads to the list page
    const group = page.getByTestId('chat.files.toggle').last();
    const grouped = await group.waitFor({ timeout: 15_000 }).then(
      () => true,
      () => false,
    );
    if (grouped) await group.click({ timeout: 10_000 }).catch(() => undefined);
    await expect
      .poll(() => page.getByTestId('chat.files.list').first().isVisible(), { timeout: 15_000 })
      .toBe(true)
      .catch(() => undefined);
    filesHref = await page
      .getByTestId('chat.files.show-all')
      .first()
      .getAttribute('href', { timeout: 5_000 })
      .catch(() => null);
    if ((await page.getByTestId('chat.item.subagent').count()) > 0) shown.push('chat:subagent');
    ownTime = Date.now() - waited;
  }
  const big = await measureHere(volume, info, since + ownTime, view);
  // a kind not in the newest window must appear once the window moved to earlier rows
  if (big.elements >= 0) {
    for (const kind of KINDS) {
      if (shown.includes(`chat:${kind}`)) continue;
      const count = await page.locator(`[data-testid="chat.item"][data-kind="${kind}"]`).count();
      if (count > 0) shown.push(`chat:${kind}`);
    }
  }
  record(big, shown);
  const missing = [...KINDS.map((kind) => `chat:${kind}`), 'chat:subagent'].filter(
    (id) => !shown.includes(id) && !(id in UNSEEDABLE),
  );
  expect.soft(missing, 'chat kinds not rendered in the volume task').toEqual([]);
  bigResult = big;
});

// the files of one run, behind "Show all" of its row in the chat
test('route:/o/:org/t/:task/sessions/:session/files', async ({ volume }, info) => {
  expect(filesHref, 'a run of more than ten files in the chat of the volume task').not.toBeNull();
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/sessions/:session/files',
    path: filesHref!,
    ready: (page) => page.getByTestId('chat.files.page.rows'),
    primary: (page) => page.getByTestId('chat.files.page.back'),
    also: ['list:chat.files'],
  });
});

test('scale:chat', async ({ volume: _volume }, info) => {
  // 10 times the items may cost at most twice the heap (a hard bound, ADR-086 §4) and three times the time until usable
  // (or at most a second more: sub-second times are mostly noise of the shared device); the time is reported and fails
  // no test (ADR-3753, `helpers/time-report.ts`)
  expect(small, 'the 1 000-item chat was measured').not.toBeNull();
  expect(bigResult, 'the 10 000-item chat was measured').not.toBeNull();
  const [low, high] = [small!, bigResult!];
  const time = high.usableMs === null || low.usableMs === null ? Infinity : high.usableMs / low.usableMs;
  const extra = high.usableMs === null || low.usableMs === null ? Infinity : high.usableMs - low.usableMs;
  const heap = high.heapMb / Math.max(1, low.heapMb);
  console.log(
    `KOR-35 ${info.project.name} scale:chat: time factor ${time.toFixed(2)} (+${extra} ms), heap factor ${heap.toFixed(2)}`,
  );
  const factor = `time factor ${time.toFixed(2)} (+${extra} ms) 10 000 / 1 000 items per kind`;
  const overTime =
    time <= BUDGET.maxTimeScalingFactor || extra <= BUDGET.scalingSlackMs
      ? []
      : [`${factor} > ${BUDGET.maxTimeScalingFactor}`];
  record({ ...high, id: 'scale:chat', violations: [], overTime });
  reportTimes(`KOR-35 ${info.project.name} scale:chat`, overTime, info);
  expect.soft(heap, 'heap factor 10 000 / 1 000 items per kind').toBeLessThanOrEqual(BUDGET.maxScalingFactor);
});
