// The admin page "Device load" (DEVICE-LOAD, 08-monitoring.md section 6) against the real hub and the device double:
// a task runs on a fresh platform device with a VM, and the page is reached through the admin link of the monitoring
// page (the view `?view=load` of the monitoring route). The device double sends the basic values of a sample only
// (`SAMPLE_DEFAULTS` of scripts/hub_test_metrics.py), so the hub's newest device sample carries no `device_load`: the
// device's row says that no load was measured, never a 0. The categories, the VM rows with their values and the
// "unavailable" of a VM without a fresh sample are covered with the contract's shapes in tests/ui/device-load.test.tsx
// (the hub signs its answers, so a spec cannot change the overview in the browser). The switch RAM | CPU, the
// footnote and the way back run here in the browser under the hub CSP.
import type { Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { seedSamples, seedVm } from '../helpers/monitoring.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';

const row = (page: Page, device: string) => page.locator(`[data-testid="load.device"][data-device="${device}"]`);

test('an admin opens the device load of the device from the monitoring page', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const task = await sendPrompt(page, 'Build the made-up docs');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  const vmId = await seedVm(user.device, main.session_id);
  await seedSamples(user.device, [
    { entity_kind: 'device', entity_id: user.device, cpu_ratio: 5.5 },
    { entity_kind: 'vm', entity_id: vmId, cpu_ratio: 1.2 },
  ]);

  await page.getByTestId('shell.nav.monitoring').click();
  const link = page.getByTestId('monitoring.load.link');
  await expect(link).toHaveText('Device load');
  await link.click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/monitoring\\?view=load$`));
  await expect(page.getByTestId('load.title')).toHaveText('Device load');

  // the device of the task: measured, but without a load from the device double
  const device = row(page, user.device);
  await expect(device.getByTestId('load.device.measured')).toHaveText(/^Measured \d{2}:\d{2}:\d{2}\.\d{3}$/);
  await expect(device.getByTestId('load.device.unavailable')).toHaveText('No load measured on this device.');
  await expect(device.getByTestId('load.bar')).toHaveCount(0);
  await expect(page.getByTestId('load.part')).toHaveCount(0);

  // the switch RAM | CPU, with the arrow keys as well
  const ram = page.getByTestId('load.mode.ram');
  const cpu = page.getByTestId('load.mode.cpu');
  await expect(ram).toHaveAttribute('aria-checked', 'true');
  await cpu.click();
  await expect(cpu).toHaveAttribute('aria-checked', 'true');
  await page.keyboard.press('ArrowRight');
  await expect(ram).toHaveAttribute('aria-checked', 'true');
  await expect(ram).toBeFocused();
  await expect(page.getByTestId('load.footnote')).toContainText('the status inside the VM shows the real headroom');

  await page.getByTestId('load.back').click();
  await expect(page).toHaveURL(new RegExp(`/o/${user.org}/monitoring$`));
  await expect(page.getByTestId('monitoring.title')).toBeVisible();
});
