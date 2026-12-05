// The capacity of a device card (06-web.md section 7.3, contracts/changes/DEVICE-CPU.md) against the real hub and the
// device double, on the desktop and both phones: a device whose CPU is over the admission's bound while most of its
// memory is free shows a memory and a CPU bar of one style, one under the other, the CPU bar red; the capacity-low badge
// names the CPU, and its (i) opens the sheet with the rule and the device's numbers. The page keeps the layout,
// touch-target and accessibility checks of every signed-in route, with the sheet open as well. A device that reports
// its load without its cores shows no CPU bar, and its (i) gives the load per core in percent.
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
  await expect(sheet.getByRole('heading')).toHaveText('Why capacity is low');
  await expect(page.getByTestId('devices.capacity-low.why.cpu')).toHaveText(
    'CPU: load 16 of 8 cores, over the limit 7 – low.',
  );
  await expect(page.getByTestId('devices.capacity-low.why.memory')).toHaveText(
    'Memory: 48 of 64 GiB free for new VMs, at least 10 % (6.4 GiB) – not low.',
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
