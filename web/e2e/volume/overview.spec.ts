// Volume gate (ADR-086 §4): the task overview of the org (every readable workgroup; 5 000 tasks in one).
import { expect, orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

const EMPTY_BOARD_STAGES = [
  ['waiting', 'list:tasks.board.waiting'],
  ['working', 'list:tasks.board.working'],
  ['closed', 'list:tasks.board.closed'],
] as const;
const EMPTY_BOARD_MESSAGE = 'No loaded tasks in this stage.';

export const COVERS = [
  'route:/o/:org/tasks',
  'list:tasks.overview',
  'list:tasks.board.waiting',
  'list:tasks.board.working',
  'list:tasks.board.no-agent',
  'list:tasks.board.closed',
];

test('route:/o/:org/tasks', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/tasks',
    path: orgPath(volume.data, '/tasks'),
    ready: (page) => page.getByTestId('tasks.row').first(),
    primary: (page) => page.getByTestId('tasks.search'),
    also: ['list:tasks.overview'],
  });
});

test('the four bounded board lists', async ({ volume }, info) => {
  const page = volume.page;
  const stage = (name: string) => page.getByTestId(`tasks.board.stage.${name}`);
  const list = (name: string) => page.locator(`[data-list="tasks.board.${name}"]`);
  const empty = (name: string) => stage(name).getByText(EMPTY_BOARD_MESSAGE, { exact: true });

  const populated = await openView(volume, info, {
    // The volume data's 5 000 idle tasks populate No agent. Waiting, Working and Closed are genuinely empty.
    id: 'list:tasks.board.no-agent',
    path: orgPath(volume.data, '/tasks?view=board'),
    ready: (shown) =>
      shown
        .locator('[data-testid="tasks.table"][aria-busy="false"] [data-list="tasks.board.no-agent"]')
        .getByTestId('tasks.board.card')
        .first(),
    primary: (shown) => shown.getByTestId('tasks.search'),
  });
  expect(populated.grown).toBeGreaterThan(0);
  expect(populated.shownRows).toBeLessThanOrEqual(50);
  await expect(list('no-agent')).toBeVisible();
  await expect(stage('no-agent').getByTestId('tasks.board.card').first()).toBeVisible();

  const select = page.getByTestId('tasks.board.stage-select');
  for (const [name, id] of EMPTY_BOARD_STAGES) {
    const since = Date.now();
    if (await select.isVisible()) {
      await select.selectOption(name);
      await expect(select).toHaveValue(name);
    }
    await expect(stage(name)).toBeVisible();
    await expect(page.getByTestId('tasks.list-loading')).toHaveCount(0);
    await expect(page.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'false');
    await expect(stage(name).getByTestId('tasks.board.card')).toHaveCount(0);
    await expect(empty(name)).toBeVisible();
    await measureHere(volume, info, since, {
      id,
      ready: () => empty(name),
      primary: () => page.getByTestId('tasks.search'),
    });
  }
});
