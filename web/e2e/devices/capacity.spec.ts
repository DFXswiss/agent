// The capacity of a device card (06-web.md section 7.3, contracts/changes/E-71.md, CAPACITY-STATE.md) against the
// real hub and the device double, on the desktop and both phones: a device whose CPU is fully in use while most of its
// memory is free shows its load score first - "Load 100%", the one number the hub places new sessions by - with the
// CPU use and the RAM use of the whole device as two bars of one style, one under the other, then the memory bar of
// its VM budget with the memory promised to its VMs; a busy CPU is no capacity warning. The page keeps the layout,
// touch-target and accessibility checks of every signed-in route. A device with VMs waiting in its queue, and one
// whose memory for VMs is all promised while its RAM is free, get the amber badge that says so - never "Capacity low:
// memory" - and its (i) opens the sheet with the rule and the device's numbers, checked with the sheet open as well.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { openSection } from '../helpers/collapse.ts';
import { freshUser } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { navigateInApp } from '../helpers/whiteboard.ts';
import { device, openDevice } from '../helpers/device-detail.ts';

/** A fresh user whose new platform device (the double's `options`) is assigned to the default workgroup; its card. */
async function assigned(page: Page, origin: string, options: Parameters<typeof freshUser>[2]) {
  const ada = await freshUser(page, origin, options);
  const defaultWg = (await (await PageUser.open(page, ada.recoveryCode)).log(ada.org)).state.defaultWg;
  await navigateInApp(page, `/o/${ada.org}/devices`);
  await page.getByTestId('devices.assign.open').click();
  await page.getByTestId('devices.assign.wg').selectOption(defaultWg);
  const candidate = page.locator(`[data-testid="devices.assign.candidate"][data-device="${ada.device}"]`);
  await expect(candidate).toHaveAttribute('data-verified', 'true');
  await candidate.getByRole('radio').check();
  await page.getByTestId('devices.assign.confirm').click();
  await expect(page.getByTestId('devices.assign')).toHaveCount(0);
  // the measured values are a section of the card, closed while the card shows no warning
  await openSection(await openDevice(page, ada.device), 'devices.item.values');
  return device(page, ada.device);
}

test('a device card shows the load score with a CPU and a RAM bar; a CPU fully in use is no warning', async ({
  page,
  baseURL,
}) => {
  // a device whose CPU is fully in use while 48 of 64 GiB are free: its load score is 100, the larger of the two
  const item = await assigned(page, baseURL!, { free: 6, poolReady: 0, cpuUsePct: 100 });
  const load = item.getByTestId('devices.item.load');
  const cpu = item.getByTestId('devices.item.cpu');
  const ram = item.getByTestId('devices.item.ram');
  const memory = item.getByTestId('devices.item.memory');
  await expect(load).toHaveText(/^Load 100%$/);
  await expect(load).toHaveAttribute('data-load', 'fresh');
  await expect(cpu).toHaveText(/^CPU 100% in use$/);
  await expect(ram).toHaveText(/^Memory of the device 25% in use$/);
  // the bars of the load carry no verdict: nothing is "short"
  await expect(cpu).toHaveAttribute('data-short', 'false');
  await expect(ram).toHaveAttribute('data-short', 'false');
  await expect(memory).toHaveText('16 of 64 GiB memory in use');
  await expect(memory).toHaveAttribute('data-short', 'false');
  // the promise beside the measured use; nothing waits, so no queue
  await expect(item.getByTestId('devices.item.memory.promise')).toHaveText('16 of at most 128 GiB promised to VMs');
  // one style, one under the other: the same size, the load first, then the CPU, the RAM and the VM memory
  const boxes = [];
  for (const bar of [cpu, ram, memory]) boxes.push((await bar.getByRole('meter').boundingBox())!);
  const [cpuBox, ramBox, memoryBox] = boxes as [(typeof boxes)[0], (typeof boxes)[0], (typeof boxes)[0]];
  expect([ramBox.width, ramBox.height, ramBox.x]).toEqual([cpuBox.width, cpuBox.height, cpuBox.x]);
  expect([memoryBox.width, memoryBox.height, memoryBox.x]).toEqual([cpuBox.width, cpuBox.height, cpuBox.x]);
  expect((await load.boundingBox())!.y).toBeLessThan(cpuBox.y);
  expect(ramBox.y).toBeGreaterThan(cpuBox.y + cpuBox.height);
  expect(memoryBox.y).toBeGreaterThan(ramBox.y + ramBox.height);
  // the CPU bar names no cores: they are a detail of the card
  await expect(item.getByTestId('devices.item.details')).toContainText('CPUs: 8');
  // a busy CPU is the device's load, not a capacity warning (the removed reason `cpu`)
  await expect(item.getByTestId('devices.item.capacity-low')).toHaveCount(0);
  await expect(item.getByTestId('devices.item.capacity-low.why')).toHaveCount(0);
  // the score stands once on the card
  await expect(item.getByTestId('devices.item.load')).toHaveCount(1);
  expect(await layoutProblems(page)).toEqual([]);
});

test('a device that reports no figures of its own still shows the load the hub stored', async ({ page, baseURL }) => {
  // the double's default measurement: 10% CPU, 25% of its VM memory in use
  const item = await assigned(page, baseURL!, { free: 6, poolReady: 0 });
  await expect(item.getByTestId('devices.item.load')).toHaveText(/^Load 25%$/);
  await expect(item.getByTestId('devices.item.cpu')).toHaveText(/^CPU 10% in use$/);
  await expect(item.getByTestId('devices.item.ram')).toHaveText(/^Memory of the device 25% in use$/);
  await expect(item.getByTestId('devices.item.capacity-low')).toHaveCount(0);
});

test('VMs waiting in the queue of a device with free RAM: an amber badge that names the queue, not the memory', async ({
  page,
  baseURL,
}) => {
  // 8 of 64 GiB free (not short), two VMs of 8 GiB waiting in its queue: they will take it
  const item = await assigned(page, baseURL!, { free: 1, poolReady: 0, cpuUsePct: 10, queued: 2 });
  await expect(item.getByTestId('devices.item.memory')).toHaveText('56 of 64 GiB memory in use');
  await expect(item.getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'false');
  await expect(item.getByTestId('devices.item.memory.promise')).toHaveText(
    '56 of at most 128 GiB promised to VMs · Queue: 2 VM(s) with 16 GiB',
  );
  const badge = item.getByTestId('devices.item.capacity-low');
  await expect(badge).toHaveText('VM starts queued');
  // amber is the design's tone `warn` of the ring and word (#1608; `Capacity.tsx`)
  await expect(badge).toHaveAttribute('data-tone', 'warn');
  expect(await layoutProblems(page)).toEqual([]);
  await item.getByTestId('devices.item.capacity-low.why').click();
  await expect(page.getByTestId('devices.capacity-low.why.queued')).toHaveText(
    'Queue: 2 VM(s) wait for 16 GiB; after them less than 10 % (6.4 GiB) is left free – they will take the free memory.',
  );
  await expect(page.getByTestId('devices.capacity-low.why.memory')).toHaveText(
    'Memory: 8 of 64 GiB really free (measured), at least 10 % (6.4 GiB) – not low.',
  );
  await page.keyboard.press('Escape');
});

test('all memory for VMs promised while the RAM is free: an amber badge that says so', async ({ page, baseURL }) => {
  const item = await assigned(page, baseURL!, { free: 6, poolReady: 0, cpuUsePct: 10, promisedFull: true });
  await expect(item.getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'false');
  await expect(item.getByTestId('devices.item.memory.promise')).toHaveText('128 of at most 128 GiB promised to VMs');
  const badge = item.getByTestId('devices.item.capacity-low');
  await expect(badge).toHaveText('All memory for VMs promised');
  // amber is the design's tone `warn` of the ring and word (#1608; `Capacity.tsx`)
  await expect(badge).toHaveAttribute('data-tone', 'warn');
  await item.getByTestId('devices.item.capacity-low.why').click();
  await expect(page.getByTestId('devices.capacity-low.why.promised')).toHaveText(
    'Promises: 128 of at most 128 GiB promised to VMs, 0 GiB left for new VMs, less than 10 % (6.4 GiB) – all memory for VMs promised.',
  );
  await page.keyboard.press('Escape');
});
