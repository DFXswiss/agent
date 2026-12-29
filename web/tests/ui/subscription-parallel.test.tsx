// The dialogs of subscriptions logged in side by side (KOR-73, ADR-100) in jsdom, with a device that announced
// `subscriptions.parallel`: adding one with its own mailbox, a new account and organizations (nothing is written before
// the login, which carries `extended`, the account, the mailbox and its slot; its use follows the login), the
// check for humans (picture, click, relay, the reason of the fallback), adding several at once with progress per
// subscription, and the own mailbox on the card (set, check, remove) – and that no mailbox password reaches the DOM.
// Adding runs for both agent programs (`PROGRAMS`; the owner's order of 2026-12-27: they log in alike).
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { MAX_BATCH, type Program, PROGRAMS } from '../../src/core/credentials/subscriptions';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { providerName } from '../../src/core/subscriptions/subscriptions';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { FORMS_ADDRESS, FORMS_SECRETS, MAILBOX_FORMS } from '../core/credentials/mailbox-forms';
import { A, body, reading, type SubHub, world } from '../core/credentials/sub-hub';
import { adminPrivateTexts, configured } from './admin-private';
import { mount } from './chat-world';
import { BOTH, device, features, PARALLEL } from './device-requests';
import { infoTexts } from './explained';

const PASSWORD = 'mailbox-password-of-a-test';
const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };
const MAILBOX = {
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: 'sub@example.com',
  imap_password: PASSWORD,
  email: 'sub@example.com',
};

async function page(options: { seed?: (hub: SubHub) => Promise<void>; locale?: 'en' | 'de' } = {}) {
  const { t, hub } = await world();
  await options.seed?.(hub);
  features(t, PARALLEL);
  const d = device(t);
  mount(t, [{ path: '/s', element: <SubscriptionManager /> }], '/s', options.locale);
  return { t, hub, d };
}

/** The page of a hub with both programs, its form for `program` open (`form`: `subadd` or `subbatch`). */
async function formOf(program: Program, form: 'subadd' | 'subbatch') {
  const found = await page();
  features(found.t, BOTH);
  const config = { models: {}, defaults: {}, features: { multi_agent: true } } as unknown as PlatformConfig;
  act(() => setConfig(found.t.store, config));
  fireEvent.click(await screen.findByTestId(form === 'subadd' ? 'submanage.add' : 'submanage.add-several'));
  const choices = form === 'subadd' ? [form] : ['subbatch.entry.0', 'subbatch.entry.1'];
  for (const id of choices) fireEvent.click(screen.getByTestId(`${id}.program.${program}`));
  return found;
}

/** What tells the programs apart on the page: the test IDs, the request's own fields, an address of the provider. */
const OF = {
  claude: {
    id: 'claude',
    open: 'claude.authorize.open',
    base: {},
    url: 'https://claude.ai/oauth/authorize?x=1',
  },
  openai: {
    id: 'openai-login',
    open: 'openai-login.open',
    base: { kind: 'openai_subscription' },
    url: 'https://auth.example.com/device',
  },
} as const;
/** What the device stores with the login, for both programs: the record and the account's own address. */
const stores = (hub: SubHub, program: Program, id: string, content: Record<string, unknown>) =>
  program === 'claude'
    ? hub.add(id, body(content))
    : hub.add(id, { token: 'program-token-not-real', ...content }, { kind: 'openai_subscription' });

const type = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });

function fillMailbox(prefix: string) {
  type(`${prefix}.host`, MAILBOX.imap_host);
  type(`${prefix}.user`, MAILBOX.imap_user);
  type(`${prefix}.password`, PASSWORD);
  type(`${prefix}.email`, MAILBOX.email);
}

/** A row of the batch, logged in by link and code: its name alone. */
const row = (index: number, name: string) => type(`subbatch.entry.${index}.name`, name);

/** The ID of the new subscription the login `index` names. */
const opensNew = async (d: ReturnType<typeof device>, index: number) =>
  (await d.opened(index)).subscription_id as string;

const noPassword = () => expect(document.body.innerHTML).not.toContain(PASSWORD);

describe.each(PROGRAMS)('adding one subscription on a parallel device (%s)', (program) => {
  const { id: ui, base, url } = OF[program];

  it('logs in automatically with a new account, writes nothing and lets the owner do the human check', async () => {
    const { t, hub, d } = await formOf(program, 'subadd');
    const fields = await screen.findByTestId('subadd.mailbox');
    // the group keeps its own name; who reads what is entered stands on the page, the rest behind the (i)
    expect(fields).toHaveAccessibleName("This subscription's own mailbox (optional)");
    expect(screen.getByTestId('subadd.mailbox.access')).toHaveTextContent(/The device reads .* never shown again\.$/);
    expect(infoTexts('subadd.mailbox.info')).toEqual([
      expect.stringMatching(
        /^With its own mailbox the platform logs the subscription in by itself.* Without one you log in with link/,
      ),
    ]);
    type('subadd.name', 'Team 3');
    fillMailbox('subadd.mailbox');
    type('subadd.mailbox.port', 'x');
    expect(screen.getByTestId('subadd.start')).toBeDisabled();
    type('subadd.mailbox.port', '993');
    expect(fields).toBeVisible();
    fireEvent.click(screen.getByTestId('subadd.automatic'));
    fireEvent.click(screen.getByTestId('subadd.account.on'));
    type('subadd.account.name', 'Ada Example');
    type('subadd.account.birth', '1990-04-01');
    const terms = screen.getByTestId('subadd.account.consent.terms') as HTMLInputElement;
    expect(terms.checked).toBe(false);
    fireEvent.click(terms);
    fireEvent.click(screen.getByTestId('subadd.account.consent.marketing'));
    fireEvent.click(screen.getByTestId('subadd.account.consent.marketing'));
    fireEvent.click(screen.getByTestId(`subadd.orgs.${t.org}`));
    fireEvent.click(screen.getByTestId(`subadd.orgs.${t.org}`));
    fireEvent.click(screen.getByTestId(`subadd.orgs.${t.org}`));
    type('subadd.email', 'alias@example.com');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId(`${ui}.waiting`);
    const id = await opensNew(d, 0);
    expect(hub.puts).toHaveLength(0);
    expect(d.sent[0]!.posted.slot).toBe(id);
    expect(await d.opened(0)).toEqual({
      ...base,
      mode: 'automatic',
      subscription_id: id,
      extended: true,
      name: 'Team 3',
      email: 'alias@example.com',
      account: { name: 'Ada Example', birth_date: '1990-04-01', consents: ['terms'] },
      mailbox: MAILBOX,
    });
    await d.respond(0, { step: 'progress', stage: 'registered' });
    expect(await screen.findByTestId(`${ui}.progress`)).toHaveAttribute('data-stage', 'registered');
    // the stored response names the frame only: until the relayed picture of that frame is there, the check waits
    await d.verify(0, 1, null);
    expect(await screen.findByTestId('claude.verify.loading')).toBeVisible();
    expect(screen.queryByTestId('claude.verify.picture')).toBeNull();
    await d.verify(0, 1, IMAGE);
    const picture = await screen.findByTestId('claude.verify.picture');
    expect(screen.queryByTestId('claude.verify.loading')).toBeNull();
    picture.getBoundingClientRect = () => ({ left: 10, top: 20, width: 200, height: 100 }) as DOMRect;
    fireEvent.click(picture, { clientX: 60, clientY: 70 }); // a key press (detail 0) sends nothing
    expect(screen.queryByTestId('claude.verify.clicked')).toBeNull();
    fireEvent.click(picture, { clientX: 60, clientY: 70, detail: 1 });
    expect(await screen.findByTestId('claude.verify.clicked')).toBeVisible();
    expect(await d.opened(1)).toEqual({ click: { x: 0.25, y: 0.5 } });
    expect(d.sent[1]!.posted.slot).toBeUndefined();
    await d.verify(0, 2, IMAGE);
    await waitFor(() => expect(screen.getByTestId('claude.verify')).toHaveAttribute('data-frame', '2'));
    expect(screen.queryByTestId('claude.verify.clicked')).toBeNull();
    // a picture without a size yet: the click goes to the middle
    const next = screen.getByTestId('claude.verify.picture');
    next.getBoundingClientRect = () => ({ left: 0, top: 0, width: 0, height: 0 }) as DOMRect;
    fireEvent.click(next, { detail: 1 });
    await waitFor(() => expect(d.sent).toHaveLength(3));
    expect(await d.opened(2)).toEqual({ click: { x: 0.5, y: 0.5 } });
    fireEvent.click(screen.getByTestId('claude.verify.relay'));
    await waitFor(() => expect(d.sent).toHaveLength(4));
    expect(await d.opened(3)).toEqual({ relay: true });
    await d.respond(0, {
      step: 'authorize',
      url,
      automation: 'failed',
      reason: 'human_check',
    });
    expect(await screen.findByTestId(`${ui}.automation-reason`)).toHaveAttribute('data-reason', 'human_check');
    expect(screen.getByTestId(`${ui}.automation-failed`)).toBeVisible();
    expect(screen.getByTestId(OF[program].open)).toHaveAttribute('href', url);
    noPassword();
    // done: the subscription gets its use
    await stores(hub, program, id, { name: 'Team 3', email: 'account@example.com', mailbox: MAILBOX });
    await d.respond(0, { step: 'done', email: 'account@example.com' }, true);
    const use = { pool: false, orgs: [t.org] };
    await waitFor(async () => expect(await hub.opened(id)).toMatchObject({ name: 'Team 3', mailbox: MAILBOX, use }));
    await waitFor(() => expect(screen.queryByTestId('subadd.complete')).toBeNull());
  });

  it('offers the screen of the waiting check for humans, and says why the connection ended', async () => {
    const { t, d } = await page();
    features(t, [...PARALLEL, 'vnc']);
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    expect(await d.opened(0)).toMatchObject({ mode: 'automatic', extended: true, vnc: true });
    // a person is needed: the button stands there before the first picture, and beside it
    await d.respond(0, { step: 'needs_human', vnc_available: true });
    expect(await screen.findByTestId('claude.verify.loading')).toBeVisible();
    expect(screen.getByTestId('browser.takeover.start')).toHaveTextContent('Take over the screen');
    await d.verify(0, 1, IMAGE);
    await screen.findByTestId('claude.verify.picture');
    fireEvent.click(screen.getByTestId('browser.takeover.start'));
    await waitFor(() => expect(d.sent).toHaveLength(2));
    const login = d.sent[0]!.id;
    expect(await d.opened(1)).toEqual({ kind: 'login', id: login });
    expect(d.sent[1]!.posted.slot).toBe(login);
    t.client.on(`POST /v1/vnc/${d.sent[1]!.id}/passes`, () => {
      throw new HubError('rate_limited', 429); // no link is followed here: the viewer is `browser-takeover.test.tsx`'s
    });
    await d.respond(1, { step: 'vnc', key: `${'A'.repeat(42)}A`, password: 'Ab3dEf7h', idle_seconds: 120 });
    expect(await screen.findByTestId('browser.takeover.password')).toHaveTextContent('Ab3dEf7h');
    // the check passed: the login goes on, and the reason stays when the picture is gone
    await d.respond(0, { step: 'progress', stage: 'verified' });
    await d.respond(1, { step: 'done', reason: 'ended' }, true);
    expect(await screen.findByTestId('browser.takeover.ended')).toHaveTextContent(
      'Connection ended: the login no longer needs the screen.',
    );
    // the two requests are read apart from each other
    await waitFor(() => expect(screen.queryByTestId('claude.verify')).toBeNull());
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull();
    expect(screen.getByTestId('browser.takeover.ended')).toBeVisible();
    noPassword();
  });

  it('keeps a finished login whose screen was taken over until the person closes it', async () => {
    const { t, d } = await page();
    const lists = () => t.client.of('GET /v1/me/subscriptions').length;
    features(t, [...PARALLEL, 'vnc']);
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'needs_human', vnc_available: true });
    fireEvent.click(await screen.findByTestId('browser.takeover.start'));
    await waitFor(() => expect(d.sent).toHaveLength(2));
    const before = lists();
    // the login is done first, the end of the connection is answered only after it
    await d.respond(0, { step: 'done', email: 'sub@example.com' }, true);
    expect(await screen.findByTestId('claude.done')).toBeVisible();
    await d.respond(1, { step: 'done', reason: 'ended' }, true);
    expect(await screen.findByTestId('browser.takeover.ended')).toHaveTextContent(
      'Connection ended: the login no longer needs the screen.',
    );
    expect(lists()).toBe(before);
    fireEvent.click(screen.getByTestId('sublogin.close'));
    await waitFor(() => expect(lists()).toBe(before + 1));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });

  it('closes a finished login by itself when its screen was only offered', async () => {
    const { t, d } = await page();
    features(t, [...PARALLEL, 'vnc']);
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'needs_human', vnc_available: true });
    await screen.findByTestId('browser.takeover.start');
    await d.respond(0, { step: 'done', email: 'sub@example.com' }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
  });

  it('names each reason of an ended connection and offers the screen again while the check waits', async () => {
    const { t, d } = await page();
    features(t, [...PARALLEL, 'vnc']);
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'needs_human', vnc_available: true });
    fireEvent.click(await screen.findByTestId('browser.takeover.start'));
    // the login has its own text for the first reason and shares the second one with a session's browser
    for (const [request, reason, text] of [
      [1, 'unreachable', "Connection ended: the login's device could not reach the platform."],
      [2, 'idle', 'Connection ended: there was no input for too long.'],
    ] as const) {
      await waitFor(() => expect(d.sent).toHaveLength(request + 1));
      await d.respond(request, { step: 'done', reason }, true);
      const ended = await screen.findByTestId('browser.takeover.ended');
      expect(ended).toHaveAttribute('data-reason', reason);
      expect(ended).toHaveTextContent(text);
      const again = screen.getByTestId('browser.takeover.start');
      expect(again).toHaveTextContent('Take over the screen again');
      fireEvent.click(again);
      expect(screen.queryByTestId('browser.takeover.ended')).toBeNull();
    }
    await waitFor(() => expect(d.sent).toHaveLength(4));
  });

  it('keeps the picture with clicks alone where the device offers no screen', async () => {
    const { t, d } = await page();
    features(t, [...PARALLEL, 'vnc']);
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'needs_human', vnc_available: false });
    await d.verify(0, 1, IMAGE);
    expect(await screen.findByTestId('claude.verify.picture')).toBeVisible();
    expect(screen.queryByTestId('browser.takeover')).toBeNull();
  });

  it('reports a click or a relay that could not be sent', async () => {
    const { d } = await formOf(program, 'subadd');
    await screen.findByTestId('subadd.mailbox');
    // a subscription without a name is titled by its address
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId(`${ui}.waiting`);
    expect(await d.opened(0)).toMatchObject({ ...base, mode: 'manual', extended: true });
    await d.verify(0, 1, IMAGE);
    d.refuse(new HubError('rate_limited', 429));
    fireEvent.click(await screen.findByTestId('claude.verify.picture'), { detail: 1 });
    expect(await screen.findByTestId('claude.code.failed')).toHaveAttribute('data-code', 'rate_limited');
    fireEvent.click(screen.getByTestId('claude.verify.relay'));
    await waitFor(() => expect(screen.getByTestId('claude.code.failed')).toHaveAttribute('data-code', 'rate_limited'));
    expect(screen.queryByTestId('claude.verify.clicked')).toBeNull();
  });
});

describe.each(PROGRAMS)('closing the login of a new subscription (%s)', (program) => {
  const start = async (use: boolean) => {
    const found = await formOf(program, 'subadd');
    const orgs = await screen.findByTestId(`subadd.orgs.${found.t.org}`);
    if (use) fireEvent.click(orgs);
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId(`${OF[program].id}.waiting`);
    return found;
  };

  it('never loses the chosen use without a word', async () => {
    await start(true);
    fireEvent.click(screen.getByTestId('sublogin.close'));
    const notice = screen.getByTestId('sublogin.close.use');
    expect(notice).toHaveAttribute('role', 'alert');
    expect(notice).toHaveTextContent('The use you chose is not saved yet.');
    fireEvent.click(screen.getByTestId('sublogin.close.keep'));
    expect(screen.queryByTestId('sublogin.close.use')).toBeNull();
    fireEvent.click(screen.getByTestId('sublogin.close'));
    fireEvent.click(screen.getByTestId('sublogin.close.anyway'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });

  it('closes at once while no use was chosen', async () => {
    await start(false);
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });
});

it('asks the first program alone while the hub has no second one', async () => {
  await page();
  fireEvent.click(await screen.findByTestId('submanage.add'));
  expect(screen.queryByTestId('subadd.program.openai')).toBeNull();
});

describe('the fields only a parallel device takes', () => {
  const DEVICES = 'GET /v1/me/devices';

  it('are not offered while the devices cannot be read, and the plain login is', async () => {
    const { t } = await page();
    t.client.on(DEVICES, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await waitFor(() => expect(t.client.of(DEVICES).length).toBeGreaterThan(0));
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)));
    expect(screen.queryByTestId('subadd.mailbox')).toBeNull();
    expect(screen.queryByTestId('subadd.orgs')).toBeNull();
    expect(screen.getByTestId('subadd.start')).toBeEnabled();
  });

  it('stay for the provider chosen now when the read for the one before fails late', async () => {
    const { t } = await page();
    features(t, BOTH);
    const config = { models: {}, defaults: {}, features: { multi_agent: true } } as unknown as PlatformConfig;
    act(() => setConfig(t.store, config));
    const answer = t.client.routes.get(DEVICES)!;
    let fail: (error: HubError) => void = () => undefined;
    const add = await screen.findByTestId('submanage.add');
    t.client.on(DEVICES, () => new Promise((_, reject) => (fail = reject)));
    const before = t.client.of(DEVICES).length;
    fireEvent.click(add);
    await waitFor(() => expect(t.client.of(DEVICES).length).toBeGreaterThan(before));
    expect(screen.queryByTestId('subadd.mailbox')).toBeNull();
    t.client.on(DEVICES, answer);
    fireEvent.click(screen.getByTestId('subadd.program.openai'));
    expect(await screen.findByTestId('subadd.mailbox')).toBeVisible();
    await act(async () => fail(new HubError('unavailable', 503)));
    expect(screen.getByTestId('subadd.mailbox')).toBeVisible();
  });
});

describe.each(PROGRAMS)('a new subscription and the address of its account, ADR-1892 section 6e (%s)', (program) => {
  const { id: ui, base } = OF[program];

  it('asks for no address, sends the mailbox with the login and sets the use once it is done', async () => {
    const { t, hub, d } = await formOf(program, 'subadd');
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    // nobody has to type an address: the record names the one the account itself has
    expect(screen.queryByTestId('subadd.email')).toBeNull();
    expect(screen.queryByTestId('subadd.account.on')).toBeNull();
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId(`subadd.orgs.${t.org}`));
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId(`${ui}.waiting`);
    const id = await opensNew(d, 0);
    expect(await d.opened(0)).toEqual({
      ...base,
      mode: 'automatic',
      subscription_id: id,
      extended: true,
      name: 'Team',
      mailbox: MAILBOX,
    });
    expect([hub.puts.length, hub.rows.size]).toEqual([0, 0]);
    // the device stores the record with the account's own address and the mailbox, then ends the login; the first write
    // of the use is refused: the login stays
    await stores(hub, program, id, { name: 'Team', email: 'account@example.com', mailbox: MAILBOX });
    hub.failPut = [new HubError('unavailable', 503)];
    await d.respond(0, { step: 'done', email: 'account@example.com' }, true);
    expect(await screen.findByTestId('subcomplete.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('subcomplete.failed')).toHaveTextContent(/^The subscription is logged in, but its use/);
    expect(hub.rows.has(id)).toBe(true);
    expect(screen.getByTestId('subadd.complete.close')).toBeVisible();
    fireEvent.click(screen.getByTestId('subcomplete.retry'));
    await waitFor(() => expect(screen.queryByTestId('subadd.complete')).toBeNull());
    expect(await hub.opened(id)).toMatchObject({
      name: 'Team',
      email: 'account@example.com',
      mailbox: MAILBOX,
      use: { pool: false, orgs: [t.org] },
    });
    noPassword();
  });

  it('sends no write of a record when the login fails, is tried again and is closed', async () => {
    const { t, hub, d } = await formOf(program, 'subadd');
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fillMailbox('subadd.mailbox');
    fireEvent.click(screen.getByTestId(`subadd.orgs.${t.org}`));
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId(`${ui}.waiting`);
    await d.respond(0, { step: 'failed', code: 'timeout' }, true);
    // the new attempt is the same login of the same subscription
    fireEvent.click(await screen.findByTestId(`${ui}.retry`));
    await waitFor(() => expect(d.sent).toHaveLength(2));
    expect(await d.opened(1)).toEqual(await d.opened(0));
    fireEvent.click(await screen.findByTestId('sublogin.close'));
    // a login that still runs may complete: closing says that the chosen use is not saved yet
    fireEvent.click(screen.getByTestId('sublogin.close.anyway'));
    expect(await screen.findByTestId('submanage.add')).toBeVisible();
    expect([hub.puts.length, hub.rows.size]).toEqual([0, 0]);
    const writes = t.client.calls.filter((call) => call.method === 'PUT');
    expect(writes.filter((call) => call.target.startsWith('/v1/subscriptions'))).toEqual([]);
    noPassword();
  });

  it('takes an address only for the automatic login, which signs in with it', async () => {
    const { hub, d } = await formOf(program, 'subadd');
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fireEvent.click(screen.getByTestId('subadd.automatic'));
    type('subadd.email', 'no');
    expect(screen.getByTestId('subadd.start')).toBeDisabled();
    type('subadd.email', 'typed@example.com');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId(`${ui}.waiting`);
    expect(await d.opened(0)).toMatchObject({ ...base, mode: 'automatic', email: 'typed@example.com' });
    expect(hub.puts).toHaveLength(0);
  });
});

describe("the note on a release for an admin's private organization (ADR-1907)", () => {
  for (const [locale, text] of adminPrivateTexts) {
    it(`adding a subscription shows it only while the hub has the switch on (${locale})`, async () => {
      const { t } = await page({ locale });
      fireEvent.click(await screen.findByTestId('submanage.add'));
      const orgs = await screen.findByTestId('subadd.orgs');
      expect(within(orgs).getByTestId(`subadd.orgs.${t.org}`)).toBeVisible();
      // an older hub's configuration names no such switch, and a hub with it off: no note
      for (const on of [undefined, false] as const) {
        configured(t, on);
        expect(within(orgs).queryByTestId('subadd.orgs.admin-private')).toBeNull();
      }
      configured(t, true);
      expect(within(orgs).getByTestId('subadd.orgs.admin-private')).toHaveTextContent(text);
      configured(t, false);
      expect(within(orgs).queryByTestId('subadd.orgs.admin-private')).toBeNull();
    });
  }
});

describe('adding several subscriptions', () => {
  it('takes more than ten rows, and at the most of a batch says so and adds none', async () => {
    await page();
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    const add = screen.getByTestId('subbatch.add-row');
    const entries = () => screen.getAllByTestId(/^subbatch\.entry\.[0-9]+$/);
    const several = (rows: number) =>
      act(() => {
        for (let more = rows - entries().length; more > 0; more -= 1) add.click();
      });
    several(12);
    expect(entries()).toHaveLength(12);
    expect(add).toBeEnabled();
    expect(screen.queryByTestId('subbatch.most')).toBeNull();
    // two clicks more than there is room, before the page could disable the button: they add nothing
    several(MAX_BATCH + 2);
    expect(entries()).toHaveLength(MAX_BATCH);
    expect(add).toBeDisabled();
    expect(screen.getByTestId('subbatch.most')).toHaveTextContent(String(MAX_BATCH));
    expect(add).toHaveAccessibleDescription(screen.getByTestId('subbatch.most').textContent!);
    // one row less, and there is room again
    fireEvent.click(screen.getByTestId(`subbatch.entry.${MAX_BATCH - 1}.remove`));
    expect(add).toBeEnabled();
    expect(screen.queryByTestId('subbatch.most')).toBeNull();
  }, 120_000);

  it.each(PROGRAMS)('starts every login, paced, and shows the progress of each (%s)', async (program) => {
    const { id: ui, base, url } = OF[program];
    const { t, hub, d } = await formOf(program, 'subbatch');
    expect(infoTexts('subbatch.info')).toEqual([
      expect.stringMatching(/^All subscriptions are logged in at the same time/),
    ]);
    const start = screen.getByTestId('subbatch.start');
    type('subbatch.entry.0.name', 'One');
    fireEvent.click(screen.getByTestId('subbatch.entry.0.automatic'));
    type('subbatch.entry.0.email', 'one@example.com');
    fillMailbox('subbatch.entry.0.mailbox');
    fireEvent.click(screen.getByTestId('subbatch.entry.0.account.on'));
    type('subbatch.entry.0.account.name', 'Ada');
    row(1, 'Two');
    // only a row that signs in automatically takes an address
    expect(screen.queryByTestId('subbatch.entry.1.email')).toBeNull();
    fireEvent.click(screen.getByTestId('subbatch.add-row'));
    row(2, 'Three');
    fireEvent.click(screen.getByTestId('subbatch.entry.2.automatic'));
    type('subbatch.entry.2.email', 'no');
    expect(start).toBeDisabled();
    fireEvent.click(screen.getByTestId('subbatch.entry.2.remove'));
    fireEvent.click(screen.getByTestId(`subbatch.orgs.${t.org}`));
    expect(start).toBeEnabled();
    fireEvent.click(start);
    const progress = await screen.findByTestId('subbatch.progress');
    // the first row shows its login before the second one starts (the starts are START_SPACING_MS apart)
    const rows = () => progress.querySelectorAll('[data-testid^="subbatch.row."]').length;
    await waitFor(() => expect(d.sent).toHaveLength(1));
    await waitFor(() => expect(rows()).toBe(1));
    expect(d.sent).toHaveLength(1);
    await waitFor(() => expect(d.sent).toHaveLength(2), { timeout: 3000 });
    await waitFor(() => expect(rows()).toBe(2));
    // every login of the batch names its provider (SUB-PROVIDER)
    const named = within(progress).getAllByTestId('subbatch.provider');
    expect(named.map((found) => found.textContent)).toEqual([providerName(program), providerName(program)]);
    const bodies = await Promise.all([d.opened(0), d.opened(1)]);
    expect(bodies.map((item) => item.mode).sort()).toEqual(['automatic', 'manual']);
    expect(new Set(d.sent.map((item) => item.posted.slot)).size).toBe(2);
    expect(bodies.every((item) => item.kind === ('kind' in base ? base.kind : undefined))).toBe(true);
    expect(bodies.map((item) => item.name).sort()).toEqual(['One', 'Two']);
    // titled by the entered name: nothing is stored yet
    expect(progress).toHaveTextContent('One');
    expect(hub.puts).toHaveLength(0);
    const auto = bodies.findIndex((item) => item.mode === 'automatic');
    await d.respond(auto, { step: 'progress', stage: 'email_entered' });
    await d.respond(1 - auto, { step: 'authorize', url });
    expect(await within(progress).findByTestId(`${ui}.progress`)).toHaveAttribute('data-stage', 'email_entered');
    expect(await within(progress).findByTestId(`${ui}.authorize`)).toBeVisible();
    const first = await opensNew(d, auto);
    expect(bodies[auto]).toMatchObject({ mailbox: MAILBOX });
    await stores(hub, program, first, { name: 'One', email: 'account-1@example.com', mailbox: MAILBOX });
    await d.respond(auto, { step: 'done', email: 'account-1@example.com' }, true);
    expect(await within(progress).findByTestId('subbatch.done')).toBeVisible();
    expect(await hub.opened(first)).toMatchObject({
      email: 'account-1@example.com',
      mailbox: MAILBOX,
      use: { pool: false, orgs: [t.org] },
    });
    // the other one failed: "again" logs it in once more, as the same new subscription
    await d.respond(1 - auto, { step: 'failed', code: 'timeout' }, true);
    fireEvent.click(await within(progress).findByTestId(`${ui}.retry`));
    await waitFor(() => expect(d.sent).toHaveLength(3));
    expect(await d.opened(2)).toMatchObject({
      mode: 'manual',
      extended: true,
      name: 'Two',
      subscription_id: await opensNew(d, 1 - auto),
    });
    expect(hub.puts).toHaveLength(1);
    noPassword();
    fireEvent.click(screen.getByTestId('subbatch.close'));
    // the use of the login that still runs is saved only once it is done: closing says so first
    expect(screen.getByTestId('subbatch.close.use')).toHaveTextContent('under “Use” on the subscription');
    expect(progress).toBeVisible();
    fireEvent.click(screen.getByTestId('subbatch.close.anyway'));
    expect(screen.queryByTestId('subbatch')).toBeNull();
    expect(screen.getByTestId('submanage.add-several')).toBeVisible();
  });

  it('chooses the provider of each subscription, a new row the one above it', async () => {
    const { d } = await formOf('claude', 'subbatch');
    fireEvent.click(screen.getByTestId('subbatch.entry.1.program.openai'));
    fireEvent.click(screen.getByTestId('subbatch.add-row'));
    expect(screen.getByTestId('subbatch.entry.0.program.claude')).toBeChecked();
    expect(screen.getByTestId('subbatch.entry.2.program.openai')).toBeChecked();
    fireEvent.click(screen.getByTestId('subbatch.entry.2.remove'));
    type('subbatch.entry.0.name', 'One');
    type('subbatch.entry.1.name', 'Two');
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(2), { timeout: 4000 });
    const kinds = (await Promise.all([d.opened(0), d.opened(1)])).map((item) => [item.name, item.kind]);
    expect(kinds).toEqual([
      ['One', undefined],
      ['Two', 'openai_subscription'],
    ]);
    const named = await screen.findAllByTestId('subbatch.provider');
    expect(named.map((found) => found.dataset.provider)).toEqual(PROGRAMS);
  }, 20_000);

  it('starts nothing while a name holds a character no label may have', async () => {
    await page();
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    const start = screen.getByTestId('subbatch.start');
    expect(start).toBeEnabled();
    row(1, 'Two\u0007');
    expect(start).toBeDisabled();
    row(1, 'Two');
    expect(start).toBeEnabled();
  });

  it('titles a row without a name by the address it was given, and by its ID without any', async () => {
    const { d } = await page();
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    fireEvent.click(screen.getByTestId('subbatch.add-row'));
    fireEvent.click(screen.getByTestId('subbatch.entry.0.automatic'));
    type('subbatch.entry.0.email', 'one@example.com');
    fillMailbox('subbatch.entry.1.mailbox');
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(3), { timeout: 8000 });
    const ids = await Promise.all([0, 1, 2].map((index) => opensNew(d, index)));
    const title = async (id: string) =>
      within(await screen.findByTestId(`subbatch.row.${id}`)).getByRole('heading', { level: 4 }).textContent;
    expect(await Promise.all(ids.map(title))).toEqual(['one@example.com', MAILBOX.email, ids[2]]);
  }, 20_000);

  it('logs every row in with the first provider once the hub has the second one no more', async () => {
    const { t, d } = await formOf('openai', 'subbatch');
    row(0, 'One');
    row(1, 'Two');
    const config = { models: {}, defaults: {}, features: { multi_agent: false } } as unknown as PlatformConfig;
    act(() => setConfig(t.store, config));
    expect(screen.queryByTestId('subbatch.entry.0.program.openai')).toBeNull();
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(2), { timeout: 4000 });
    const sent = await Promise.all([d.opened(0), d.opened(1)]);
    expect(sent.map((item) => [item.name, item.kind])).toEqual([
      ['One', undefined],
      ['Two', undefined],
    ]);
    const named = await screen.findAllByTestId('subbatch.provider');
    expect(named.map((found) => found.dataset.provider)).toEqual(['claude', 'claude']);
  }, 20_000);

  it('starts none of the logins while one of the chosen providers has no device', async () => {
    const { t, d } = await formOf('claude', 'subbatch');
    fireEvent.click(screen.getByTestId('subbatch.entry.1.program.openai'));
    features(t, PARALLEL);
    type('subbatch.entry.0.name', 'One');
    type('subbatch.entry.1.name', 'Two');
    fireEvent.click(screen.getByTestId('subbatch.start'));
    expect(await screen.findByTestId('subbatch.no-device')).toHaveAttribute('data-code', 'device_outdated');
    expect(d.sent).toHaveLength(0);
  });

  it('starts no further login once the dialog is closed', async () => {
    const { d } = await page();
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    row(0, 'One');
    row(1, 'Two');
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    fireEvent.click(screen.getByTestId('subbatch.close'));
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 3000)));
    expect(d.sent).toHaveLength(1);
  }, 20_000);

  it('reads the list once for rows that finish together, and at once when the dialog closes', async () => {
    const { t, d } = await page();
    const lists = () => t.client.of('GET /v1/me/subscriptions').length;
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    row(0, 'One');
    row(1, 'Two');
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(2), { timeout: 4000 });
    const before = lists();
    await d.respond(0, { step: 'done', email: 'one@example.com' }, true);
    await d.respond(1, { step: 'done', email: 'two@example.com' }, true);
    await waitFor(() => expect(screen.getAllByTestId('subbatch.done')).toHaveLength(2));
    expect(lists()).toBe(before);
    fireEvent.click(screen.getByTestId('subbatch.close'));
    await waitFor(() => expect(lists()).toBe(before + 1));
  }, 20_000);

  it('reads the list a few seconds after a row finished', async () => {
    const { t, d } = await page();
    const lists = () => t.client.of('GET /v1/me/subscriptions').length;
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    row(0, 'One');
    fireEvent.click(screen.getByTestId('subbatch.entry.1.remove'));
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    const before = lists();
    await d.respond(0, { step: 'done', email: 'one@example.com' }, true);
    await screen.findByTestId('subbatch.done');
    expect(lists()).toBe(before);
    await waitFor(() => expect(lists()).toBe(before + 1), { timeout: 8000 });
    // closed afterwards: nothing is due any more
    fireEvent.click(screen.getByTestId('subbatch.close'));
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)));
    expect(lists()).toBe(before + 1);
  }, 20_000);

  it.each(PROGRAMS)('shows a refused start per subscription and starts it again (%s)', async (program) => {
    const { id: ui, base } = OF[program];
    const { d } = await formOf(program, 'subbatch');
    type('subbatch.entry.0.name', 'One');
    fireEvent.click(screen.getByTestId('subbatch.entry.0.automatic'));
    fillMailbox('subbatch.entry.0.mailbox');
    fireEvent.click(screen.getByTestId('subbatch.entry.0.account.on'));
    type('subbatch.entry.0.account.name', 'Ada');
    fireEvent.click(screen.getByTestId('subbatch.entry.1.remove'));
    // a refusal that is not for the rate fails the row at once (one for the rate is tried again, core test)
    d.refuse(new HubError('forbidden', 403));
    fireEvent.click(screen.getByTestId('subbatch.start'));
    expect(await screen.findByTestId('subbatch.start-failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(screen.getByTestId('subbatch.again'));
    expect(await screen.findByTestId('subbatch.start-failed')).toBeVisible();
    d.refuse(null);
    fireEvent.click(screen.getByTestId('subbatch.again'));
    await screen.findByTestId(`${ui}.waiting`);
    const sent = await d.opened(0);
    expect(sent).toMatchObject({ ...base, mode: 'automatic', account: { name: 'Ada' }, mailbox: MAILBOX });
    expect(sent.kind).toBe('kind' in base ? base.kind : undefined);
  });

  it('asks a device that offers the screen for it, at the first start and when a login starts again', async () => {
    const { t, d } = await page();
    features(t, [...PARALLEL, 'vnc']);
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    type('subbatch.entry.0.name', 'One');
    fillMailbox('subbatch.entry.0.mailbox');
    fireEvent.click(screen.getByTestId('subbatch.entry.1.remove'));
    fireEvent.click(screen.getByTestId('subbatch.start'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toMatchObject({ mode: 'automatic', vnc: true });
    await d.respond(0, { step: 'failed', code: 'timeout' }, true);
    fireEvent.click(await screen.findByTestId('claude.retry'));
    await waitFor(() => expect(d.sent).toHaveLength(2));
    expect(await d.opened(1)).toMatchObject({ mode: 'automatic', vnc: true });
  });

  it('reports no parallel device and a failed device lookup', async () => {
    const { t } = await page();
    fireEvent.click(await screen.findByTestId('submanage.add-several'));
    row(0, 'One');
    row(1, 'Two');
    features(t, ['subscriptions', 'subscriptions.addresses']);
    fireEvent.click(screen.getByTestId('subbatch.start'));
    expect(await screen.findByTestId('subbatch.no-device')).toHaveAttribute('data-code', 'device_outdated');
    fireEvent.click(screen.getByTestId('subbatch.close'));
    // the only device lacks its login program (2026-12-07): the batch names that cause
    features(t, PARALLEL);
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    fireEvent.click(screen.getByTestId('submanage.add-several'));
    row(0, 'One');
    row(1, 'Two');
    features(t, ['login.cli_missing', 'vnc']);
    fireEvent.click(screen.getByTestId('subbatch.start'));
    const none = await screen.findByTestId('subbatch.no-device');
    expect(none).toHaveAttribute('data-code', 'login_cli_missing');
    expect(none).toHaveTextContent('the login program is missing on the device');
    fireEvent.click(screen.getByTestId('subbatch.close'));
    // the device that runs logins side by side is offline: no cause to name, the general text
    features(t, PARALLEL);
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    fireEvent.click(screen.getByTestId('submanage.add-several'));
    row(0, 'One');
    row(1, 'Two');
    t.client.on('GET /v1/me/devices', () => ({
      devices: [
        {
          device_id: t.device.id,
          kind: 'platform',
          org_id: t.org,
          wg_ids: [t.wg],
          online: false,
          last_seen_at: null,
          features: PARALLEL,
        },
      ],
    }));
    fireEvent.click(screen.getByTestId('subbatch.start'));
    const offline = await screen.findByTestId('subbatch.no-device');
    expect(offline).toHaveAttribute('data-code', '');
    expect(offline).toHaveTextContent('No platform device can log in several subscriptions at once right now.');
    fireEvent.click(screen.getByTestId('subbatch.close'));
    features(t, PARALLEL);
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    fireEvent.click(screen.getByTestId('submanage.add-several'));
    row(0, 'One');
    row(1, 'Two');
    t.client.on('GET /v1/me/devices', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('subbatch.start'));
    expect(await screen.findByTestId('subbatch.failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('offers no batch without a parallel device', async () => {
    const { t } = await world();
    features(t, ['subscriptions', 'subscriptions.addresses']);
    mount(t, [{ path: '/s', element: <SubscriptionManager /> }], '/s');
    await screen.findByTestId('submanage.add');
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('submanage.add-several')).toBeNull();
  });
});

describe('the own mailbox on the card', () => {
  const seed = (hub: SubHub) => hub.add(A, body({ name: 'Team', mailbox: MAILBOX }), { reading: reading(10) });
  /** Chooses an action of the card's quiet menu ("More actions", ADR-796). */
  const choose = (card: HTMLElement, action: string) => {
    fireEvent.click(within(card).getByTestId('subcard.actions.more'));
    fireEvent.click(within(card).getByTestId(`subcard.${action}`));
  };

  it('shows its address, logs in from it, checks it, replaces and removes it', async () => {
    const { hub, d } = await page({ seed });
    const card = await screen.findByTestId(`subcard.${A}`);
    // the address of the mailbox is a detail of the row
    fireEvent.click(within(card).getByTestId('subcard.details.toggle'));
    expect(within(card).getByTestId('subcard.mailbox')).toHaveTextContent(MAILBOX.email);
    choose(card, 'login');
    await screen.findByTestId('claude.waiting');
    expect(await d.opened(0)).toEqual({ mode: 'automatic', subscription_id: A, extended: true });
    fireEvent.click(screen.getByTestId('sublogin.close'));
    choose(card, 'mailbox.open');
    expect(screen.getByTestId('submailbox.current')).toHaveTextContent(MAILBOX.email);
    fireEvent.click(screen.getByTestId('submailbox.check'));
    expect(await screen.findByTestId('submailbox.checking')).toBeVisible();
    expect(await d.opened(1)).toEqual({ subscription_id: A });
    await d.respond(1, { step: 'done', valid: true }, true);
    expect(await screen.findByTestId('submailbox.checked')).toHaveAttribute('data-valid', 'true');
    fireEvent.click(screen.getByTestId('submailbox.check'));
    await waitFor(() => expect(d.sent).toHaveLength(3));
    await d.respond(2, { step: 'done', valid: false }, true);
    expect(await screen.findByTestId('submailbox.checked')).toHaveAttribute('data-valid', 'false');
    fireEvent.click(screen.getByTestId('submailbox.check'));
    await waitFor(() => expect(d.sent).toHaveLength(4));
    await d.respond(3, { step: 'failed', code: 'upstream_unreachable' }, true);
    expect(await screen.findByTestId('submailbox.check-failed')).toHaveAttribute('data-code', 'upstream_unreachable');
    expect(screen.getByTestId('submailbox.save')).toBeDisabled();
    fillMailbox('submailbox.fields');
    type('submailbox.fields.port', '143');
    fireEvent.click(screen.getByTestId('submailbox.save'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    expect((await hub.opened(A)).mailbox).toEqual({ ...MAILBOX, imap_port: 143 });
    const again = await screen.findByTestId(`subcard.${A}`);
    choose(again, 'mailbox.open');
    fireEvent.click(screen.getByTestId('submailbox.remove'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    expect('mailbox' in (await hub.opened(A))).toBe(false);
    noPassword();
  });

  it.each(PROGRAMS.flatMap((program) => MAILBOX_FORMS.map((one) => ({ program, ...one }))))(
    'with $form is logged in from and checked only when a device can sign in to it ($program)',
    async ({ program, mailbox, signsIn }) => {
      const held = { name: 'Team', mailbox };
      const { t, hub, d } = await page({ seed: (seeded) => stores(seeded, program, A, held) });
      features(t, BOTH);
      const card = await screen.findByTestId(`subcard.${A}`);
      choose(card, 'login');
      await screen.findByTestId(`${OF[program].id}.waiting`);
      // by hand it names the subscription too, so its record keeps the mailbox
      expect(await d.opened(0)).toEqual({
        ...OF[program].base,
        mode: signsIn ? 'automatic' : 'manual',
        subscription_id: A,
        extended: true,
      });
      fireEvent.click(screen.getByTestId('sublogin.close'));
      choose(card, 'mailbox.open');
      // its address is shown and it can be removed either way
      expect(screen.getByTestId('submailbox.current')).toHaveTextContent(FORMS_ADDRESS);
      expect(screen.getByTestId('submailbox.remove')).toBeEnabled();
      expect(screen.queryByTestId('submailbox.check') !== null).toBe(signsIn);
      expect((await hub.opened(A)).mailbox).toEqual(mailbox);
      expect(document.body.innerHTML).not.toMatch(FORMS_SECRETS);
    },
  );

  it('reports a failed write, no parallel device and a failed lookup, and closes', async () => {
    const { t, hub } = await page({ seed });
    const card = await screen.findByTestId(`subcard.${A}`);
    choose(card, 'mailbox.open');
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(screen.getByTestId('submailbox.remove'));
    expect(await screen.findByTestId('submailbox.failed')).toHaveAttribute('data-code', 'forbidden');
    features(t, ['subscriptions', 'subscriptions.addresses']);
    fireEvent.click(screen.getByTestId('submailbox.check'));
    await waitFor(() =>
      expect(screen.getByTestId('submailbox.failed')).toHaveAttribute('data-code', 'no_device_available'),
    );
    // the only device lacks its login program: it takes no mailbox check of a subscription, and the cause is named
    features(t, ['login.cli_missing']);
    fireEvent.click(screen.getByTestId('submailbox.check'));
    await waitFor(() =>
      expect(screen.getByTestId('submailbox.failed')).toHaveAttribute('data-code', 'login_cli_missing'),
    );
    expect(screen.getByTestId('submailbox.failed')).toHaveTextContent('the login program is missing on the device');
    t.client.on('GET /v1/me/devices', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('submailbox.check'));
    await waitFor(() => expect(screen.getByTestId('submailbox.failed')).toHaveAttribute('data-code', 'unavailable'));
    fireEvent.click(screen.getByTestId('submailbox.close'));
    expect(screen.queryByTestId('submailbox')).toBeNull();
  });

  it.each([
    { later: 'edit', field: 'subcard.name' },
    { later: 'mailbox.open', field: 'submailbox.fields.host' },
  ])('closes no form opened after the one whose write it answers ($later)', async ({ later, field }) => {
    const { hub } = await page({ seed });
    const card = await screen.findByTestId(`subcard.${A}`);
    choose(card, 'mailbox.open');
    let release: () => void = () => undefined;
    hub.heldGet.set(A, new Promise<void>((resolve) => (release = resolve)));
    fireEvent.click(screen.getByTestId('submailbox.remove'));
    fireEvent.click(screen.getByTestId('submailbox.close'));
    choose(card, later);
    type(field, 'half typed');
    release();
    // the mailbox is removed and the list read again, which the row shows
    await waitFor(() => expect(within(card).queryByTestId('subcard.details')).toBeNull());
    expect('mailbox' in (await hub.opened(A))).toBe(false);
    expect(within(card).getByTestId(field)).toHaveValue('half typed');
  });

  it('sets a mailbox on a subscription without one', async () => {
    const { hub } = await page({ seed: (seeded) => seeded.add(A, body({ name: 'Team' })) });
    const card = await screen.findByTestId(`subcard.${A}`);
    // neither a mailbox nor a note nor a state to explain: no detail
    expect(within(card).queryByTestId('subcard.details')).toBeNull();
    choose(card, 'mailbox.open');
    expect(screen.queryByTestId('submailbox.check')).toBeNull();
    fillMailbox('submailbox.fields');
    fireEvent.click(screen.getByTestId('submailbox.save'));
    await waitFor(async () => expect((await hub.opened(A)).mailbox).toEqual(MAILBOX));
  });
});
