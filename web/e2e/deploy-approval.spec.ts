// The approval page of a production deploy request end to end against the real hub (ADR-849 section 7) with Chromium's
// virtual authenticators: a person registers a deploy target in the workgroup's settings, a simulated receiving device
// proposes a request through the hub's device API, and the person opens `/deploy/<target>/<request ID>` on a phone-sized
// viewport (360 px wide, nothing scrolls sideways):
// - every line of the request as the device signed it, the full commit and base with the compare `base...commit`;
// - the person signs with the passkey they sign in with, their only one (1 of 2 signatures on the platform, the key
//   shown as signed and never offered again); the page asks for no second key. They choose to create a separate one
//   right there, on a security key, and give the second signature with it (2 of 2); the mailbox holds two signatures
//   of two distinct keys, each sealed to the device and the reader;
// - a newer proposal supersedes the request, a status of the device naming the newer one as deployed refuses it too, a
//   request the mailbox does not hold is refused, and a proposal whose signature is not the device's shows nothing of
//   its text - each with its reason, and no signing is offered.
import { createHash, randomBytes } from 'node:crypto';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator, type VirtualAuthenticator } from './helpers/authenticator.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { b64u, fromB64u, propose, receivingDevice, report } from './helpers/release-gate.ts';
import { PageUser } from './helpers/user.ts';

const REPOSITORY = 'example-org/service';
const TARGET = 'host-a/api/service';
const COMMIT_1 = '1'.repeat(40);
const BASE = '2'.repeat(40);
const COMMIT_2 = '3'.repeat(40);

const at = (ms: number): string => `${new Date(ms).toISOString().slice(0, 19)}Z`;

/** A request text of the gate (`dfx-deploy-approval-v1`) of `commit` on `base`, valid twelve hours from now. */
function approvalText(commit: string, base: string): string {
  const now = Date.now();
  return (
    `dfx-deploy-approval-v1\nrepository ${REPOSITORY}\nenvironment prd\nbranch main\ntarget ${TARGET}\n` +
    `commit ${commit}\nbase ${base}\nrollback no\nartifact source\nissued ${at(now)}\n` +
    `not-after ${at(now + 12 * 3_600_000)}\nnonce ${randomBytes(16).toString('hex')}\n`
  );
}

const requestId = (text: string): string => createHash('sha256').update(text).digest('hex');

test('a person reads a deploy request on a phone and signs it with their sign-in passkey, then with a separate key; superseded, deployed, unknown and forged requests are refused', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(300_000);
  const origin = baseURL!;
  const platform = await addAuthenticator(page);
  const user = await onboard(page, { origin });
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;
  // from here on the app is only navigated inside (a reload signs in again): leave the page and come back to read anew
  const go = async (path: string) => {
    await navigateInApp(page, `/o/${user.org}`);
    await navigateInApp(page, path);
  };

  // the deploy target in the workgroup's settings, with the receiving device's keys as its installer printed them
  const receiver = receivingDevice();
  await go(`/o/${user.org}/w/${wg}/settings`);
  const type = (name: string, value: string) => page.getByTestId(`release.targets.field.${name}`).fill(value);
  await type('label', 'Example service PRD');
  await type('repository', REPOSITORY);
  await type('target', TARGET);
  await type('deviceSig', receiver.line);
  await type('deviceKem', b64u(receiver.kemPublic));
  await page.getByTestId('release.targets.check').click();
  await page.getByTestId('release.targets.store').click();
  await expect(page.getByTestId('release.targets.created_notice')).toBeVisible();
  const target = (await page.getByTestId('release.targets.item').getAttribute('data-target'))!;
  const row = (await api.request('GET', `/v1/deploy-targets/${target}`)) as { target: { reader_kem: string } };
  const reader = fromB64u(row.target.reader_kem);

  // the device proposes the first request
  const first = approvalText(COMMIT_1, BASE);
  await propose(receiver, origin, target, reader, first);

  // phone first: one column at 360 px, nothing wider than the viewport
  await page.setViewportSize({ width: 360, height: 780 });
  const screen = page.getByTestId('deploy.screen');
  const count = page.getByTestId('deploy.count');
  const open = async (id: string) => {
    await go(`/deploy/${target}/${id}`);
    await expect(screen).toHaveAttribute('data-status', 'ready', { timeout: 60_000 });
  };
  await open(requestId(first));
  await expect(page.getByTestId('deploy.warning')).toBeVisible();
  const line = (field: string) => page.locator(`[data-testid="deploy.line"][data-field="${field}"]`);
  await expect(line('repository')).toContainText(REPOSITORY);
  await expect(line('environment')).toContainText('prd');
  await expect(line('branch')).toContainText('main');
  await expect(line('target')).toContainText(TARGET);
  await expect(line('commit')).toContainText(COMMIT_1);
  await expect(line('base')).toContainText(BASE);
  await expect(line('artifact')).toContainText('source');
  for (const field of ['issued', 'not-after', 'nonce']) await expect(line(field)).toHaveCount(1);
  await expect(page.getByTestId('deploy.compare')).toHaveAttribute(
    'href',
    `https://github.com/${REPOSITORY}/compare/${BASE}...${COMMIT_1}`,
  );
  await expect(page.getByTestId('deploy.status.none')).toBeVisible();
  await expect(count).toHaveAttribute('data-count', '0');
  await expect(page.getByTestId('deploy.refused')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);

  // the first signature with the only key, the sign-in passkey: 1 of 2, signed and never offered again
  const keyRow = (credential: string) => page.locator(`[data-testid="deploy.key"][data-credential="${credential}"]`);
  const signWith = (credential: string) =>
    page.locator(`[data-testid="deploy.sign.key"][data-credential="${credential}"]`);
  const listed = async () =>
    (await api.request('GET', '/v1/me/approval-passkeys')) as {
      approval_passkeys: { credential_id: string }[];
      sign_in_passkeys: { credential_id: string }[];
    };
  const before = await listed();
  expect([before.sign_in_passkeys.length, before.approval_passkeys.length]).toEqual([1, 0]);
  const one = before.sign_in_passkeys[0]!.credential_id;
  await expect(page.getByTestId('deploy.key')).toHaveCount(1);
  await expect(page.getByTestId('deploy.keys.setup')).toHaveCount(0);
  await signWith(one).click();
  await expect(count).toHaveAttribute('data-count', '1', { timeout: 30_000 });
  await expect(page.getByTestId('deploy.notice')).toHaveAttribute('data-kind', 'signed');
  await expect(keyRow(one)).toHaveAttribute('data-state', 'signed');
  await expect(page.getByTestId('deploy.sign.key')).toHaveCount(0);
  // the second signature may come from another person: no key is asked for
  await expect(page.getByTestId('deploy.sign.second')).toBeVisible();
  await expect(page.getByTestId('deploy.keys.setup')).toHaveCount(0);

  // the person chooses to give it too, with a separate key they create on a security key
  await page.getByTestId('deploy.keys.details.toggle').click();
  await page.getByTestId('release.keys.further').click();
  // the (i) stands beside the button that creates the key, never over it, also where both are too wide for one line
  const create = (await page.getByTestId('release.keys.create').boundingBox())!;
  const about = (await page.getByTestId('release.keys.create.info').boundingBox())!;
  expect(about.x).toBeGreaterThanOrEqual(create.x + create.width);
  expect(about.y).toBeLessThan(create.y + create.height / 2);
  const roaming: { authenticator?: VirtualAuthenticator } = {};
  await page.route('**/v1/me/approval-passkeys/register/begin', async (route) => {
    roaming.authenticator ??= await addAuthenticator(page, { transport: 'usb', hasPrf: false });
    await route.continue();
  });
  await page.getByTestId('release.keys.create.other').click();
  await expect(page.getByTestId('deploy.key')).toHaveCount(2, { timeout: 30_000 });
  await page.unroute('**/v1/me/approval-passkeys/register/begin');
  // Chromium's virtual environment reaches only the newest of several authenticators: the security key's credential
  // moves into the person's own authenticator, which then holds both
  const moved = await roaming.authenticator!.credentials();
  expect(moved).toHaveLength(1);
  for (const credential of moved) {
    await platform.cdp.send('WebAuthn.addCredential', {
      authenticatorId: platform.id,
      credential: credential as never,
    });
  }
  await roaming.authenticator!.cdp.send('WebAuthn.removeVirtualAuthenticator', {
    authenticatorId: roaming.authenticator!.id,
  });
  // the second signature with the other key: 2 of 2
  const two = (await listed()).approval_passkeys[0]!.credential_id;
  await expect(signWith(one)).toHaveCount(0);
  await signWith(two).click();
  await expect(count).toHaveAttribute('data-count', '2', { timeout: 30_000 });
  await expect(page.getByTestId('deploy.sign.key')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);

  // the mailbox holds two signatures of the request by two distinct keys, each sealed to the device and the reader
  type Listing = { entries: { entry: { header: { kind: string; meta: Record<string, string> }; boxes: object } }[] };
  const listing = await api.request('GET', `/v1/deploy-targets/${target}/entries?after=0&limit=50`);
  const entries = (listing as Listing).entries;
  const signatures = entries.filter((item) => item.entry.header.kind === 'signature');
  expect(signatures).toHaveLength(2);
  expect(signatures.every((item) => item.entry.header.meta.request === requestId(first))).toBe(true);
  expect(new Set(signatures.map((item) => item.entry.header.meta.fingerprint)).size).toBe(2);
  for (const item of signatures) expect(Object.keys(item.entry.boxes).sort()).toEqual(['device', 'reader']);

  // a newer proposal of the device supersedes the first request; the newer one is offered
  await page.setViewportSize({ width: 1280, height: 800 });
  const second = approvalText(COMMIT_2, COMMIT_1);
  await propose(receiver, origin, target, reader, second);
  await open(requestId(first));
  await expect(page.locator('[data-testid="deploy.refusal"][data-kind="superseded"]')).toBeVisible();
  await expect(page.getByTestId('deploy.sign.key')).toHaveCount(0);
  await expect(count).toHaveAttribute('data-count', '2');
  await open(requestId(second));
  await expect(page.getByTestId('deploy.refused')).toHaveCount(0);
  await expect(page.getByTestId('deploy.sign.key')).toHaveCount(2);

  // the device reports the newer request deployed: its status is shown and the request is refused
  const status =
    `dfx-deploy-status-v1\ntarget ${TARGET}\ntime ${at(Date.now())}\ndeployed ${COMMIT_2}\n` +
    `request ${requestId(second)}\napproved ${requestId(second)} ${COMMIT_2} ops=SHA256:x\n`;
  await report(receiver, origin, target, reader, status, requestId(second));
  await open(requestId(second));
  await expect(page.locator('[data-testid="deploy.refusal"][data-kind="deployed"]')).toBeVisible();
  await expect(page.locator('[data-testid="deploy.line"][data-field="deployed commit"]')).toContainText(COMMIT_2);
  await expect(page.locator('[data-testid="deploy.status.result"][data-kind="approved"]')).toBeVisible();
  await expect(page.getByTestId('deploy.sign.key')).toHaveCount(0);

  // a request the mailbox does not hold
  await open('0'.repeat(64));
  await expect(page.locator('[data-testid="deploy.refusal"][data-kind="not_found"]')).toBeVisible();

  // a proposal sent by the device but signed by another key: nothing of its text is shown
  const forged = approvalText(COMMIT_2, COMMIT_1);
  await propose(receiver, origin, target, reader, forged, receivingDevice());
  await open(requestId(forged));
  await expect(page.locator('[data-testid="deploy.refusal"][data-kind="device_signature"]')).toBeVisible();
  await expect(page.getByTestId('deploy.request').getByTestId('deploy.line')).toHaveCount(0);
  await expect(page.getByTestId('deploy.raw')).toHaveCount(0);
  await expect(page.getByTestId('deploy.sign.key')).toHaveCount(0);
});
