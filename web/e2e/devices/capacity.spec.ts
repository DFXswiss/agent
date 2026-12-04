// The capacity of a device card (06-web.md section 7.3, contracts/changes/DEVICE-CPU.md, CAPACITY-STATE.md) against the
// real hub and the device double, on the desktop and both phones: a device whose CPU is over the admission's bound
// while most of its memory is free shows a memory and a CPU bar of one style, one under the other, the CPU bar red, and
// under the memory bar the memory promised to its VMs; the capacity-low badge names the CPU, and its (i) opens the
// sheet with the rule and the device's numbers. The page keeps the layout, touch-target and accessibility checks of
// every signed-in route, with the sheet open as well. A device that reports its load without its cores shows no CPU
// bar, and its (i) gives the load per core in percent. A device with VMs waiting in its queue, and one whose every VM
// place is promised while its RAM is free, get the amber badge that says so - never "Capacity low: memory".
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { freshUser } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { navigateInApp } from '../helpers/whiteboard.ts';

const device = (page: Page, id: string) => page.locator(`[data-testid="devices.item"][data-device="${id}"]`);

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
  return device(page, ada.device);
}

test('a device card shows a memory and a CPU bar and the warning names the CPU, explained in its (i)', async ({
  page,
  baseURL,
}) => {
  // a device whose CPU is over its bound (load 16 of 8 cores, bound 7) while 48 of 64 GiB are free
  const item = await assigned(page, baseURL!, { free: 6, poolReady: 0, cpuLoadPct: 200 });
  const memory = item.getByTestId('devices.item.memory');
  const cpu = item.getByTestId('devices.item.cpu');
  await expect(memory).toHaveText('16 of 64 GiB memory in use');
  await expect(memory).toHaveAttribute('data-short', 'false');
  // the promise beside the measured use; nothing waits, so no queue
  await expect(item.getByTestId('devices.item.memory.promise')).toHaveText('16 of at most 128 GiB promised to VMs');
  await expect(cpu).toHaveText('CPU load 16 of 8 cores · limit 7');
  await expect(cpu).toHaveAttribute('data-short', 'true');
  // one style, one under the other: the same size, the CPU bar below the memory bar
  const memoryBox = (await memory.getByRole('meter').boundingBox())!;
  const cpuBox = (await cpu.getByRole('meter').boundingBox())!;
  expect([cpuBox.width, cpuBox.height, cpuBox.x]).toEqual([memoryBox.width, memoryBox.height, memoryBox.x]);
  expect(cpuBox.y).toBeGreaterThan(memoryBox.y + memoryBox.height);
  // the cores stand once on the card: in the CPU bar, not in the details as well
  await expect(item).not.toContainText('CPUs');
  await expect(item.getByTestId('devices.item.capacity-low')).toHaveText('Capacity low: CPU');
  expect(await layoutProblems(page)).toEqual([]);

  await item.getByRole('button', { name: 'Why “Capacity low: CPU”' }).click();
  const sheet = page.getByTestId('devices.item.capacity-low.why.sheet');
  await expect(sheet).toBeVisible();
  await expect(sheet.getByRole('heading')).toHaveText('What is short');
  await expect(page.getByTestId('devices.capacity-low.why.cpu')).toHaveText(
    'CPU: load 16 of 8 cores, over the limit 7 – low.',
  );
  await expect(page.getByTestId('devices.capacity-low.why.memory')).toHaveText(
    'Memory: 48 of 64 GiB really free (measured), at least 10 % (6.4 GiB) – not low.',
  );
  await expect(page.getByTestId('devices.capacity-low.why.promised')).toHaveText(
    'Promises: 16 of at most 128 GiB promised to VMs, 48 GiB left for new VMs – not low.',
  );
  expect(await layoutProblems(page)).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(sheet).toHaveCount(0);
});

test('a device that reports its load without its cores has no CPU bar; its (i) gives the load per core', async ({
  page,
  baseURL,
}) => {
  const item = await assigned(page, baseURL!, { free: 6, poolReady: 0, cpuLoadPct: 200, cores: false });
  await expect(item.getByTestId('devices.item.memory')).toHaveText('16 of 64 GiB memory in use');
  await expect(item.getByTestId('devices.item.cpu')).toHaveCount(0);
  await expect(item.getByTestId('devices.item.capacity-low')).toHaveText('Capacity low: CPU');
  await item.getByTestId('devices.item.capacity-low.why').click();
  await expect(page.getByTestId('devices.capacity-low.why.cpu')).toHaveText(
    'CPU: load 200 % per core, over the limit 88 % – low.',
  );
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('devices.item.capacity-low.why.sheet')).toHaveCount(0);
});

test('VMs waiting in the queue of a device with free RAM: an amber badge that names the queue, not the memory', async ({
  page,
  baseURL,
}) => {
  // 8 of 64 GiB free (not short), two VMs of 8 GiB waiting in its queue: they will take it
  const item = await assigned(page, baseURL!, { free: 1, poolReady: 0, cpuLoadPct: 10, queued: 2 });
  await expect(item.getByTestId('devices.item.memory')).toHaveText('56 of 64 GiB memory in use');
  await expect(item.getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'false');
  await expect(item.getByTestId('devices.item.memory.promise')).toHaveText(
    '56 of at most 128 GiB promised to VMs · Queue: 2 VMs with 16 GiB',
  );
  const badge = item.getByTestId('devices.item.capacity-low');
  await expect(badge).toHaveText('VMs waiting for memory');
  await expect(badge).toHaveAttribute('data-tone', 'amber');
  expect(await layoutProblems(page)).toEqual([]);
  await item.getByTestId('devices.item.capacity-low.why').click();
  await expect(page.getByTestId('devices.capacity-low.why.queued')).toHaveText(
    'Queue: 2 VMs wait for 16 GiB; after them less than 10 % (6.4 GiB) is left free – they will take the free memory.',
  );
  await expect(page.getByTestId('devices.capacity-low.why.memory')).toHaveText(
    'Memory: 8 of 64 GiB really free (measured), at least 10 % (6.4 GiB) – not low.',
  );
  await page.keyboard.press('Escape');
});

test('every VM place promised while the RAM is free: an amber badge that says so', async ({ page, baseURL }) => {
  const item = await assigned(page, baseURL!, { free: 6, poolReady: 0, cpuLoadPct: 10, promisedFull: true });
  await expect(item.getByTestId('devices.item.memory')).toHaveAttribute('data-short', 'false');
  await expect(item.getByTestId('devices.item.memory.promise')).toHaveText('128 of at most 128 GiB promised to VMs');
  const badge = item.getByTestId('devices.item.capacity-low');
  await expect(badge).toHaveText('All VM places promised');
  await expect(badge).toHaveAttribute('data-tone', 'amber');
  await item.getByTestId('devices.item.capacity-low.why').click();
  await expect(page.getByTestId('devices.capacity-low.why.promised')).toHaveText(
    'Promises: 128 of at most 128 GiB promised to VMs, 0 GiB left for new VMs, less than 10 % (6.4 GiB) – all VM places promised.',
  );
  await page.keyboard.press('Escape');
});
