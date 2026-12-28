// Platform overview of devices and VMs (06-web.md section 7.6) against the real hub: the route and the category
// "Platform" of the main navigation (ADR-765) exist only for platform admins (the verified platform log grants `operator` or `inviter`); the hub refuses everybody else.
// An admin sees every device of the platform – also those of orgs the admin is not a member of, which other specs of
// the suite enroll in parallel – as one row each on the landing page, and on the page of a device its VMs in groups
// (calm pages, ADR-796); names of foreign orgs never appear, and no ID either: what the thing is, in words.
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';
import { appendPlatform } from './helpers/platform.ts';
import { PageUser } from './helpers/user.ts';

/** Opens `path` with a reload (the identity is locked again and unlocks with the passkey). */
async function visit(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`${path}$`));
}

/** The category "Platform" of the main navigation (ADR-765). The navigation is rendered on every width (hidden below
 *  `md`, where "More" lists the same item), so its count holds on the phone projects too. */
const platformEntry = (page: Page) => page.getByTestId('shell.nav.platform');

test('a platform admin sees every device and its VMs, nobody else does', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL!, name: 'Ada Lovelace' });
  const user = await PageUser.open(page, ada.recoveryCode);
  // without a platform role: no category "Platform" (ADR-765), the route is not available, the hub refuses
  await expect(page.getByTestId('shell.settings')).toBeVisible();
  await expect(platformEntry(page)).toHaveCount(0);
  await visit(page, '/platform/fleet');
  await expect(page.getByTestId('platform-fleet.forbidden')).toBeVisible();
  await expect(user.request('GET', '/v1/platform/fleet')).rejects.toThrow(/403/);

  // the operator grants `operator`; the next sign-in verifies it from the platform log
  await appendPlatform(baseURL!, [{ type: 'role_grant', subject: user.userId, role: 'operator' }]);
  await visit(page, '/platform/fleet');
  await expect(page.getByTestId('platform-fleet.screen')).toBeVisible();
  await expect(platformEntry(page)).toHaveCount(1);
  await expect(platformEntry(page)).toHaveAttribute('href', '/platform/fleet');
  // the landing page: the tiles and the card table of the devices (or its one sentence that there is none); live once
  // the hub answers current - an answer it is still building is no failure, and one it marks outdated (another spec
  // read the overview a while ago) is read again after 1 s
  await expect(page.getByTestId('platform-fleet.live')).toBeVisible();
  await expect(page.getByTestId('platform-fleet.tiles').or(page.getByTestId('platform-fleet.error'))).toBeVisible();
  await expect(page.getByTestId('platform-fleet.error')).toHaveCount(0);
  const fleet = (await user.request('GET', '/v1/platform/fleet')) as {
    devices: { device_id: string; org_ids: string[] }[];
    vms: { vm_id: string; device_id: string }[];
    orgs: { org_id: string; private: boolean }[];
  };
  // the hub sends IDs and values only, never a name
  expect(JSON.stringify(fleet)).not.toMatch(/"(name|label|title)"/);
  // other specs enroll and remove devices in parallel: the list or the empty note, whichever the read found
  await expect(page.getByTestId('platform-fleet.devices')).toBeVisible();
  const shown = page.getByTestId('platform-fleet.device');
  if ((await shown.count()) > 0) {
    // no ID on the landing page: a device is named or said in words, its ID behind the copy control
    await expect(page.getByTestId('platform-fleet.screen')).not.toContainText(
      /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/,
    );
    // exactly one state per device, the hub's, with its free capacity or a dash beside it
    await expect(shown.first().getByTestId('platform-fleet.device.status.label')).toHaveCount(1);
    await expect(shown.first().getByTestId('platform-fleet.device.status.label')).toHaveText(
      /^(Offline|Paused|Restricted|Online)$/,
    );
    await expect(shown.first().getByTestId('platform-fleet.device.load-use')).toHaveCount(1);
    // the VMs of a device are on its page: the seven groups of `GROUPS` (the test VMs of #1836 among them), each closed
    // unless it needs attention
    await shown.first().getByTestId('platform-fleet.device.link').click();
    await expect(page).toHaveURL(/\/platform\/fleet\/[0-9a-f-]{36}$/);
    await expect(page.getByTestId('platform-fleet.device.screen')).toBeVisible();
    // other specs remove devices in parallel: the device, or the note that the overview no longer holds it
    await expect(
      page.getByTestId('platform-fleet.device').or(page.getByTestId('platform-fleet.device.gone')),
    ).toBeVisible();
    if ((await page.getByTestId('platform-fleet.device').count()) > 0) {
      await expect(page.getByTestId('platform-fleet.group')).toHaveCount(7);
      const foreign = fleet.orgs.find((item) => item.org_id !== ada.org);
      const label = page.locator(`[data-testid="platform-fleet.org"][data-org="${foreign?.org_id ?? ''}"]`).first();
      if (foreign !== undefined && (await label.count()) > 0) {
        await expect(label).toHaveAttribute('data-kind', /^(private|team|private-of)$/);
      }
    }
    await page.getByTestId('platform-fleet.back').click();
    await expect(page).toHaveURL(/\/platform\/fleet$/);
  }
  // every device has its full list with search and filters
  await visit(page, '/platform/fleet/all');
  await expect(page.getByTestId('platform-fleet.all')).toBeVisible();
  await expect(page.getByRole('searchbox', { name: 'Search devices' })).toBeVisible();
});
