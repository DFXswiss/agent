// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the platform overview of devices and VMs of a user with
// the platform role inviter (a platform admin), over every device of the volume hub – the landing page with one row
// per device, every device on its full list, every device with central work starts, and one device with its VMs in
// groups.
import type { Locator } from '@playwright/test';
import { expect, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/platform/fleet',
  'route:/platform/fleet/all',
  'route:/platform/fleet/:device',
  'route:/platform/fleet/:device/vms',
  'route:/platform/fleet/:device/orgs',
  'route:/platform/fleet/work-starts',
  'list:platform.fleet',
  'list:platform.fleet.vms',
  'list:platform.fleet.orgs',
  'list:platform.fleet.work-starts',
];

test('route:/platform/fleet/work-starts', async ({ volume }, info) => {
  // every device with central work starts (WORK-DISK): its rows, or the sentence that none waits or that the hub does
  // not report them
  await openView(volume, info, {
    id: 'route:/platform/fleet/work-starts',
    path: '/platform/fleet/work-starts',
    ready: (page) =>
      page
        .getByTestId('platform-fleet.work-starts.row')
        .first()
        .or(page.getByTestId('platform-fleet.work-starts.empty')),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:platform.fleet.work-starts'],
  });
});

/** The drawing of a chart: the uPlot canvas on a wide screen, the sparkline on a phone. */
const DRAWING = '[data-testid="monitoring.chart.canvas"] canvas, [data-testid="monitoring.chart.sparkline"]';

/** The charts of `section` that are drawn (not "No data", not loading). */
const drawn = (section: Locator) =>
  section.getByTestId('monitoring.chart').filter({ has: section.page().locator(DRAWING) });

test('route:/platform/fleet', async ({ volume }, info) => {
  // the page is measured with its two charts drawn from the hub's fleet steps (the volume hub stores a day of them),
  // open at load (the C6 exception of 2026-12-26): the height of the calm-page guard (C2) is that of the drawn charts
  await openView(volume, info, {
    id: 'route:/platform/fleet',
    path: '/platform/fleet',
    ready: (page) => drawn(page.getByTestId('platform-fleet.charts')).nth(1),
    // the account entry of the header: the category "Platform" (ADR-765) is hidden on the phone project
    primary: (page) => page.getByTestId('shell.settings'),
  });
  const charts = volume.page.getByTestId('platform-fleet.charts');
  await expect(drawn(charts)).toHaveCount(2);
  await expect(charts.getByTestId('monitoring.chart.empty')).toHaveCount(0);
  // what the free capacity is (Review 2 of #3035): from `md` behind the (i) beside the head of its column; at a phone's
  // width, where the table has no head row, behind the (i) beside the heading of the devices instead
  const page = volume.page;
  const phone = (page.viewportSize()?.width ?? 1280) < 768;
  const column = page.getByTestId('platform-fleet.col.load.info');
  await (phone ? expect(column).toBeHidden() : expect(column).toBeVisible());
  await page.getByTestId('platform-fleet.devices.info').click();
  const sentence = page.getByTestId('platform-fleet.devices.info.load');
  await (phone ? expect(sentence).toBeVisible() : expect(sentence).toBeHidden());
  await page.getByTestId('platform-fleet.devices.info.close').click();
});

test('route:/platform/fleet/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/fleet/all',
    path: '/platform/fleet/all',
    ready: (page) => page.getByTestId('platform-fleet.device').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:platform.fleet'],
  });
});

test('route:/platform/fleet/:device', async ({ volume }, info) => {
  // the address of a device is read from the full list, the one with the most VMs first
  await openView(volume, info, {
    id: 'list:platform.fleet',
    path: '/platform/fleet/all?sort=vms',
    ready: (page) => page.getByTestId('platform-fleet.device').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
  const path = await volume.page.getByTestId('platform-fleet.device.link').first().getAttribute('href');
  if (path === null) throw new Error('the full list of the platform overview names no device');
  await openView(volume, info, {
    id: 'route:/platform/fleet/:device',
    path,
    ready: (page) => page.getByTestId('platform-fleet.groups'),
    primary: (page) => page.getByTestId('platform-fleet.vms.search-all'),
  });
  // the VMs of a group: closed until asked for, unless the group needs attention
  const page = volume.page;
  const agents = page.locator('[data-testid="platform-fleet.group"][data-group="agent"]');
  if ((await agents.getByTestId('platform-fleet.group.vms').getAttribute('data-open')) !== 'true')
    await agents.getByTestId('platform-fleet.group.vms.toggle').click({ timeout: 30_000 });
  await expect(agents.getByTestId('platform-fleet.vm').first()).toBeVisible({ timeout: 30_000 });
  // the device's chart, closed until asked for (C6): drawn from its own fleet steps once open
  await page.getByTestId('platform-fleet.device.charts.disclosure.toggle').click({ timeout: 30_000 });
  await expect(drawn(page.getByTestId('platform-fleet.device.charts'))).toHaveCount(1, { timeout: 30_000 });
  await expect(page.getByTestId('platform-fleet.device.charts').getByTestId('monitoring.chart.empty')).toHaveCount(0);
  // every VM of the device, the list page behind "Show all"
  await openView(volume, info, {
    id: 'route:/platform/fleet/:device/vms',
    path: `${path}/vms`,
    ready: (current) => current.getByTestId('platform-fleet.vm').first(),
    primary: (current) => current.getByTestId('calm.filter.search'),
    also: ['list:platform.fleet.vms'],
  });
  // the organizations of the device that serves some (`fleet_device_orgs` of the data set): the volume org's own
  await openView(volume, info, {
    id: 'route:/platform/fleet/:device/orgs',
    path: `/platform/fleet/${volume.data.device}/orgs`,
    ready: (current) => current.getByTestId('platform-fleet.org-row').first(),
    primary: (current) => current.getByTestId('calm.filter.search'),
    also: ['list:platform.fleet.orgs'],
  });
});
