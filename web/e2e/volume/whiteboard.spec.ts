// Volume gate (ADR-086 §4): whiteboards with 300 entries on the org and the workgroup level, and the history of an
// entry with 200 versions of 64 KiB each.
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';
import { knownGap } from './gaps.ts';

export const COVERS = [
  'route:/o/:org/whiteboard',
  'route:/o/:org/w/:wg/whiteboard',
  'list:whiteboard.entries',
  'view:whiteboard.history',
  'route:/o/:org/whiteboard/:entry/history',
  'route:/o/:org/w/:wg/whiteboard/:entry/history',
  'route:/o/:org/t/:task/whiteboard/:entry/history',
  'list:whiteboard.history',
];

test('route:/o/:org/whiteboard', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/whiteboard',
    path: orgPath(volume.data, '/whiteboard'),
    ready: (page) => page.getByTestId('whiteboard.item').first(),
    primary: (page) => page.getByTestId('whiteboard.create'),
    also: ['list:whiteboard.entries'],
  });
});

test('route:/o/:org/w/:wg/whiteboard', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/whiteboard',
    path: orgPath(volume.data, `/w/${volume.data.wg}/whiteboard`),
    ready: (page) => page.getByTestId('whiteboard.item').first(),
    primary: (page) => page.getByTestId('whiteboard.create'),
  });
});

test('view:whiteboard.history', async ({ volume }, info) => {
  knownGap(info, 'view:whiteboard.history');
  await volume.open(orgPath(volume.data, `/w/${volume.data.wg}/whiteboard`));
  const page = volume.page;
  const entry = page.locator(`[data-testid="whiteboard.item"][data-entry="${volume.data.whiteboard_entry}"]`);
  await entry.getByTestId('whiteboard.note.more').click({ timeout: 60_000 });
  await entry.getByTestId('whiteboard.item.history').click();
  await measureHere(volume, info, Date.now(), {
    id: 'view:whiteboard.history',
    ready: () => page.getByTestId('whiteboard.history.version').first(),
    primary: () => page.getByTestId('whiteboard.history.close'),
    scroll: () => page.getByTestId('whiteboard.history'),
  });
});

// every version of an entry, in pages of 50: the page behind "Show all" of the dialog
test('route:/o/:org/w/:wg/whiteboard/:entry/history', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/whiteboard/:entry/history',
    path: orgPath(volume.data, `/w/${volume.data.wg}/whiteboard/${volume.data.whiteboard_entry}/history`),
    ready: (page) => page.getByTestId('whiteboard.history.version').first(),
    primary: (page) => page.getByTestId('whiteboard.versions.back'),
    also: ['list:whiteboard.history'],
  });
});

// the same page for the newest entry of the board of the organization and of the task
for (const [id, board] of [
  ['route:/o/:org/whiteboard/:entry/history', () => '/whiteboard'],
  ['route:/o/:org/t/:task/whiteboard/:entry/history', (task: string) => `/t/${task}/whiteboard`],
] as const) {
  test(id, async ({ volume }, info) => {
    const path = orgPath(volume.data, board(volume.data.big_task));
    await volume.open(path);
    const entry = volume.page.locator('[data-testid="whiteboard.item"][data-type="entry"]').first();
    await entry.waitFor({ timeout: 60_000 });
    await openView(volume, info, {
      id,
      path: `${path}/${await entry.getAttribute('data-entry')}/history`,
      ready: (page) => page.getByTestId('whiteboard.history.version').first(),
      primary: (page) => page.getByTestId('whiteboard.versions.back'),
    });
  });
}
