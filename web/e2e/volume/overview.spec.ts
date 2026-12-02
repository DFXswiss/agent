// Volume gate (ADR-086 §4): the task overview of the org (every readable workgroup; 5 000 tasks in one).
import { expect, orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

const BOARD_STAGES = [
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
  const select = page.getByTestId('tasks.board.stage-select');

  const since = await volume.open(orgPath(volume.data, '/tasks?view=board'));
  await expect(page.getByTestId('tasks.board')).toBeVisible();
  const phone = await select.isVisible();
  if (phone) {
    await select.selectOption('no-agent');
    await expect(select).toHaveValue('no-agent');
  }
  await expect(stage('no-agent')).toBeVisible();
  await expect(page.getByTestId('tasks.list-loading')).toHaveCount(0);
  await expect(page.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'false');
  const noAgentCards = stage('no-agent').getByTestId('tasks.board.card');
  await expect(noAgentCards.first()).toBeVisible();
  const populated = await measureHere(volume, info, since, {
    // The volume data's 5 000 idle tasks populate No agent.
    id: 'list:tasks.board.no-agent',
    ready: () => noAgentCards.first(),
    primary: () => noAgentCards.first().getByTestId('tasks.board.card.title'),
  });
  expect(populated.grown).toBeGreaterThan(0);
  expect(populated.shownRows).toBeLessThanOrEqual(50);
  await expect(list('no-agent')).toBeVisible();
  await expect(noAgentCards.first()).toBeVisible();

  for (const [name, id] of BOARD_STAGES) {
    const since = Date.now();
    if (phone) {
      await select.selectOption(name);
      await expect(select).toHaveValue(name);
    }
    await expect(stage(name)).toBeVisible();
    await expect(page.getByTestId('tasks.list-loading')).toHaveCount(0);
    await expect(page.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'false');
    const cards = stage(name).getByTestId('tasks.board.card');
    const rendered = cards.first().or(empty(name)).first();
    await expect(rendered).toBeVisible();
    const cardCount = await cards.count();
    if (name === 'working') expect(cardCount).toBeGreaterThan(0);
    await measureHere(volume, info, since, {
      id,
      ready: () => rendered,
      primary: () =>
        cardCount > 0 ? cards.first().getByTestId('tasks.board.card.title') : page.getByTestId('tasks.search'),
    });
  }
});
