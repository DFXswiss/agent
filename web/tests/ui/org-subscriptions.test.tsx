// U-WEB-ui-subscriptions (ADR-1892, ADR-796 section 13): the page `/subscriptions/orgs`, the subscriptions of an
// organization that wait for its active admin. Its rows are exactly the ones the hub names (`owner_requests`) with
// address, name, organization, need and since when, and per row "Log in now" and "Own mailbox": the login goes to the
// device of the organization's key and names the organization, the picture of the check for humans is shown and the
// admin's click goes to that device naming the organization again; the own mailbox is set and checked under the
// organization's key. A row that does not open has no action. The notices above the list: a key whose rotation is due,
// open signature checks, addresses not stored, a failure. The page is one full list with its search, order, count and,
// with several organizations, their filter. The list `/subscriptions/all` holds and reads nothing of it.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import type { Sealed } from '../../src/core/crypto/signed';
import { epochKey, ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { setProfile } from '../../src/core/store/slices/me';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import type { AddressOutcome } from '../../src/core/subscriptions/addresses';
import { KIND } from '../../src/core/credentials/subscriptions';
import { OrgSubscriptionsScreen } from '../../src/ui/screens/subscriptions/OrgSubscriptionsScreen';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { AddressOutcomes, issueLines } from '../../src/ui/subscriptions/AddressOutcomes';
import { D, GONE, ORG_MAILBOX, orgDevices, orgPrograms, orgWorld } from '../core/credentials/org-hub';
import { A, B, body, C } from '../core/credentials/sub-hub';
import { type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { putVerified } from '../core/records/fixtures';
import { sealed } from '../core/github/identity-hub';
import { T0, TS } from '../core/log/world';
import { account as sub, asked, SUMMARY, variant } from '../core/subscriptions/answer';
import { memberKey, missingAddress } from './addresses-world';
import { mount } from './chat-world';
import { device } from './device-requests';

const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };
const PATH = '/subscriptions/orgs';
const PAGES = [
  { path: PATH, element: <OrgSubscriptionsScreen /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
];
/** Opens the page for an unlocked user. */
const open = (t: CredWorld, address = PATH, language: 'en' | 'de' = 'en') => {
  setPhase(t.store, 'unlocked');
  return mount(t, PAGES, address, language);
};
const keys = () => screen.queryAllByTestId('orgsubs.row').map((item) => item.dataset.key);
const row = (key: string) => screen.getAllByTestId('orgsubs.row').find((item) => item.dataset.key === key)!;
const list = (t: { org: string }) => `GET /v1/orgs/${t.org}/subscriptions`;

afterEach(cleanup);

describe('the rows and the notices of an organization (ADR-1892)', () => {
  it('lists the waiting ones, logs one in and sends the click into its check to the device of the key', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    // the hub's set, the longest waiting first; nothing of the measured one
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, A, C]);
    // titled with its address, its own name beside it, its organization below
    expect(within(row(A)).getByTestId('orgsubs.row.name')).toHaveTextContent(ORG_MAILBOX.email);
    expect(within(row(A)).getByTestId('orgsubs.row.detail')).toHaveTextContent('Tessa');
    expect(within(row(A)).getByTestId('orgsubs.row.need')).toHaveAttribute('data-blocker', 'human_check');
    expect(within(row(A)).getByTestId('orgsubs.row.org')).toHaveAttribute('data-org', t.org);
    expect(within(row(B)).getByTestId('orgsubs.row.name')).toHaveTextContent(/^team@example\.com$/);
    expect(within(row(C)).getByTestId('orgsubs.row.name')).toHaveTextContent(`(subscription ${C})`);
    expect(within(row(B)).queryByTestId('orgsubs.row.need')).toBeNull();
    expect(within(row(C)).getByTestId('orgsubs.row.unopened')).toHaveAttribute('data-code', 'decrypt_failed');
    expect(within(row(C)).queryByTestId('orgsubs.row.login')).toBeNull();
    // the rotation in words, the command with the organization's ID only behind its copy control (calm pages C9)
    expect(screen.getByTestId('orgsubs.rotation')).toHaveTextContent('waits for a rotation');
    expect(screen.getByTestId('orgsubs.rotation')).not.toHaveTextContent(t.org);
    const copied: string[] = [];
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: (text: string) => Promise.resolve(void copied.push(text)) },
      configurable: true,
    });
    fireEvent.click(screen.getByTestId('orgsubs.rotation.copy'));
    await waitFor(() => expect(copied).toEqual([`agent-platform subscriptions org-rotate --org ${t.org}`]));
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toEqual({ mode: 'automatic', subscription_id: A, extended: true, owner: t.org });
    expect(d.sent[0]!.posted).toMatchObject({ slot: A, org_id: t.org });
    await d.verify(0, 1, IMAGE);
    const picture = await screen.findByTestId('claude.verify.picture');
    picture.getBoundingClientRect = () => ({ left: 10, top: 20, width: 200, height: 100 }) as DOMRect;
    fireEvent.click(picture, { clientX: 60, clientY: 70, detail: 1 });
    expect(await screen.findByTestId('claude.verify.clicked')).toBeVisible();
    expect(await d.opened(1)).toEqual({ click: { x: 0.25, y: 0.5 }, owner: t.org });
    expect(d.sent[1]!.posted).toMatchObject({ org_id: t.org });
    // the device logged it in: the one that does not open here is named as not compared, and closing that reads the
    // list again
    await d.respond(0, { step: 'done', email: ORG_MAILBOX.email }, true);
    const skipped = within(await screen.findByTestId('sublogin.not-compared')).getAllByRole('listitem');
    expect(skipped.map((item) => item.dataset.code)).toEqual(['decrypt_failed']);
    const reads = t.client.of(list(t)).length;
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
    await waitFor(() => expect(t.client.of(list(t)).length).toBeGreaterThan(reads));
  });

  it.each([
    ['"Close"', 'sublogin.close', false],
    ['"Log in now"', 'orgsubs.row.login', false],
    ['"Own mailbox"', 'orgsubs.row.mailbox', true],
  ])('reads the list once when a finished login whose screen was taken over is left by %s', async (_, way, mailbox) => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id, ['subscription_screen']);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    await d.respond(0, { step: 'needs_human', vnc_available: true });
    fireEvent.click(await screen.findByTestId('browser.takeover.start'));
    await waitFor(() => expect(d.sent).toHaveLength(2));
    const before = t.client.of(list(t)).length;
    await d.respond(0, { step: 'done', email: ORG_MAILBOX.email }, true);
    expect(await screen.findByTestId('claude.done')).toBeVisible();
    // the check of its account reads it once and stays shown: one subscription does not open here
    await screen.findByTestId('sublogin.not-compared');
    const reads = t.client.of(list(t)).length;
    expect(reads).toBe(before + 1);
    fireEvent.click(within(row(A)).getByTestId(way));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
    await waitFor(() => expect(t.client.of(list(t))).toHaveLength(reads + 1));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(t.client.of(list(t))).toHaveLength(reads + 1);
    // the action that took the place of the login stays open, and no further login started
    expect(screen.queryByTestId('submailbox') !== null).toBe(mailbox);
    expect(d.sent).toHaveLength(2);
  });

  it('logs a waiting one of the second provider in, and offers its own mailbox', async () => {
    const world = await orgWorld();
    const { t } = world;
    const { plain, named, shut } = await orgPrograms(world);
    const d = device(t);
    orgDevices(t, t.device.id, ['program_login']);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([A, plain, named, shut]);
    expect(within(row(named)).getByTestId('orgsubs.row.name')).toHaveTextContent('second@example.com');
    expect(within(row(named)).getByTestId('orgsubs.row.mailbox')).toBeVisible();
    expect(within(row(shut)).queryByTestId('orgsubs.row.login')).toBeNull();
    // each names its provider, also the one that does not open here
    const shown = screen.getAllByTestId('orgsubs.row.provider').map((item) => item.textContent);
    expect(shown).toEqual(['Claude', 'ChatGPT', 'ChatGPT', 'ChatGPT']);
    for (const [index, id] of [plain, named].entries()) {
      fireEvent.click(within(row(id)).getByTestId('orgsubs.row.login'));
      await waitFor(() => expect(d.sent).toHaveLength(index + 1));
    }
    expect(await d.opened(0)).toEqual({ kind: 'openai_subscription', owner: t.org });
    expect(d.sent[0]!.posted).not.toHaveProperty('slot');
    expect(await d.opened(1)).toEqual({ kind: 'openai_subscription', owner: t.org, subscription_id: named });
    // the device logged it in: the login closes and the list is read again
    await screen.findByTestId('openai-login.waiting');
    await d.respond(1, { step: 'done' }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
  });

  it('logs one without a mailbox in by hand, and a second click closes it again', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(B)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toEqual({ mode: 'manual', subscription_id: B, extended: true, owner: t.org });
    fireEvent.click(within(row(B)).getByTestId('orgsubs.row.login'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
    fireEvent.click(within(row(B)).getByTestId('orgsubs.row.login'));
    fireEvent.click(await screen.findByTestId('sublogin.close'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });

  it("sets the own mailbox under the organization's key and checks it on the device of the key", async () => {
    const { t, hub } = await orgWorld();
    const d = device(t);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    // the check of A's own mailbox: without a device of the key, it says so
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.mailbox'));
    t.client.on('GET /v1/me/devices', () => ({ devices: [], preferred: null }));
    fireEvent.click(await screen.findByTestId('submailbox.check'));
    expect(await screen.findByTestId('submailbox.failed')).toHaveAttribute('data-code', 'no_device_available');
    orgDevices(t, t.device.id);
    fireEvent.click(screen.getByTestId('submailbox.check'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toEqual({ subscription_id: A, owner: t.org });
    expect(d.sent[0]!.posted).toMatchObject({ org_id: t.org });
    fireEvent.click(screen.getByTestId('submailbox.close'));
    expect(screen.queryByTestId('submailbox')).toBeNull();
    // B's mailbox is set: a new version sealed under the organization's key, the admin its author
    fireEvent.click(within(row(B)).getByTestId('orgsubs.row.mailbox'));
    const fields = await screen.findByTestId('submailbox');
    for (const [name, value] of Object.entries({
      host: ORG_MAILBOX.imap_host,
      user: ORG_MAILBOX.imap_user,
      password: ORG_MAILBOX.imap_password,
      email: ORG_MAILBOX.email,
    }))
      fireEvent.change(within(fields).getByTestId(`submailbox.fields.${name}`), { target: { value } });
    const save = screen.getByTestId('submailbox.save');
    await waitFor(() => expect(save).toBeEnabled());
    const reads = t.client.of(list(t)).length;
    fireEvent.click(save);
    await waitFor(() => expect(hub.puts).toHaveLength(1));
    const header = (hub.puts[0]!.body.record as Sealed).header as Record<string, unknown>;
    expect([hub.puts[0]!.id, header.owner, header.author]).toEqual([B, t.org, t.me.id]);
    await waitFor(() => expect(t.client.of(list(t)).length).toBeGreaterThan(reads));
    expect(screen.queryByTestId('submailbox')).toBeNull();
  });

  it('says on the row that a mailbox write failed after its form was closed, until the next write', async () => {
    const { t, hub } = await orgWorld();
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.mailbox'));
    let release: () => void = () => undefined;
    hub.heldGet.set(A, new Promise<void>((resolve) => (release = resolve)));
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(await screen.findByTestId('submailbox.remove'));
    fireEvent.click(screen.getByTestId('submailbox.close'));
    release();
    const failed = await within(row(A)).findByTestId('orgsubs.row.mailbox.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent(/^The mailbox was not removed: /);
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.mailbox'));
    fireEvent.click(await screen.findByTestId('submailbox.remove'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    expect(screen.queryByTestId('orgsubs.row.mailbox.failed')).toBeNull();
    expect(hub.puts.filter((put) => put.id === A)).toHaveLength(2);
  });

  it('says each of two mailbox writes that failed after their forms were closed', async () => {
    const { t, hub } = await orgWorld();
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    let release: () => void = () => undefined;
    hub.heldGet.set(A, new Promise<void>((resolve) => (release = resolve)));
    hub.failPut = [new HubError('forbidden', 403), new HubError('rate_limited', 429)];
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.mailbox'));
    fireEvent.click(await screen.findByTestId('submailbox.remove'));
    fireEvent.click(screen.getByTestId('submailbox.close'));
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.mailbox'));
    for (const [name, value] of Object.entries({ host: 'imap.example.org', user: 'box', password: 'not-real' }))
      fireEvent.change(await screen.findByTestId(`submailbox.fields.${name}`), { target: { value } });
    fireEvent.change(screen.getByTestId('submailbox.fields.email'), { target: { value: 'box@example.org' } });
    fireEvent.click(screen.getByTestId('submailbox.save'));
    fireEvent.click(screen.getByTestId('submailbox.close'));
    release();
    await waitFor(() => expect(within(row(A)).getAllByTestId('orgsubs.row.mailbox.failed')).toHaveLength(2));
    const [first, second] = within(row(A)).getAllByTestId('orgsubs.row.mailbox.failed');
    expect(first).toHaveAttribute('data-code', 'forbidden');
    expect(first).toHaveTextContent(/^The mailbox was not removed: /);
    expect(second).toHaveAttribute('data-code', 'rate_limited');
    expect(second).toHaveTextContent(/^The mailbox was not saved: /);
  });

  it('says when the list cannot be read, and that nothing waits only then', async () => {
    const failing = await orgWorld();
    failing.t.client.on(list(failing.t), () => {
      throw new HubError('unavailable', 503);
    });
    open(failing.t);
    expect(await screen.findByTestId('orgsubs.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('orgsubs.empty')).toBeNull();
    cleanup();
    const quiet = await orgWorld();
    quiet.t.client.on(list(quiet.t), () => ({
      subscriptions: [],
      rotation_due: false,
      owner_requests: { count: 0, subscriptions: [] },
    }));
    open(quiet.t);
    expect(await screen.findByTestId('orgsubs.empty')).toHaveTextContent(
      'No subscription is waiting for your login or check.',
    );
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
    expect(screen.queryByTestId('orgsubs.rotation')).toBeNull();
    // only the note of a rotation that is due
    cleanup();
    const due = await orgWorld();
    due.t.client.on(list(due.t), () => ({
      subscriptions: [],
      rotation_due: true,
      owner_requests: { count: 0, subscriptions: [] },
    }));
    open(due.t);
    expect(await screen.findByTestId('orgsubs.rotation')).toBeVisible();
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
  });

  it('says how many signature checks are open and lists the waiting one after another read', async () => {
    const { t, answer } = await orgWorld();
    const none = { count: 0, subscriptions: [] };
    let made = false;
    t.client.on(list(t), () => ({
      ...answer,
      rotation_due: false,
      owner_requests: made ? { count: 1, subscriptions: [A] } : none,
      unchecked: made ? none : { count: 2, subscriptions: [A, B] },
    }));
    open(t);
    // the notice stands for the open checks alone; no record without a check is listed as waiting
    expect(await screen.findByTestId('orgsubs.unchecked')).toHaveTextContent('Signature checks still open: 2.');
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
    expect(screen.queryByTestId('orgsubs.empty')).toBeNull();
    made = true;
    fireEvent.click(screen.getByTestId('orgsubs.unchecked.read'));
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([A]);
    expect(screen.queryByTestId('orgsubs.unchecked')).toBeNull();
  });

  it('sets nothing once the page is closed before the list arrives', async () => {
    for (const fails of [false, true]) {
      const { t, answer } = await orgWorld();
      let release: () => void = () => undefined;
      const held = new Promise<void>((resolve) => (release = resolve));
      t.client.on(list(t), async () => {
        await held;
        if (fails) throw new HubError('unavailable', 503);
        return answer;
      });
      open(t);
      await waitFor(() => expect(t.client.of(list(t))).toHaveLength(1));
      cleanup();
      release();
      await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
      expect(screen.queryByTestId('orgsubs')).toBeNull();
    }
  });

  it('reads nothing again when the page is closed before the hub refuses an address write', async () => {
    const { t, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const entry = { id: B, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] };
    t.client.on(list(t), () => ({ ...answer, addresses: [entry] }));
    let refuse: () => void = () => undefined;
    const write = `PUT /v1/subscriptions/${B}/addresses`;
    t.client.on(
      write,
      () => new Promise((_, reject) => (refuse = () => reject(new HubError('version_conflict', 409)))),
    );
    open(t);
    await waitFor(() => expect(t.client.of(write)).toHaveLength(1));
    cleanup();
    refuse();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    expect(t.client.of(list(t))).toHaveLength(1);
  });

  it('reads the list again when the hub refuses an address write of an opened version a login replaced', async () => {
    // Review 1 of #2355: the answer names version 2 of B while its record in the same answer is version 1 (a login
    // stored the new one between the hub's statements); the write names 1, the hub refuses it, and the page reads the
    // organization's list again, whose record of version 2 is then written
    const { t, hub, key, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const entry = { id: B, kind: 'claude_subscription', version: 2, sealed: [], due: [t.org] };
    t.client.on(list(t), () => ({ ...answer, addresses: [entry] }));
    const sent: number[] = [];
    let reads = 0;
    t.client.on(`PUT /v1/subscriptions/${B}/addresses`, async (put) => {
      const { version } = put as { version: number };
      sent.push(version);
      if (version === 2) return { written: 1, unchanged: 0 };
      reads = t.client.of(list(t)).length;
      // the login's version is the one the hub holds now
      const login = { id: B, owner: t.org, kind: 'claude_subscription', body: body(), key, version: 2 };
      hub.rows.set(B, { ...hub.rows.get(B)!, record: await sealed(t, login), version: 2 });
      throw new HubError('version_conflict', 409);
    });
    open(t);
    await waitFor(() => expect(sent).toEqual([1, 2]));
    expect(t.client.of(list(t)).length).toBeGreaterThan(reads);
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, A, C]);
  });

  it('keeps the list when an address write fails before it reaches the hub, and reads nothing again', async () => {
    const { t, answer } = await orgWorld();
    const entry = { id: B, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] };
    t.client.on(list(t), () => ({ ...answer, addresses: [entry] }));
    // a member key that cannot seal (of another length): sealing the address throws, the write is dropped quietly
    const { epoch } = memberKey(t.store, t.org);
    addKeys(t.store, t.org, new Map([[epochKey(ORG, t.org, epoch), Secret.of(new Uint8Array(5))]]));
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    const reads = t.client.of(list(t)).length;
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(t.client.of(`PUT /v1/subscriptions/${B}/addresses`)).toHaveLength(0);
    expect(t.client.of(list(t))).toHaveLength(reads);
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, A, C]);
  });

  it('counts each kind of address not stored for the members with its step, and each row says why', async () => {
    // Review 2 of #2312, finding 5: a refused record never stops the others. Review 2 of #2372 at 4ca9ea6, finding 1:
    // no list of records above the rows (calm pages C3) - one line per kind with the count and the step, and the
    // record's own row names why its address was not stored
    const { t, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const entry = (id: string) => ({ id, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] });
    t.client.on(list(t), () => ({ ...answer, addresses: [entry(A), entry(B), entry(C)] }));
    // A is refused by the hub; C does not open with the organization's key; B is written
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on(`PUT /v1/subscriptions/${B}/addresses`, () => ({ written: 1, unchanged: 0 }));
    open(t);
    const shown = await screen.findByTestId('orgsubs.addresses');
    const lines = within(shown).getAllByTestId('orgsubs.addresses.line');
    expect(lines.map((line) => [line.dataset.kind, line.dataset.code, line.dataset.count])).toEqual([
      ['unreadable', undefined, '1'],
      ['failed', 'forbidden', '1'],
    ]);
    // each with the step that works and no ID: the row names the subscription
    expect(lines[0]).toHaveTextContent('log each subscription whose row says so in again');
    expect(lines[1]).toHaveTextContent('reload the page');
    for (const id of [A, B, C]) expect(shown).not.toHaveTextContent(id);
    // on its own row, where its title already says what it can
    expect(within(row(C)).getByTestId('orgsubs.row.address')).toHaveAttribute('data-status', 'unreadable');
    expect(within(row(C)).getByTestId('orgsubs.row.address')).toHaveTextContent('could not be opened here');
    expect(within(row(A)).getByTestId('orgsubs.row.address')).toHaveAttribute('data-status', 'failed');
    expect(within(row(A)).getByTestId('orgsubs.row.address')).toHaveTextContent('Not stored for the members');
    expect(within(row(B)).queryByTestId('orgsubs.row.address')).toBeNull();
    // the waiting rows keep their actions
    expect(within(row(A)).getByTestId('orgsubs.row.login')).toBeVisible();
    // a page that holds no outcome to show names none
    cleanup();
    const quiet = await orgWorld();
    memberKey(quiet.t.store, quiet.t.org);
    const due = { ...entry(B), due: [quiet.t.org] };
    quiet.t.client.on(list(quiet.t), () => ({ ...quiet.answer, addresses: [due] }));
    quiet.t.client.on(`PUT /v1/subscriptions/${B}/addresses`, () => ({ written: 1, unchanged: 0 }));
    open(quiet.t);
    await waitFor(() => expect(quiet.t.client.of(`PUT /v1/subscriptions/${B}/addresses`)).toHaveLength(1));
    expect(screen.queryByTestId('orgsubs.addresses')).toBeNull();
    expect(screen.queryByTestId('orgsubs.row.address')).toBeNull();
  });

  it('gives a record that waits for nothing a row of its own for its address, without actions', async () => {
    // Review 2 of #2372 at 4ca9ea6, finding 1: every outcome stands on its record's row - one the hub does not name as
    // waiting gets a row after the waiting ones, titled by the address its opened record names, or saying that it did
    // not open
    const { t, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const entry = (id: string) => ({ id, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org] });
    t.client.on(list(t), () => ({
      ...answer,
      owner_requests: { count: 1, subscriptions: [B] },
      addresses: [entry(A), entry(B), entry(C)],
    }));
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on(`PUT /v1/subscriptions/${B}/addresses`, () => ({ written: 1, unchanged: 0 }));
    open(t);
    await waitFor(() =>
      expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, C, A]),
    );
    expect(within(row(A)).getByTestId('orgsubs.row.name')).toHaveTextContent(ORG_MAILBOX.email);
    expect(within(row(A)).getByTestId('orgsubs.row.address')).toHaveAttribute('data-status', 'failed');
    expect(within(row(A)).queryByTestId('orgsubs.row.login')).toBeNull();
    expect(within(row(A)).queryByTestId('orgsubs.row.mailbox')).toBeNull();
    expect(within(row(C)).getByTestId('orgsubs.row.unopened')).toHaveAttribute('data-code', 'unverifiable');
    expect(within(row(C)).getByTestId('orgsubs.row.address')).toHaveAttribute('data-status', 'unreadable');
    expect(within(row(B)).getByTestId('orgsubs.row.login')).toBeVisible();
  });

  it('names the provider of a row listed only for its address by the kind the hub names, and guesses none', async () => {
    const { t, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const other = '0190f000-0000-7000-8000-0000000000c6';
    const entry = (id: string, kind: string) => ({ id, kind, version: 1, sealed: [], due: [t.org] });
    t.client.on(list(t), () => ({
      ...answer,
      owner_requests: { count: 1, subscriptions: [B] },
      // none of the three opens here: `C` is sealed under another key, the answer carries no record of the others
      addresses: [entry(C, KIND), entry(GONE, 'openai_subscription'), entry(other, 'further_subscription')],
    }));
    open(t);
    await waitFor(() => expect(keys()).toEqual([B, C, GONE, other]));
    const provider = (key: string) => within(row(key)).getByTestId('orgsubs.row.provider');
    expect(provider(B)).toHaveTextContent('Claude');
    expect(provider(C)).toHaveTextContent('Claude');
    expect(provider(GONE)).toHaveTextContent('ChatGPT');
    expect(provider(other)).toHaveTextContent('Provider not reported');
  });

  it('names no provider for a waiting one whose provider this version does not know, unless its record opens', async () => {
    const { t, answer } = await orgWorld();
    const further = (item: { id: string }) => ({ ...item, provider: 'further' });
    t.client.on(list(t), () => ({ ...answer, subscriptions: answer.subscriptions.map(further) }));
    open(t);
    await waitFor(() => expect(keys()).toEqual([B, A, C]));
    // `C` does not open here; the signed kind of the others names their provider
    const shown = screen.getAllByTestId('orgsubs.row.provider').map((item) => item.textContent);
    expect(shown).toEqual(['Claude', 'Claude', 'Provider not reported']);
    expect(within(row(C)).queryByTestId('orgsubs.row.login')).toBeNull();
  });

  it('keeps the summary at ten lines at most, the further reasons of the hub counted on the last', () => {
    const codes = Array.from({ length: 12 }, (_, index) => `code_${index}`);
    const outcomes: AddressOutcome[] = [
      ...codes.map((code, index) => ({ id: `r${index}`, status: 'failed' as const, code })),
      { id: 'r20', status: 'unreadable' },
      { id: 'r21', status: 'written' },
      { id: 'r22', status: 'stale' },
      { id: 'r23', status: 'failed', code: 'code_0' },
    ];
    const lines = issueLines(outcomes);
    expect(lines).toHaveLength(10);
    expect(lines[0]).toEqual({ kind: 'unreadable', code: null, count: 1 });
    expect(lines[1]).toEqual({ kind: 'failed', code: 'code_0', count: 2 });
    // the eight reasons that fit, then one line for the four beyond them
    expect(lines[9]).toEqual({ kind: 'failed', code: null, count: 4 });
    expect(issueLines(outcomes.slice(12, 15))).toEqual([{ kind: 'unreadable', code: null, count: 1 }]);
  });

  it('says that the hub refused further ones for other reasons on the last line', async () => {
    const { t } = await orgWorld();
    const outcomes = Array.from({ length: 11 }, (_, index) => ({
      id: `r${index}`,
      status: 'failed' as const,
      code: `code_${index}`,
    }));
    mount(t, [{ path: '/', element: <AddressOutcomes outcomes={outcomes} testId="written" /> }], '/');
    const lines = await screen.findAllByTestId('written.line');
    expect(lines).toHaveLength(10);
    expect(lines[9]).toHaveAttribute('data-count', '2');
    expect(lines[9]).not.toHaveAttribute('data-code');
    expect(lines[9]).toHaveTextContent('other reasons');
  });

  it('names a record unwritable in one organization and refused in another once on its row', async () => {
    // Review 1 of #2372 at d9b0e76: one record with two outcomes is counted on both lines and named once on its row,
    // never with a duplicate key
    const { t, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const elsewhere = '0190f000-0000-7000-8000-0000000000e9';
    const entry = { id: A, kind: 'claude_subscription', version: 1, sealed: [], due: [t.org, elsewhere] };
    t.client.on(list(t), () => ({ ...answer, addresses: [entry] }));
    t.client.on(`PUT /v1/subscriptions/${A}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      open(t);
      const shown = await screen.findByTestId('orgsubs.addresses');
      const lines = within(shown).getAllByTestId('orgsubs.addresses.line');
      expect(lines.map((line) => [line.dataset.kind, line.dataset.count])).toEqual([
        ['unwritable', '1'],
        ['failed', '1'],
      ]);
      // one note on its row with both sentences
      const note = within(row(A)).getByTestId('orgsubs.row.address');
      expect(note).toHaveAttribute('data-status', 'unwritable failed');
      expect(note).toHaveTextContent('whose key is not in this browser yet');
      expect(note).toHaveTextContent('Not stored for the members:');
      const warned = errors.mock.calls.map((call) => call.map(String).join(' '));
      expect(warned.filter((text) => text.includes('same key'))).toEqual([]);
    } finally {
      errors.mockRestore();
    }
  });

  it('tells a plain member that it is for admins, and reads nothing', async () => {
    const { t } = await orgWorld({ member: true });
    open(t);
    expect(await screen.findByTestId('orgsubs.not-admin')).toBeVisible();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
    expect(t.client.of(list(t))).toHaveLength(0);
  });
});

describe('the page as a full list (ADR-796 section 13)', () => {
  const SECOND_ORG = '0190f000-0000-7000-8000-0000000000e7';
  const THIRD_ORG = '0190f000-0000-7000-8000-0000000000e8';
  const count = () => screen.getByTestId('orgsubs.count');

  it('is one list with its title, the way back, its count, its search and its order', async () => {
    const { t } = await orgWorld();
    const { router } = open(t);
    await waitFor(() => expect(keys()).toEqual([B, A, C]));
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    expect(document.querySelectorAll('[data-list]')).toHaveLength(1);
    expect(screen.getByTestId('orgsubs.title')).toHaveTextContent('Organization subscriptions that need action');
    expect(screen.getByTestId('orgsubs.back')).toHaveAttribute('href', '/subscriptions');
    expect(count()).toHaveTextContent(/^3 entries$/);
    // one organization: no filter of it
    expect(screen.queryByTestId('calm.filter.select')).toBeNull();
    // the search finds the name an admin gave and the address, in the state of the page only
    const search = screen.getByTestId('calm.filter.search');
    fireEvent.change(search, { target: { value: 'TESSA' } });
    await waitFor(() => expect(keys()).toEqual([A]));
    expect(count()).toHaveTextContent(/^1 of 3 entries$/);
    fireEvent.change(search, { target: { value: 'team@' } });
    await waitFor(() => expect(keys()).toEqual([B]));
    expect(router.state.location.search + router.state.location.hash).toBe('');
    fireEvent.change(search, { target: { value: '' } });
    // by the title: the one that did not open by its sentence, "Address …", then "team@…" and "tessa@…"
    fireEvent.change(screen.getByTestId('orgsubs.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(keys()).toEqual([C, B, A]));
    expect(router.state.location.search).toBe('?sort=name');
  });

  it('filters by the organization when the user is an admin of several', async () => {
    const { t, answer } = await orgWorld();
    setProfile(t.store, {
      orgs: [
        { org_id: t.org, role: 'admin', private: true, default_wg: t.wg },
        { org_id: SECOND_ORG, role: 'admin', private: false, default_wg: t.wg },
      ],
    });
    setLog(t.store, SECOND_ORG, t.world.log!);
    // the second one's: `D`, whose record is not of that organization, so it does not open here
    t.client.on(`GET /v1/orgs/${SECOND_ORG}/subscriptions`, () => ({
      ...answer,
      rotation_due: false,
      owner_requests: { count: 1, subscriptions: [D] },
    }));
    const { router } = open(t);
    await waitFor(() => expect([...keys()].sort()).toEqual([A, B, C, D]));
    // each by its name once its profile is read
    act(() => {
      putVerified(t, 'org.profile', {}, { name: 'Acme' }, SECOND_ORG);
    });
    const options = within(screen.getByTestId('calm.filter.select')).getAllByRole('option');
    expect(options.find((option) => (option as HTMLOptionElement).value === SECOND_ORG)).toHaveTextContent('Acme');
    fireEvent.change(screen.getByTestId('calm.filter.select'), { target: { value: SECOND_ORG } });
    await waitFor(() => expect(keys()).toEqual([D]));
    expect(count()).toHaveTextContent(/^1 of 4 entries$/);
    expect(router.state.location.search).toBe(`?org=${SECOND_ORG}`);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(keys()).toHaveLength(4));
  });

  it.each([
    ['two others', 'en', [THIRD_ORG], 'Organization: Not available', [A, B, C, D]],
    ['one other', 'en', [], 'Organization: Not available', [A, B, C]],
    ['one other, in German', 'de', [], 'Organisation: Nicht verfügbar', [A, B, C]],
  ] as const)(
    'keeps the chosen organization while the right to it is lost, without rows and with "Reset": %s remain',
    async (_, language, others, label, all) => {
      const { t, answer } = await orgWorld();
      const admin = (...orgs: readonly string[]) =>
        setProfile(t.store, {
          orgs: orgs.map((org_id) => ({ org_id, role: 'admin', private: org_id === t.org, default_wg: t.wg })),
        });
      for (const org of [SECOND_ORG, THIRD_ORG]) {
        setLog(t.store, org, t.world.log!);
        t.client.on(`GET /v1/orgs/${org}/subscriptions`, () => ({
          ...answer,
          rotation_due: false,
          owner_requests: { count: 1, subscriptions: [D] },
        }));
      }
      admin(t.org, SECOND_ORG, ...others);
      const { router } = open(t, `${PATH}?org=${SECOND_ORG}`, language);
      await waitFor(() => expect(keys()).toEqual([D]));
      act(() => admin(t.org, ...others));
      const chip = () => screen.getByTestId('calm.filter.chip');
      await waitFor(() => expect(chip()).toHaveTextContent(label));
      // neither the ID in the open nor the entries of the ones that remain
      expect(screen.getByTestId('orgsubs').textContent).not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}-/);
      await waitFor(() => expect(count()).toHaveAttribute('data-count', '0'));
      expect(keys()).toEqual([]);
      expect(screen.getByTestId('orgsubs.none')).toBeVisible();
      expect(screen.getByTestId('calm.filter.select')).toHaveValue(SECOND_ORG);
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      await waitFor(() => expect([...keys()].sort()).toEqual(all));
      expect(router.state.location.search).toBe('');
      expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    },
  );

  it('says that it loads until every organization is read, never that nothing waits', async () => {
    const { t, answer } = await orgWorld();
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    t.client.on(list(t), async () => {
      await held;
      return { ...answer, rotation_due: false, owner_requests: { count: 0, subscriptions: [] } };
    });
    open(t, PATH, 'de');
    expect(await screen.findByTestId('orgsubs.loading')).toBeVisible();
    expect(screen.queryByTestId('orgsubs.empty')).toBeNull();
    await act(async () => release());
    expect(await screen.findByTestId('orgsubs.empty')).toBeVisible();
    expect(screen.getByTestId('orgsubs.title')).toHaveTextContent('Organisations-Abos mit Handlungsbedarf');
  });

  it('sends a locked user to the sign-in and back', async () => {
    const { t } = await orgWorld();
    setPhase(t.store, 'locked');
    const { router } = mount(t, PAGES, `${PATH}?sort=name`);
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsubscriptions%2Forgs%3Fsort%3Dname');
    expect(t.client.of(list(t))).toHaveLength(0);
  });
});

describe('the list of the subscriptions beside it', () => {
  const NOW = T0 + 10 * 60_000;
  const OWN = '0190f000-0000-7000-8000-0000000009a1';

  beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
  afterEach(() => vi.useRealTimers());

  it('is one list without the rows, the notices and the read of the organizations', async () => {
    const world = await orgWorld();
    const { t } = world;
    const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: 'Mine', use: { pool: true, orgs: [] } }, { id: OWN }); // prettier-ignore
    world.hub.rows.set(OWN, { primary: false, record, version: 1, reading: null });
    const need = { cause: 'token_expired', blocker: 'manual', since: TS };
    const via = { pool: false, orgs: [t.org] };
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [
        { id: OWN, owner_id: t.me.id, primary: false, version: 1, epoch: 1, created_at: TS, updated_at: TS, reading: null, need }, // prettier-ignore
      ],
      shared: [{ id: A, owner_id: t.org, via, reading: null, address: missingAddress('admins') }],
    }));
    t.client.on(SUMMARY, () => asked(NOW, [OWN], variant(NOW, [sub(OWN), sub(A, { source: 'shared' })])));
    for (const address of ['/subscriptions/all', '/subscriptions/all?waiting=1']) {
      open(t, address);
      await waitFor(() => expect(screen.getAllByTestId('subscriptions.account').length).toBeGreaterThan(0));
      const shown = screen.getAllByTestId('subscriptions.account').map((node) => node.dataset.key);
      // the shared one is a row of the list like every other; what its admin does with it stands on its own page
      expect(shown).toEqual(address.endsWith('?waiting=1') ? [OWN] : [OWN, A]);
      expect(document.querySelectorAll('[data-list]')).toHaveLength(1);
      expect(keys()).toEqual([]);
      expect(screen.queryByTestId('orgsubs.rotation')).toBeNull();
      expect(screen.queryByTestId('subscriptions.sections')).toBeNull();
      // an outside link to the waiting ones lands here: the admin finds the way to those of the organizations
      expect(screen.getByTestId('subscriptions.orgs.link')).toHaveAttribute('href', PATH);
      cleanup();
    }
    expect(t.client.of(list(t))).toHaveLength(0);
  });
});
