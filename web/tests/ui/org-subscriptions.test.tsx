// U-WEB-ui-subscriptions (ADR-1892): "My subscriptions" of an active admin of an organization. The section of the
// organization lists exactly its subscriptions that wait for an admin (`owner_requests`) with name, address, need and
// since when, the note of a key whose rotation is due, and per row "Log in now" and "Own mailbox": the login goes to the
// device of the organization's key and names the organization, the picture of the check for humans is shown and the
// admin's click goes to that device naming the organization again; the own mailbox is set and checked under the
// organization's key. A row that does not open has no action; the landing page shows the first rows and "Show all"; a
// failure says so; a plain member, an organization with nothing waiting and a closed page show nothing.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import type { Sealed } from '../../src/core/crypto/signed';
import { epochKey, ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { addKeys } from '../../src/core/store/slices/orgs';
import type { AddressOutcome } from '../../src/core/subscriptions/addresses';
import { issueLines } from '../../src/ui/subscriptions/AddressOutcomes';
import { OrgSubscriptions, type OrgView } from '../../src/ui/subscriptions/OrgSubscriptions';
import { ORG_MAILBOX, orgDevices, orgPrograms, orgWorld } from '../core/credentials/org-hub';
import { A, B, body, C } from '../core/credentials/sub-hub';
import { sealed } from '../core/github/identity-hub';
import { TS } from '../core/log/world';
import { memberKey } from './addresses-world';
import { mount } from './chat-world';
import { device } from './device-requests';

const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };
/** The landing page (`limit` rows, its default without one) or, with `view`, the full list of the waiting ones. */
const page = (limit?: number, view?: OrgView) => [
  {
    path: '/subscriptions',
    element: (
      <OrgSubscriptions
        now={Date.parse(TS)}
        {...(limit !== undefined && { limit })}
        {...(view !== undefined && { view })}
      />
    ),
  },
];
const ALL: OrgView = { query: '', order: 'least-free' };
const row = (key: string) => screen.getAllByTestId('orgsubs.row').find((item) => item.dataset.key === key)!;
const list = (t: { org: string }) => `GET /v1/orgs/${t.org}/subscriptions`;

afterEach(cleanup);

describe('the subscriptions of an organization on My subscriptions (ADR-1892)', () => {
  it('says of a waiting one without a reading why its measurement failed, with the age of the attempt', async () => {
    const { t, answer } = await orgWorld();
    const failure = { cause: 'unreachable', at: TS };
    const subscriptions = (answer.subscriptions as { id: string }[]).map((item) =>
      item.id === A ? { ...item, reading: null, failure } : item,
    );
    t.client.on(list(t), () => ({ ...answer, subscriptions }));
    mount(t, page(), '/subscriptions');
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
    mount(t, page(), '/subscriptions');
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
    mount(t, page(), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    // the hub's set, the longest waiting first; nothing of the measured one
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, A, C]);
    // titled with its address, its own name beside it (owner order of 2026-12-23)
    expect(within(row(A)).getByTestId('orgsubs.row.name')).toHaveTextContent(ORG_MAILBOX.email);
    expect(within(row(A)).getByTestId('orgsubs.row.detail')).toHaveTextContent('Tessa');
    expect(within(row(A)).getByTestId('orgsubs.row.need')).toHaveAttribute('data-blocker', 'human_check');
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
    expect(screen.queryByTestId('orgsubs.show-all')).toBeNull();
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
    // the device logged it in: the login closes and the list is read again
    const reads = t.client.of(list(t)).length;
    await d.respond(0, { step: 'done', email: ORG_MAILBOX.email }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
    await waitFor(() => expect(t.client.of(list(t)).length).toBeGreaterThan(reads));
  });

  it('logs a waiting one of the second program in, which has no mailbox of its own', async () => {
    const world = await orgWorld();
    const { t } = world;
    const { plain, named, shut } = await orgPrograms(world);
    const d = device(t);
    orgDevices(t, t.device.id, ['program_login']);
    mount(t, page(), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([A, plain, named, shut]);
    expect(within(row(named)).getByTestId('orgsubs.row.name')).toHaveTextContent('second@example.com');
    expect(within(row(named)).queryByTestId('orgsubs.row.mailbox')).toBeNull();
    expect(within(row(shut)).queryByTestId('orgsubs.row.login')).toBeNull();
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
    await waitFor(() => expect(screen.queryByTestId('orgprogram')).toBeNull());
  });

  it('logs one without a mailbox in by hand, and a second click closes it again', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    mount(t, page(), '/subscriptions');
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
    mount(t, page(), '/subscriptions');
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

  it('shows the first rows on the landing page with the way to all of them', async () => {
    const { t } = await orgWorld();
    mount(t, page(1), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B]);
    const all = screen.getByTestId('orgsubs.show-all');
    expect(all).toHaveTextContent('3');
    expect(all).toHaveAttribute('href', '/subscriptions/all?waiting=1');
  });

  it('lists every waiting one on the full list with the search, the order and the count of the page', async () => {
    const { t } = await orgWorld();
    mount(t, page(undefined, ALL), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    // every one in the windowed list, the longest waiting first, counted
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, A, C]);
    expect(screen.getByTestId(`orgsubs.list.${t.org}`)).toBeVisible();
    expect(screen.getByTestId('orgsubs.count')).toHaveTextContent('3');
    expect(screen.queryByTestId('orgsubs.show-all')).toBeNull();
    cleanup();
    // the search narrows them by name or address, "x of y"; the order "name" by the address, one without an address first
    mount(t, page(undefined, { query: 'TESSA', order: 'name' }), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([A]);
    expect(screen.getByTestId('orgsubs.count')).toHaveTextContent(/1\D+3/);
    cleanup();
    mount(t, page(undefined, { query: '', order: 'name' }), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([C, B, A]);
    cleanup();
    mount(t, page(undefined, { query: 'nobody', order: 'least-free' }), '/subscriptions');
    expect(await screen.findByTestId('orgsubs.none')).toBeVisible();
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
  });

  it('counts one waiting subscription as one entry', async () => {
    const { t, answer } = await orgWorld();
    t.client.on(list(t), () => ({ ...answer, owner_requests: { count: 1, subscriptions: [A] } }));
    mount(t, page(undefined, ALL), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getByTestId('orgsubs.count')).toHaveTextContent(/^1\D/);
  });

  it('says when the list cannot be read, and shows nothing when nothing waits', async () => {
    const failing = await orgWorld();
    failing.t.client.on(list(failing.t), () => {
      throw new HubError('unavailable', 503);
    });
    mount(failing.t, page(undefined, ALL), '/subscriptions');
    expect(await screen.findByTestId('orgsubs.failed')).toHaveAttribute('data-code', 'unavailable');
    cleanup();
    const quiet = await orgWorld();
    quiet.t.client.on(list(quiet.t), () => ({
      subscriptions: [],
      rotation_due: false,
      owner_requests: { count: 0, subscriptions: [] },
    }));
    mount(quiet.t, page(undefined, ALL), '/subscriptions');
    await waitFor(() => expect(quiet.t.client.of(list(quiet.t))).toHaveLength(1));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    expect(screen.queryByTestId('orgsubs.org')).toBeNull();
    // only the note of a rotation that is due
    cleanup();
    const due = await orgWorld();
    due.t.client.on(list(due.t), () => ({
      subscriptions: [],
      rotation_due: true,
      owner_requests: { count: 0, subscriptions: [] },
    }));
    mount(due.t, page(undefined, ALL), '/subscriptions');
    expect(await screen.findByTestId('orgsubs.rotation')).toBeVisible();
    expect(screen.queryByTestId('orgsubs.list')).toBeNull();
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
    mount(t, page(undefined, ALL), '/subscriptions');
    // the section stands for the open checks alone; no record without a check is listed as waiting
    expect(await screen.findByTestId('orgsubs.unchecked')).toHaveTextContent('Signature checks still open: 2.');
    expect(screen.queryByTestId('orgsubs.row')).toBeNull();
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
      mount(t, page(undefined, ALL), '/subscriptions');
      await waitFor(() => expect(t.client.of(list(t))).toHaveLength(1));
      cleanup();
      release();
      await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
      expect(screen.queryByTestId('orgsubs.org')).toBeNull();
    }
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
    mount(t, page(), '/subscriptions');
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
    mount(t, page(), '/subscriptions');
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
    mount(t, page(), '/subscriptions');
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
    mount(quiet.t, page(), '/subscriptions');
    await waitFor(() => expect(quiet.t.client.of(`PUT /v1/subscriptions/${B}/addresses`)).toHaveLength(1));
    expect(screen.queryByTestId('orgsubs.addresses')).toBeNull();
    expect(screen.queryByTestId('orgsubs.row.address')).toBeNull();
  });

  it('gives a record that waits for nothing a row of its own for its address, without actions', async () => {
    // Review 2 of #2372 at 4ca9ea6, finding 1: every outcome stands on its record's row - one the hub does not name as
    // waiting gets a row after the waiting ones, titled by the address its opened record names, or saying that it did
    // not open; on the landing page and on the full list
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
    for (const [shape, total] of [
      [page(), null],
      [page(undefined, ALL), '3'],
    ] as const) {
      mount(t, shape, '/subscriptions');
      await waitFor(() =>
        expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, C, A]),
      );
      expect(screen.getByTestId('orgsubs.org')).toHaveAttribute('data-total', '3');
      if (total !== null) expect(screen.getByTestId('orgsubs.count')).toHaveTextContent(total);
      expect(within(row(A)).getByTestId('orgsubs.row.name')).toHaveTextContent(ORG_MAILBOX.email);
      expect(within(row(A)).getByTestId('orgsubs.row.address')).toHaveAttribute('data-status', 'failed');
      expect(within(row(A)).queryByTestId('orgsubs.row.login')).toBeNull();
      expect(within(row(A)).queryByTestId('orgsubs.row.mailbox')).toBeNull();
      expect(within(row(C)).getByTestId('orgsubs.row.unopened')).toHaveAttribute('data-code', 'unverifiable');
      expect(within(row(C)).getByTestId('orgsubs.row.address')).toHaveAttribute('data-status', 'unreadable');
      expect(within(row(B)).getByTestId('orgsubs.row.login')).toBeVisible();
      cleanup();
    }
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
      mount(t, page(), '/subscriptions');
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

  it('shows a plain member nothing of it', async () => {
    const { t } = await orgWorld({ member: true });
    mount(t, page(), '/subscriptions');
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('orgsubs')).toBeNull();
    expect(t.client.of(list(t))).toHaveLength(0);
  });
});
