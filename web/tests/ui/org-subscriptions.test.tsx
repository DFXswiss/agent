// U-WEB-ui-subscriptions (ADR-1892, ADR-796 section 13): the page `/subscriptions/orgs`, the subscriptions of an
// organization that wait for its active admin. Its rows are exactly the ones the hub names (`owner_requests`) with
// address, name, organization, need and since when, and per row "Log in now" and "Own mailbox": the login goes to the
// device of the organization's key and names the organization, the picture of the check for humans is shown and the
// admin's click goes to that device naming the organization again; the own mailbox is set and checked under the
// organization's key. A row that does not open has no action. The notices above the list: a key whose rotation is due,
// open signature checks, a failure; a visit stores no address (ADR-1892 section 6e). The page is one full list with its search, order, count and,
// with several organizations, their filter. The list `/subscriptions/all` holds and reads nothing of it.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Sealed } from '../../src/core/crypto/signed';
import { HubError } from '../../src/core/net/signedFetch';
import { setIdentity, setProfile } from '../../src/core/store/slices/me';
import { setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/credentials/subscriptions';
import { OrgSubscriptionsScreen } from '../../src/ui/screens/subscriptions/OrgSubscriptionsScreen';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { FORMS_ADDRESS, FORMS_SECRETS, MAILBOX_FORMS } from '../core/credentials/mailbox-forms';
import { programBody } from '../core/credentials/manage-hub';
import { D, ORG_MAILBOX, orgDevices, orgPrograms, orgWorld } from '../core/credentials/org-hub';
import { A, B, body, C } from '../core/credentials/sub-hub';
import { type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { putVerified } from '../core/records/fixtures';
import { sealed } from '../core/github/identity-hub';
import { T0, TS } from '../core/log/world';
import { account as sub, asked, SUMMARY, variant } from '../core/subscriptions/answer';
import { memberKey, ownedEntry, sealedAddress } from './addresses-world';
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
  it('says of a waiting one without a reading why its measurement failed, with the age of the attempt', async () => {
    const { t, answer } = await orgWorld();
    const failure = { cause: 'unreachable', at: TS };
    const subscriptions = (answer.subscriptions as { id: string }[]).map((item) =>
      item.id === A ? { ...item, reading: null, failure } : item,
    );
    t.client.on(list(t), () => ({ ...answer, subscriptions }));
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    expect(within(row(A)).getByTestId('orgsubs.row.failure')).toHaveTextContent(
      /^Measurement failed: the provider did not answer; the next round reads it\. · /,
    );
    expect(within(row(B)).queryByTestId('orgsubs.row.failure')).toBeNull();
    expect(within(row(C)).queryByTestId('orgsubs.row.failure')).toBeNull();
  });

  it('says beside an earlier reading that the newest measurement failed', async () => {
    const { t, answer } = await orgWorld();
    const reading = { fetched_at: '2026-01-01T00:00:00.000Z', device_id: null, unreadable: false, windows: [] };
    const subscriptions = (answer.subscriptions as { id: string }[]).map((item) =>
      item.id === A
        ? { ...item, reading, failure: { cause: 'provider_error', at: TS } }
        : item.id === B
          ? { ...item, reading }
          : item,
    );
    t.client.on(list(t), () => ({ ...answer, subscriptions }));
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    expect(within(row(A)).getByTestId('orgsubs.row.failure')).toHaveTextContent(
      /^Measurement failed: the provider answered with an error; the next round reads it\. · /,
    );
    expect(within(row(B)).queryByTestId('orgsubs.row.failure')).toBeNull();
  });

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
    // the cause beside what stops the platform, as the owner's own list says it
    expect(within(row(A)).getByTestId('orgsubs.row.need')).toHaveTextContent(
      /^the login has ended · the provider asks for a check for humans$/,
    );
    expect(within(row(A)).getByTestId('orgsubs.row.org')).toHaveAttribute('data-org', t.org);
    expect(within(row(B)).getByTestId('orgsubs.row.name')).toHaveTextContent(/^team@example\.com$/);
    expect(within(row(C)).getByTestId('orgsubs.row.name')).toHaveTextContent(new RegExp(`^${C}$`));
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

  it('keeps a finished login whose screen was taken over until it is closed, also with nothing left to say', async () => {
    const { t, hub } = await orgWorld();
    // every record of the organization opens here, and none is of the same account
    hub.rows.delete(C);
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
    // the check of its account is over and found nothing: its note goes, the login stays with how the connection ended
    await waitFor(() => expect(t.client.of(list(t))).toHaveLength(before + 1));
    await waitFor(() => expect(screen.queryByTestId('sublogin.checking')).toBeNull());
    expect(screen.queryByTestId('sublogin.not-compared')).toBeNull();
    expect(screen.getByTestId('claude.done')).toBeVisible();
    await d.respond(1, { step: 'done', reason: 'ended' }, true);
    expect(await screen.findByTestId('browser.takeover.ended')).toBeVisible();
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
    await waitFor(() => expect(t.client.of(list(t))).toHaveLength(before + 2));
  });

  it('logs a waiting one of the second provider in, and offers its own mailbox', async () => {
    const world = await orgWorld();
    const { t } = world;
    const { plain, named, shut } = await orgPrograms(world);
    const d = device(t);
    orgDevices(t, t.device.id, ['program_login', 'program_parallel']);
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
    expect(await d.opened(1)).toEqual({
      kind: 'openai_subscription',
      owner: t.org,
      subscription_id: named,
      mode: 'manual',
      extended: true,
    });
    // the device logged it in: the login closes and the list is read again
    await screen.findByTestId('openai-login.waiting');
    await d.respond(1, { step: 'done' }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
  });

  // where the record does not open, the plain login keeps nothing of the primary record, also not a mailbox the list on
  // the screen does not name yet
  it('logs a primary one of the second provider in by its ID after a mailbox save without an answer', async () => {
    const world = await orgWorld();
    const { t } = world;
    const { plain } = await orgPrograms(world);
    const d = device(t);
    orgDevices(t, t.device.id, ['program_login', 'program_parallel']);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    const request = t.client.request.bind(t.client);
    t.client.request = async (...sent: Parameters<typeof request>) => {
      if (sent[1].endsWith(`/subscriptions/${plain}`)) throw new HubError('unavailable', 0);
      return request(...sent);
    };
    fireEvent.click(within(row(plain)).getByTestId('orgsubs.row.mailbox'));
    for (const [name, value] of Object.entries({ host: 'imap.example.org', user: 'box', password: 'not-real' }))
      fireEvent.change(await screen.findByTestId(`submailbox.fields.${name}`), { target: { value } });
    fireEvent.change(screen.getByTestId('submailbox.fields.email'), { target: { value: 'box@example.org' } });
    fireEvent.click(screen.getByTestId('submailbox.save'));
    expect(await screen.findByTestId('submailbox.failed')).toHaveAttribute('data-code', 'unavailable');
    // the connection is back: the login reads the stored record before it goes to a device
    t.client.request = request;
    fireEvent.click(within(row(plain)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toMatchObject({ kind: 'openai_subscription', owner: t.org, subscription_id: plain });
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

  it.each(
    [
      { kind: 'claude_subscription', login: body, base: {}, waiting: 'claude.waiting' },
      {
        kind: 'openai_subscription',
        login: programBody,
        base: { kind: 'openai_subscription' },
        waiting: 'openai-login.waiting',
      },
    ].flatMap((one) => MAILBOX_FORMS.map((held) => ({ ...one, ...held }))),
  )('logs a $kind in from its own mailbox with $form only when a device can sign in to it', async (one) => {
    const { kind, login, base, waiting, mailbox, signsIn } = one;
    const { t, hub, key } = await orgWorld();
    const content = login({ email: 'team@example.com', mailbox });
    const record = await sealed(t, { id: A, owner: t.org, kind, body: content, key });
    hub.rows.set(A, { ...hub.rows.get(A)!, record });
    const d = device(t);
    orgDevices(t, t.device.id, ['program_login', 'program_parallel']);
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.login'));
    await screen.findByTestId(waiting);
    // by hand it names the subscription too, so its record keeps the mailbox
    const mode = signsIn ? 'automatic' : 'manual';
    expect(await d.opened(0)).toEqual({ ...base, mode, subscription_id: A, extended: true, owner: t.org });
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.mailbox'));
    // its address is shown and it can be removed either way
    expect(await screen.findByTestId('submailbox.current')).toHaveTextContent(FORMS_ADDRESS);
    expect(screen.getByTestId('submailbox.remove')).toBeEnabled();
    expect(screen.queryByTestId('submailbox.check') !== null).toBe(signsIn);
    expect(document.body.innerHTML).not.toMatch(FORMS_SECRETS);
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

  it('writes no address on a visit: whatever is due, the list is read once and nothing is said', async () => {
    // ADR-1892 section 6e: the address is stored with the record; what a new key epoch leaves due, the device that
    // measures the subscription stores
    const { t, key, answer } = await orgWorld();
    memberKey(t.store, t.org);
    const due = async (id: string) => ({
      ...(await ownedEntry(t.org, key, id, 'team@example.com')),
      due: [t.org],
      owner_due: true,
    });
    const entries = [await due(A), await due(B), await due(C)];
    t.client.on(list(t), () => ({ ...answer, addresses: entries }));
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(t.client.calls.filter((call) => call.method === 'PUT')).toEqual([]);
    expect(t.client.of(list(t))).toHaveLength(1);
    expect(keys()).toEqual([B, A, C]);
  });

  it('does not list a record without an address for which the hub holds none', async () => {
    const { t, hub, key, answer } = await orgWorld();
    const before = { id: B, owner: t.org, kind: 'claude_subscription', body: body({ email: null }), key };
    hub.rows.set(B, { ...hub.rows.get(B)!, record: await sealed(t, before) });
    t.client.on(list(t), () => ({ ...answer, addresses: [] }));
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    expect(keys()).toEqual([A, C]);
    expect(document.body).not.toHaveTextContent(B);
  });

  it('titles a record whose body names no address by the one stored for the organization', async () => {
    const { t, hub, key, answer } = await orgWorld();
    const before = { id: B, owner: t.org, kind: 'claude_subscription', body: body({ email: null }), key };
    hub.rows.set(B, { ...hub.rows.get(B)!, record: await sealed(t, before) });
    const entries = [await ownedEntry(t.org, key, B, 'stored@example.com')];
    t.client.on(list(t), () => ({ ...answer, addresses: entries }));
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    expect(within(row(B)).getByTestId('orgsubs.row.name').textContent).toBe('stored@example.com');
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

  it('tells a plain member that it is for admins, and reads nothing', async () => {
    const { t } = await orgWorld({ member: true });
    open(t);
    expect(await screen.findByTestId('orgsubs.not-admin')).toBeVisible();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
    expect(t.client.of(list(t))).toHaveLength(0);
  });
});

describe('a read that fails while a mailbox is saved', () => {
  const OTHER_ORG = '0190f000-0000-7000-8000-0000000000e7';
  const PROVIDERS = [{ provider: 'first' }, { provider: 'second' }] as const;

  /** The mailbox form of a row of `provider` with a typed draft whose save got no answer, as the connection was gone for
   *  the read after it too. `connection.fails` is how the list and the record fail, null: they answer. */
  async function lost(provider: 'first' | 'second') {
    const world = await orgWorld();
    const { t, hub } = world;
    const key = provider === 'first' ? A : (await orgPrograms(world)).named;
    const request = t.client.request.bind(t.client);
    if (provider === 'second') {
      // the record by itself, as the list holds it
      const { records } = (await request('GET', `/v1/orgs/${t.org}/subscriptions`)) as {
        records: readonly { readonly id: string; readonly record: Sealed }[];
      };
      const { record } = records.find(({ id }) => id === key)!;
      hub.rows.set(key, { primary: false, record, version: 1, reading: null, owner: t.org });
    }
    const connection = { fails: null as HubError | null };
    t.client.request = async (...sent: Parameters<typeof request>) => {
      const [, target] = sent;
      const read = new RegExp(`/orgs/${t.org}/subscriptions(\\?|$)`).test(target);
      if (connection.fails !== null && (read || target.endsWith(`/subscriptions/${key}`))) throw connection.fails;
      return request(...sent);
    };
    open(t);
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(key)).getByTestId('orgsubs.row.mailbox'));
    const typed = { host: 'imap.example.org', user: 'box', password: 'not-real', email: 'box@example.org' };
    for (const [name, value] of Object.entries(typed))
      fireEvent.change(await screen.findByTestId(`submailbox.fields.${name}`), { target: { value } });
    connection.fails = new HubError('unavailable', 0);
    fireEvent.click(screen.getByTestId('submailbox.save'));
    expect(await screen.findByTestId('orgsubs.failed')).toHaveAttribute('data-code', 'unavailable');
    const kept = () => {
      expect(within(row(key)).getByTestId('submailbox.failed')).toHaveAttribute('data-code', 'unavailable');
      for (const [name, value] of Object.entries(typed))
        expect(within(row(key)).getByTestId(`submailbox.fields.${name}`)).toHaveValue(value);
    };
    return { ...world, key, connection, kept };
  }

  it.each(PROVIDERS)('keeps the row, the draft and the message; a second try stores it ($provider)', async (one) => {
    const { hub, key, connection, kept } = await lost(one.provider);
    await waitFor(kept);
    // what is said of the organization as a whole stays too
    expect(screen.getByTestId('orgsubs.rotation')).toBeVisible();
    connection.fails = null;
    fireEvent.click(screen.getByTestId('submailbox.save'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    expect(hub.puts.map((put) => put.id)).toEqual([key]);
    await waitFor(() => expect(screen.queryByTestId('orgsubs.failed')).toBeNull());
    expect(keys()).toContain(key);
  });

  it.each(PROVIDERS)('keeps them over "Read again", whether it fails or not ($provider)', async (one) => {
    const { t, connection, kept } = await lost(one.provider);
    await waitFor(kept);
    connection.fails = new HubError('internal', 500);
    fireEvent.click(screen.getByTestId('orgsubs.failed.read'));
    await waitFor(() => expect(screen.getByTestId('orgsubs.failed')).toHaveAttribute('data-code', 'internal'));
    kept();
    connection.fails = null;
    const reads = t.client.of(list(t)).length;
    fireEvent.click(screen.getByTestId('orgsubs.failed.read'));
    await waitFor(() => expect(screen.queryByTestId('orgsubs.failed')).toBeNull());
    expect(t.client.of(list(t))).toHaveLength(reads + 1);
    kept();
  });

  it.each(PROVIDERS)('keeps nothing once the hub refuses the read; no form opens later ($provider)', async (one) => {
    const { key, connection, kept } = await lost(one.provider);
    await waitFor(kept);
    connection.fails = new HubError('forbidden', 403);
    fireEvent.click(screen.getByTestId('orgsubs.failed.read'));
    await waitFor(() => expect(screen.getByTestId('orgsubs.failed')).toHaveAttribute('data-code', 'forbidden'));
    expect(keys()).toEqual([]);
    expect(screen.queryByTestId('orgsubs.rotation')).toBeNull();
    connection.fails = null;
    fireEvent.click(screen.getByTestId('orgsubs.failed.read'));
    await waitFor(() => expect(keys()).toContain(key));
    expect(screen.queryByTestId('submailbox')).toBeNull();
  });

  it.each(PROVIDERS)('keeps nothing of an organization whose right was lost ($provider)', async (one) => {
    const { t, answer, key, kept } = await lost(one.provider);
    await waitFor(kept);
    setLog(t.store, OTHER_ORG, t.world.log!);
    t.client.on(`GET /v1/orgs/${OTHER_ORG}/subscriptions`, () => ({
      ...answer,
      rotation_due: false,
      owner_requests: { count: 1, subscriptions: [D] },
    }));
    const admin = (...orgs: readonly string[]) =>
      act(() =>
        setProfile(t.store, {
          orgs: orgs.map((org_id) => ({ org_id, role: 'admin', private: org_id === t.org, default_wg: t.wg })),
        }),
      );
    admin(t.org, OTHER_ORG);
    await waitFor(() => expect(keys()).toContain(D));
    expect(keys()).toContain(key);
    admin(OTHER_ORG);
    await waitFor(() => expect(keys()).toEqual([D]));
    // the right comes back while the read still fails: nothing of before is shown
    admin(t.org, OTHER_ORG);
    expect(await screen.findByTestId('orgsubs.failed')).toHaveAttribute('data-org', t.org);
    expect(keys()).toEqual([D]);
  });

  it.each(PROVIDERS)('keeps nothing once the identity changed ($provider)', async (one) => {
    const { t, kept } = await lost(one.provider);
    await waitFor(kept);
    const other = (await orgWorld()).t.me.identity;
    act(() => setIdentity(t.store, other));
    expect(keys()).toEqual([]);
    expect(await screen.findByTestId('orgsubs.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(keys()).toEqual([]);
    expect(screen.queryByTestId('submailbox')).toBeNull();
  });

  it.each(PROVIDERS.flatMap((one) => (['before', 'after'] as const).map((arrives) => ({ ...one, arrives }))))(
    'takes no answer for a former identity that arrives right $arrives the change ($provider)',
    async ({ provider, arrives }) => {
      const world = await orgWorld();
      const { t } = world;
      if (provider === 'second') await orgPrograms(world);
      const other = (await orgWorld()).t.me.identity;
      const request = t.client.request.bind(t.client);
      let release: () => void = () => undefined;
      const held = new Promise<void>((resolve) => (release = resolve));
      let reads = 0;
      t.client.request = async (...sent: Parameters<typeof request>) => {
        if (!new RegExp(`/orgs/${t.org}/subscriptions(\\?|$)`).test(sent[1])) return request(...sent);
        reads += 1;
        // the read of the new identity gets no answer here
        await (reads === 1 ? held : new Promise<never>(() => undefined));
        return request(...sent);
      };
      open(t);
      await waitFor(() => expect(reads).toBe(1));
      const wait = () => new Promise((resolve) => setTimeout(resolve, 30));
      await act(async () => {
        if (arrives === 'after') setIdentity(t.store, other);
        release();
        await wait();
        if (arrives === 'before') setIdentity(t.store, other);
      });
      await act(wait);
      expect(reads).toBe(2);
      expect(keys()).toEqual([]);
      expect(screen.queryByTestId('orgsubs.failed')).toBeNull();
      expect(screen.getByTestId('orgsubs.loading')).toBeVisible();
    },
  );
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
    // by the title: the one that did not open by its record ID, then "team@…" and "tessa@…"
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
    const address = await sealedAddress(t.store, t.org, A, 'team@example.com');
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [
        { id: OWN, owner_id: t.me.id, primary: false, version: 1, epoch: 1, created_at: TS, updated_at: TS, reading: null, need }, // prettier-ignore
      ],
      shared: [{ id: A, owner_id: t.org, via, reading: null, address }],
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
