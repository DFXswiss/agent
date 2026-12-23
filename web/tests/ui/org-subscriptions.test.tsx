// U-WEB-ui-subscriptions (ADR-1892): "My subscriptions" of an active admin of an organization. The section of the
// organization lists exactly its subscriptions that wait for an admin (`owner_requests`) with name, address, need and
// since when, the note of a key whose rotation is due, and per row "Log in now" and "Own mailbox": the login goes to the
// device of the organization's key and names the organization, the picture of the check for humans is shown and the
// admin's click goes to that device naming the organization again; the own mailbox is set and checked under the
// organization's key. A row that does not open has no action; the landing page shows the first rows and "Show all"; a
// failure says so; a plain member, an organization with nothing waiting and a closed page show nothing.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { Sealed } from '../../src/core/crypto/signed';
import { HubError } from '../../src/core/net/signedFetch';
import { OrgSubscriptions, type OrgView } from '../../src/ui/subscriptions/OrgSubscriptions';
import { ORG_MAILBOX, orgDevices, orgWorld } from '../core/credentials/org-hub';
import { A, B, C } from '../core/credentials/sub-hub';
import { TS } from '../core/log/world';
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
  it('lists the waiting ones, logs one in and sends the click into its check to the device of the key', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    mount(t, page(), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    // the hub's set, the longest waiting first; nothing of the measured one
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, A, C]);
    expect(within(row(A)).getByTestId('orgsubs.row.name')).toHaveTextContent('Tessa');
    expect(within(row(A)).getByTestId('orgsubs.row.email')).toHaveTextContent(ORG_MAILBOX.email);
    expect(within(row(A)).getByTestId('orgsubs.row.need')).toHaveAttribute('data-blocker', 'human_check');
    expect(within(row(B)).getByTestId('orgsubs.row.name')).toHaveTextContent(/^subscription$/);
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

  it('leads an admin through the fall-back: own browser, the sign-in link read by the device, the code', async () => {
    // 2026-12-22: the provider keeps refusing the device's browser; the admin signs in in their own browser and needs
    // neither the subscription's mailbox nor its password: the device reads the sign-in mail and shows its link here
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    mount(t, page(), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    await d.verify(0, 1, IMAGE);
    fireEvent.click(await screen.findByTestId('claude.verify.relay'));
    await waitFor(() => expect(d.sent).toHaveLength(2));
    expect(await d.opened(1)).toEqual({ relay: true, owner: t.org });
    const url = 'https://claude.ai/oauth/authorize?login_hint=x';
    await d.respond(0, { step: 'authorize', url, automation: 'failed', reason: 'human_check' });
    expect(await screen.findByTestId('claude.authorize.open')).toHaveAttribute('href', url);
    // nothing is promised before the device announced that it reads the mailbox
    expect(screen.queryByTestId('claude.mail.waiting')).toBeNull();
    await d.respond(0, { step: 'mail', watching: true });
    // until the mail is there: what to do in the own browser, and that the device reads the mailbox
    expect(await screen.findByTestId('claude.mail.waiting')).toHaveTextContent('you need no access to that mailbox');
    const link = 'https://claude.ai/magic-link#token-of-the-mail';
    await d.respond(0, { step: 'mail', link });
    const open = await screen.findByTestId('claude.mail.open');
    expect(open).toHaveAttribute('href', link);
    expect(open).toHaveAttribute('target', '_blank');
    expect(screen.queryByTestId('claude.mail.waiting')).toBeNull();
    fireEvent.change(screen.getByTestId('claude.code'), { target: { value: 'abc#123' } });
    fireEvent.click(screen.getByTestId('claude.code.send'));
    await waitFor(() => expect(d.sent).toHaveLength(3));
    expect(await d.opened(2)).toEqual({ code: 'abc#123', owner: t.org });
    const reads = t.client.of(list(t)).length;
    await d.respond(2, { step: 'done', email: ORG_MAILBOX.email }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
    await waitFor(() => expect(t.client.of(list(t)).length).toBeGreaterThan(reads));
  });

  it('stops promising the mail once the device says its watch ended', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    mount(t, page(), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/oauth/authorize?x=3', automation: 'failed' });
    await d.respond(0, { step: 'mail', watching: true });
    await screen.findByTestId('claude.mail.waiting');
    await d.respond(0, { step: 'mail', watching: false });
    expect(await screen.findByTestId('claude.mail.stopped')).toHaveTextContent('could not read');
    expect(screen.queryByTestId('claude.mail.waiting')).toBeNull();
    expect(screen.getByTestId('claude.code')).toBeEnabled(); // a code from the mailbox can still be pasted
  });

  it('shows the code of a sign-in mail that carries no link', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    mount(t, page(), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    fireEvent.click(within(row(A)).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/oauth/authorize?x=2', automation: 'failed' });
    await d.respond(0, { step: 'mail', watching: true });
    await screen.findByTestId('claude.mail.waiting');
    await d.respond(0, { step: 'mail', code: '123456' });
    expect(await screen.findByTestId('claude.mail.code')).toHaveTextContent('123456');
    expect(screen.queryByTestId('claude.mail.open')).toBeNull();
    expect(screen.queryByTestId('claude.mail.waiting')).toBeNull();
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
    // the search narrows them by name or address, "x of y"; the order "name" orders them by name
    mount(t, page(undefined, { query: 'TESSA', order: 'name' }), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([A]);
    expect(screen.getByTestId('orgsubs.count')).toHaveTextContent(/1\D+3/);
    cleanup();
    mount(t, page(undefined, { query: '', order: 'name' }), '/subscriptions');
    await screen.findAllByTestId('orgsubs.row');
    expect(screen.getAllByTestId('orgsubs.row').map((item) => item.dataset.key)).toEqual([B, C, A]);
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

  it('shows a plain member nothing of it', async () => {
    const { t } = await orgWorld({ member: true });
    mount(t, page(), '/subscriptions');
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('orgsubs')).toBeNull();
    expect(t.client.of(list(t))).toHaveLength(0);
  });
});
