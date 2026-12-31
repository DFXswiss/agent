// Volume gate (ADR-086 §4) and calm-page guard (ADR-796) of milestones (ADR-1049 section 9): the overview of the
// volume org, every milestone, the form, one milestone and its three lists. The volume seed holds no milestone: the
// volume user (an admin of the org) creates one through the form when the full list names none, and gives it a pull
// request of the volume workgroup (the first row of its "Pull requests" view), the small task and one checklist item, so
// the page of the milestone and its lists have rows.
import { expect, type Page } from '@playwright/test';
import { headHeights } from '../helpers/head-height.ts';
import { orgPath, test, type VolumeUser } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/milestones',
  'route:/o/:org/milestones/all',
  'route:/o/:org/milestones/new',
  'route:/o/:org/milestones/:milestone',
  'route:/o/:org/milestones/:milestone/edit',
  'route:/o/:org/milestones/:milestone/prs',
  'route:/o/:org/milestones/:milestone/tasks',
  'route:/o/:org/milestones/:milestone/items',
  'list:milestones',
  'list:milestone.prs',
  'list:milestone.tasks',
  'list:milestone.items',
];

const TITLE = 'Volume milestone';
/** The widths the head of the overview is measured at: phones, a tablet, desktops, the breakpoint `md` (861 px) and both
 *  sides of the widths at which its tools begin to stand in one line and beside the heading (323 and 509 px in English,
 *  355 and 564 px in German; "Every milestone" alone beside it from 356 and 389 px), where the line is shortest. */
const HEAD_WIDTHS = [
  320, 322, 323, 354, 355, 356, 370, 388, 389, 390, 508, 509, 530, 560, 563, 564, 590, 600, 620, 768, 860, 861, 1280,
];

/** The address of the first milestone of the full list; one is created through the form while there is none. */
async function aMilestone(volume: VolumeUser): Promise<string> {
  const page = volume.page;
  await volume.open(orgPath(volume.data, '/milestones/all'));
  const first = page.getByTestId('milestones.row.link').first();
  const none = page.getByTestId('milestones.all.empty');
  await first.or(none).waitFor({ timeout: 60_000 });
  if (await first.isVisible()) return (await first.getAttribute('href'))!;
  return create(volume, page);
}

async function create(volume: VolumeUser, page: Page): Promise<string> {
  // a pull request of the volume workgroup, of any person and age: the first row of its view
  await volume.open(orgPath(volume.data, `/w/${volume.data.wg}/pulls/all`));
  const pull = await page.getByTestId('pulls.item').first().getAttribute('data-pull', { timeout: 60_000 });
  await volume.open(orgPath(volume.data, '/milestones/new'));
  const form = page.getByTestId('milestone.new.form');
  await form.getByTestId('milestone.new.form.title').fill(TITLE);
  await form.getByTestId('milestone.new.form.goal').fill('The goal of the volume milestone.');
  await form.getByTestId('milestone.new.form.day').fill('2999-12-31');
  await form.getByTestId('milestone.new.form.submit').click();
  await page.getByTestId('milestone.summary').waitFor({ timeout: 60_000 });
  const path = new URL(page.url()).pathname;
  for (const id of ['prs', 'tasks', 'items']) await page.getByTestId(`milestone.${id}.section.toggle`).click();
  if (pull !== null && pull !== '') {
    await page.getByTestId('milestone.link-pr.input').fill(pull);
    await page.getByTestId('milestone.link-pr.submit').click();
    await page.getByTestId('milestone.pr').first().waitFor({ timeout: 60_000 });
  }
  await page.getByTestId('milestone.link-task.input').fill(volume.data.small_task);
  await page.getByTestId('milestone.link-task.submit').click();
  await page.getByTestId('milestone.task').first().waitFor({ timeout: 60_000 });
  await page.getByTestId('milestone.add-item.input').fill('A step without a pull request');
  await page.getByTestId('milestone.add-item.submit').click();
  await page.getByTestId('milestone.checklist-item').first().waitFor({ timeout: 60_000 });
  return path;
}

test('route:/o/:org/milestones', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/milestones',
    path: orgPath(volume.data, '/milestones'),
    // the card of the open milestones, shown once the overview is read (the former `milestones.overview` is gone)
    ready: (page) => page.getByTestId('milestones.open'),
    // the magnifier of the filter card, always there; "Create" shows only where the user may create in a scope
    primary: (page) => page.getByTestId('milestones.filter.toggle'),
  });
  // the filter card at this width: closed it takes no height, and its button none of the head's
  const page = volume.page;
  const toggle = page.getByTestId('milestones.filter.toggle');
  const card = page.getByTestId('milestones.filters');
  const boxOf = async (id: string) => (await page.getByTestId(id).boundingBox())!;
  const gap = async () => {
    const head = await boxOf('milestones.head');
    return (await boxOf('milestones.tiles')).y - (head.y + head.height);
  };
  await expect(card).toHaveCount(0);
  expect(await gap()).toBeCloseTo(16, 0);
  const { width, height } = (await toggle.boundingBox())!;
  expect([width, height]).toEqual([44, 44]);
  // at no width does the button make the head higher, or lower, or cover what stands beside it, or push a part of the
  // head over the inset of the page or the page over the window
  for (const read of await headHeights(page, HEAD_WIDTHS)) {
    const at = `${read.locale} at ${read.width} px`;
    expect(read, at).toMatchObject({ withButton: read.without, clear: true, overflow: 0, beyond: 0 });
    // nor does its target take anything of the target of the heading's (i)
    expect(read, at).toMatchObject({ info: [44, 44], shared: 0 });
    // the tools stand where they stand without it, but where the line is up to 28 px too short for both
    expect(read.moved, at).toBeLessThanOrEqual(read.width < 600 ? 28 : 0);
  }
  await toggle.click();
  await expect(card).toBeVisible();
  await expect(page.getByTestId('milestones.filter.search')).toBeFocused();
  // Escape closes the card, keeps the text of the search, and the button names it
  await page.getByTestId('milestones.filter.search').fill('volume');
  await page.keyboard.press('Escape');
  await expect(card).toHaveCount(0);
  await expect(toggle).toBeFocused();
  await expect(page.getByTestId('milestones.filter.mark')).toHaveText('1');
  expect(await gap()).toBeCloseTo(16, 0);
});

test('route:/o/:org/milestones/new', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/new',
    path: orgPath(volume.data, '/milestones/new'),
    ready: (page) => page.getByTestId('milestone.new.form'),
    primary: (page) => page.getByTestId('milestone.new.form.title'),
  });
});

test('route:/o/:org/milestones/:milestone', async ({ volume }, info) => {
  const path = await aMilestone(volume);
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/all',
    path: orgPath(volume.data, '/milestones/all'),
    ready: (page) => page.getByTestId('milestones.row').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:milestones'],
  });
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/:milestone',
    path,
    ready: (page) => page.getByTestId('milestone.summary'),
    primary: (page) => page.getByTestId('milestone.prs.section.toggle'),
  });
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/:milestone/edit',
    path: `${path}/edit`,
    ready: (page) => page.getByTestId('milestone.edit.form'),
    primary: (page) => page.getByTestId('milestone.edit.form.title'),
  });
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/:milestone/prs',
    path: `${path}/prs`,
    ready: (page) => page.getByTestId('milestone.pr').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:milestone.prs'],
  });
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/:milestone/tasks',
    path: `${path}/tasks`,
    ready: (page) => page.getByTestId('milestone.task').first(),
    primary: (page) => page.getByTestId('milestone.link-task.input'),
    also: ['list:milestone.tasks'],
  });
  await openView(volume, info, {
    id: 'route:/o/:org/milestones/:milestone/items',
    path: `${path}/items`,
    ready: (page) => page.getByTestId('milestone.checklist-item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:milestone.items'],
  });
});
