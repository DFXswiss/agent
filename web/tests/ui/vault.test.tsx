// The settings section "Agent vault" (ADR-101 decision 5, ADR-904 stage S1e) in jsdom: the collections by name, the
// items by their metadata, add and change (a new version, an empty field keeps the stored value), the reveal of one value
// of an own personal item (deliberate, not stored, gone on "Hide"), revoke apart and asked once, the policy with the rule
// of decision 13, the VM release with the confirmation per session, items that do not open, the calm overview and the
// full list on its sub-page, a chosen collection that leaves the user's collections, load failures - and that no value
// reaches the DOM unless revealed.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { createStore } from '../../src/core/store';
import { setProfile } from '../../src/core/store/slices/me';
import { section, LazyVaultSection } from '../../src/ui/settings/sections/vault';
import { WorkgroupLabel } from '../../src/ui/settings/ReleaseChoice';
import { policyChoices } from '../../src/ui/settings/sections/vault/VaultPolicy';
import { VaultAllPage, VaultSection } from '../../src/ui/settings/sections/vault/VaultView';
import { VaultWorkgroupsScreen } from '../../src/ui/settings/sections/vault/VaultWorkgroupsScreen';
import { blockOrg } from '../../src/core/store/slices/orgs';
import type { CredWorld } from '../core/credentials/world';
import { actor } from '../core/log/world';
import { ITEM, ITEM2, ITEM3, LOGIN, SECRET, SESSION, TASK, type VaultHub, vaultWorld } from '../core/vault/vault-hub';
import { mount } from './chat-world';

const KEY = 'not-a-real-ssh-key';
const SSH = { name: 'Deploy key', fields: { private_key: KEY } };

/** Verified names of the organization and its default workgroup (what the pulled profiles give), and of `more`
 *  workgroups of the organization. */
function names(t: CredWorld, more: readonly (readonly [string, string])[] = []) {
  putEvents(
    t.store,
    t.org,
    [
      { kind: 'org.profile', wg: '', body: { name: 'Acme' } },
      { kind: 'wg.profile', wg: t.wg, body: { name: 'Main' } },
      ...more.map(([wg, name]) => ({ kind: 'wg.profile', wg, body: { name } })),
    ].map((item, i) => ({
      org: t.org,
      scopeId: t.org,
      scopeSeq: i + 1,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { id: `p${i}`, kind: item.kind, ref: '', author: t.me.id, wg: item.wg },
      body: item.body,
    })),
  );
}

async function page(
  options: { seed?: (hub: VaultHub, t: CredWorld) => Promise<unknown>; member?: boolean; locale?: 'en' | 'de' } = {},
) {
  const { t, hub } = await vaultWorld({ member: options.member ?? false });
  await options.seed?.(hub, t);
  const { router } = mount(t, ROUTES, '/s', options.locale);
  return { t, hub, router };
}

const ROUTES = [
  { path: '/s', element: <VaultSection /> },
  { path: '/settings/connections/vault', element: <VaultAllPage /> },
  { path: '/settings/connections', element: <p data-testid="connections">connections</p> },
];

const WORKGROUPS = [{ path: '/w', element: <VaultWorkgroupsScreen /> }];

/** IDs of twelve items, in the order the hub lists them. */
const TWELVE = Array.from(
  { length: 12 },
  (_, index) => `0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
);
const seedTwelve = async (h: VaultHub) => {
  for (const [index, id] of TWELVE.entries())
    await h.add(id, { body: { ...LOGIN, name: `Item ${index}`, tags: [index === 7 ? 'seventh' : 'other'] } });
};

const noSecret = () => {
  expect(document.body.innerHTML).not.toContain(SECRET);
  expect(document.body.innerHTML).not.toContain(KEY);
};

/** Waits until the list was read (again). */
const ready = () => waitFor(() => expect(screen.getByTestId('vault.section')).toHaveAttribute('data-state', 'ready'));

/** Opens the menu of an item's actions and chooses one. */
function choose(id: string, action: string) {
  fireEvent.click(screen.getByTestId(`vault.actions.${id}.more`));
  fireEvent.click(within(screen.getByTestId(`vault.actions.${id}.menu`)).getByTestId(`vault.item.${action}`));
}

/** Opens the "Details" of the item `ITEM` unless they are open. */
function openDetails() {
  if (screen.queryByTestId(`vault.details.${ITEM}`) === null) choose(ITEM, 'details');
}

/** A clipboard that keeps what the copy controls write to it (the browser's own is not in the test DOM). */
function clipboard(): string[] {
  const written: string[] = [];
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async (text: string) => void written.push(text) },
  });
  return written;
}

describe('VaultSection', () => {
  it('is the settings section "Agent vault" on its own page "Vault", loaded on demand', async () => {
    expect(section).toMatchObject({ id: 'vault', page: 'vault', order: 68, titleKey: 'vault.title' });
    const { t } = await vaultWorld();
    mount(t, [{ path: '/s', element: <LazyVaultSection /> }], '/s');
    expect(await screen.findByTestId('vault.section')).toBeVisible();
  });

  it('adds a personal item and lists it by its metadata only', async () => {
    const { hub } = await page();
    expect(screen.getByTestId('vault.items-loading')).toBeVisible();
    expect(await screen.findByTestId('vault.empty')).toBeVisible();
    // who can use the items stays on the card; the rest stands behind the (i) of its title
    expect(screen.getByTestId('vault.collection.about')).toHaveTextContent('Only your own tasks can use these items.');
    fireEvent.click(screen.getByTestId('vault.collection.info'));
    expect(screen.getByTestId('vault.collection.info.text')).toHaveTextContent('sealed under your own key');
    fireEvent.click(screen.getByTestId('vault.collection.info.close'));
    // a writer's two cards stand side by side from `lg` (#2269)
    expect(screen.getByTestId('vault.add.card')).toBeVisible();
    expect(screen.getByTestId('vault.section')).toHaveClass('lg:grid', 'lg:grid-cols-2');
    // the form stands inline in the card "Add an item"; "Cancel" empties it
    fireEvent.change(screen.getByTestId('vault.form.name'), { target: { value: 'draft' } });
    fireEvent.click(screen.getByTestId('vault.form.cancel'));
    expect(screen.getByTestId('vault.form.name')).toHaveValue('');
    const save = screen.getByTestId('vault.form.save');
    expect(save).toBeDisabled();
    expect(screen.getByLabelText('Password (required)')).toHaveAttribute('type', 'password');
    fireEvent.change(screen.getByTestId('vault.form.kind'), { target: { value: 'api_key' } });
    expect(screen.getByLabelText('Key or token (required)')).toHaveAttribute('type', 'password');
    fireEvent.change(screen.getByTestId('vault.form.kind'), { target: { value: 'login' } });
    fireEvent.change(screen.getByTestId('vault.form.name'), { target: { value: LOGIN.name } });
    fireEvent.change(screen.getByTestId('vault.form.purpose'), { target: { value: LOGIN.purpose } });
    fireEvent.change(screen.getByTestId('vault.form.tags'), { target: { value: 'tracker, ' } });
    fireEvent.change(screen.getByTestId('vault.form.expires'), { target: { value: '2026-12-31' } });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId('vault.form.field.password'), { target: { value: SECRET } });
    fireEvent.change(screen.getByTestId('vault.form.field.username'), { target: { value: 'agent' } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(hub.rows.size).toBe(1));
    const id = [...hub.rows.keys()][0]!;
    const card = await screen.findByTestId(`vault.item.${id}`);
    expect(card).toHaveAttribute('data-status', 'verified');
    expect(within(card).getByRole('heading')).toHaveTextContent(LOGIN.name);
    expect(within(card).getByTestId('vault.item.kind')).toHaveTextContent('Login');
    expect(within(card).getByTestId('vault.item.facts')).toHaveTextContent('version 1');
    expect(within(card).getByTestId('vault.item.purpose')).toHaveTextContent(LOGIN.purpose);
    expect(within(card).getByTestId('vault.item.tags')).toHaveTextContent('Tags: tracker');
    expect(within(card).getByTestId('vault.item.expires')).toHaveTextContent('Expires');
    expect(hub.puts[0]!.body).toMatchObject({ expected_version: 0, expires_at: '2026-12-31T23:59:59.000Z' });
    // the saved item is in the list; the inline form starts empty again
    expect(screen.getByTestId('vault.form.name')).toHaveValue('');
    noSecret();
  });

  it('reports a refused save and a form that the hub does not take', async () => {
    const { hub } = await page();
    await screen.findByTestId('vault.empty');
    fireEvent.change(screen.getByTestId('vault.form.kind'), { target: { value: 'totp' } });
    fireEvent.change(screen.getByTestId('vault.form.name'), { target: { value: 'otp' } });
    fireEvent.change(screen.getByTestId('vault.form.field.seed'), { target: { value: 'seed' } });
    fireEvent.change(screen.getByTestId('vault.form.field.digits'), { target: { value: '9' } });
    fireEvent.click(screen.getByTestId('vault.form.save'));
    expect(await screen.findByTestId('vault.form.failed')).toHaveAttribute('data-code', 'params_invalid');
    fireEvent.change(screen.getByTestId('vault.form.field.digits'), { target: { value: '' } });
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(screen.getByTestId('vault.form.save'));
    await waitFor(() => expect(hub.puts).toHaveLength(1));
    await waitFor(() => expect(screen.getByTestId('vault.form.failed')).toHaveAttribute('data-code', 'forbidden'));
  });

  it('changes an item as a new version: the fields stay empty and keep their stored values', async () => {
    const { t, hub } = await page({ seed: (h) => h.add(ITEM, { row: { expiresAt: '2026-12-31T00:00:00.000Z' } }) });
    const card = await screen.findByTestId(`vault.item.${ITEM}`);
    fireEvent.click(within(card).getByTestId(/^vault\.actions\..*\.more$/));
    fireEvent.click(within(card).getByTestId('vault.item.edit'));
    expect(within(card).getByTestId('vault.form.field.password')).toHaveValue('');
    expect(within(card).getByTestId('vault.form.expires')).toHaveValue('2026-12-31');
    expect(within(card).getByText(/Empty fields keep their stored value/)).toBeVisible();
    for (const id of ['kind', 'name', 'purpose', 'tags'])
      expect(within(card).queryByTestId(`vault.form.${id}`)).toBeNull();
    fireEvent.change(within(card).getByTestId('vault.form.field.password'), { target: { value: 'rotated-not-real' } });
    fireEvent.click(within(card).getByTestId('vault.form.save'));
    await waitFor(() => expect(hub.rows.get(ITEM)!.version).toBe(2));
    expect(hub.puts[0]!.body.expires_at).toBe('2026-12-31T00:00:00.000Z');
    await ready();
    expect(within(card).getByTestId('vault.item.facts')).toHaveTextContent('version 2');
    expect(document.body.innerHTML).not.toContain('rotated-not-real');
    noSecret();
    // an emptied date keeps the stored expiry (as the tool, which cannot remove it); a new date replaces it
    fireEvent.click(within(card).getByTestId(/^vault\.actions\..*\.more$/));
    fireEvent.click(within(card).getByTestId('vault.item.edit'));
    expect(within(card).getByTestId('vault.form.expires.keep')).toHaveTextContent(
      'Without a date the stored expiry stays',
    );
    fireEvent.change(within(card).getByTestId('vault.form.expires'), { target: { value: '' } });
    fireEvent.click(within(card).getByTestId('vault.form.save'));
    await waitFor(() => expect(hub.rows.get(ITEM)!.version).toBe(3));
    expect(hub.rows.get(ITEM)!.expiresAt).toBe('2026-12-31T00:00:00.000Z');
    expect(hub.puts.at(-1)!.body.expires_at).toBe('2026-12-31T00:00:00.000Z');
    await ready();
    fireEvent.click(within(card).getByTestId(/^vault\.actions\..*\.more$/));
    fireEvent.click(within(card).getByTestId('vault.item.edit'));
    fireEvent.change(within(card).getByTestId('vault.form.expires'), { target: { value: '2027-02-01' } });
    fireEvent.click(within(card).getByTestId('vault.form.save'));
    await waitFor(() => expect(hub.rows.get(ITEM)!.version).toBe(4));
    expect(hub.rows.get(ITEM)!.expiresAt).toBe('2027-02-01T23:59:59.000Z');
    expect(t.me.id).toBeTruthy();
  });

  it('never shows an answer in flight under another field, nor its failure', async () => {
    const { hub } = await page({ seed: (h) => h.add(ITEM) });
    await screen.findByTestId(`vault.item.${ITEM}`);
    // the next reads of the item wait until the test lets each go
    const gates: (() => void)[] = [];
    const handle = hub.handle.bind(hub);
    hub.handle = ((method: string, id: string, rest: string, body: Record<string, unknown>) =>
      method === 'GET'
        ? new Promise<void>((resolve) => gates.push(resolve)).then(() => handle(method, id, rest, body))
        : handle(method, id, rest, body)) as never;
    choose(ITEM, 'reveal');
    const reveal = screen.getByTestId('vault.reveal');
    fireEvent.click(within(reveal).getByTestId('vault.reveal.show'));
    await waitFor(() => expect(gates).toHaveLength(1));
    // another field is chosen while the password is on its way: the password never appears, under no label
    fireEvent.change(within(reveal).getByTestId('vault.reveal.field'), { target: { value: 'username' } });
    await act(async () => gates[0]!());
    await act(async () => undefined);
    expect(within(reveal).queryByTestId('vault.reveal.value')).toBeNull();
    noSecret();
    // a failure that belongs to an earlier choice is not shown either
    fireEvent.click(within(reveal).getByTestId('vault.reveal.show'));
    await waitFor(() => expect(gates).toHaveLength(2));
    fireEvent.change(within(reveal).getByTestId('vault.reveal.field'), { target: { value: 'password' } });
    hub.rows.delete(ITEM);
    await act(async () => gates[1]!());
    await act(async () => undefined);
    expect(within(reveal).queryByTestId('vault.reveal.failed')).toBeNull();
    expect(within(reveal).queryByTestId('vault.reveal.value')).toBeNull();
  });

  it('shows one value of an own personal item on request until it is hidden, never stored', async () => {
    const { hub } = await page({ seed: (h) => h.add(ITEM) });
    await screen.findByTestId(`vault.item.${ITEM}`);
    noSecret();
    choose(ITEM, 'reveal');
    const reveal = screen.getByTestId('vault.reveal');
    expect(within(reveal).getByTestId('vault.reveal.field')).toHaveValue('password');
    fireEvent.click(within(reveal).getByTestId('vault.reveal.show'));
    expect(await within(reveal).findByTestId('vault.reveal.value')).toHaveTextContent(SECRET);
    fireEvent.click(within(reveal).getByTestId('vault.reveal.hide'));
    noSecret();
    fireEvent.click(within(reveal).getByTestId('vault.reveal.show'));
    await within(reveal).findByTestId('vault.reveal.value');
    fireEvent.change(within(reveal).getByTestId('vault.reveal.field'), { target: { value: 'username' } });
    noSecret();
    fireEvent.click(within(reveal).getByTestId('vault.reveal.show'));
    expect(await within(reveal).findByTestId('vault.reveal.value')).toHaveTextContent('agent');
    fireEvent.click(within(reveal).getByTestId('vault.reveal.close'));
    expect(screen.queryByTestId('vault.reveal')).toBeNull();
    noSecret();
    choose(ITEM, 'reveal');
    hub.rows.delete(ITEM);
    fireEvent.click(screen.getByTestId('vault.reveal.show'));
    expect(await screen.findByTestId('vault.reveal.failed')).toHaveAttribute('data-code', 'not_found');
  });

  it('lists and revokes a Telegram account but neither adds nor changes one (only the agent tool signs in)', async () => {
    const telegram = {
      name: 'Telegram',
      fields: { api_id: '123456', api_hash: '0123456789abcdef0123456789abcdef', session: `1${'A'.repeat(351)}=` },
    };
    const { hub } = await page({ seed: (h) => h.add(ITEM, { kind: 'telegram_account', body: telegram }) });
    const card = await screen.findByTestId(`vault.item.${ITEM}`);
    expect(within(card).getByTestId('vault.item.kind')).toHaveTextContent('Telegram account');
    expect(within(card).queryByTestId('vault.item.edit')).toBeNull();
    const kinds = [...screen.getByTestId('vault.form.kind').querySelectorAll('option')].map((option) => option.value);
    expect(kinds).not.toContain('telegram_account');
    expect(kinds).toContain('secure_note');
    choose(ITEM, 'revoke');
    fireEvent.click(screen.getByTestId('vault.revoke.yes'));
    expect(await screen.findByTestId('vault.item.revoked')).toHaveTextContent('Revoked');
    expect(hub.rows.get(ITEM)!.revokedAt).not.toBeNull();
    noSecret();
  });

  it('revokes apart and asked once, and then offers no change', async () => {
    const { hub } = await page({ seed: (h) => h.add(ITEM) });
    await screen.findByTestId(`vault.item.${ITEM}`);
    fireEvent.click(screen.getByTestId(`vault.actions.${ITEM}.more`));
    const menu = screen.getByTestId(`vault.actions.${ITEM}.menu`);
    expect(
      within(within(menu).getByTestId(`vault.actions.${ITEM}.destructive`)).getByTestId('vault.item.revoke'),
    ).toBeVisible();
    fireEvent.click(within(menu).getByTestId('vault.item.revoke'));
    fireEvent.click(screen.getByTestId('vault.revoke.no'));
    expect(hub.rows.get(ITEM)!.revokedAt).toBeNull();
    choose(ITEM, 'revoke');
    const original = hub.handle.bind(hub);
    hub.handle = (method, id, rest, body) => {
      if (rest === '/revoke') throw new HubError('forbidden', 403);
      return original(method, id, rest, body);
    };
    fireEvent.click(screen.getByTestId('vault.revoke.yes'));
    expect(await screen.findByTestId('vault.item.failed')).toHaveAttribute('data-code', 'forbidden');
    hub.handle = original;
    fireEvent.click(screen.getByTestId('vault.revoke.yes'));
    expect(await screen.findByTestId('vault.item.revoked')).toHaveTextContent('Revoked');
    await ready();
    expect(screen.queryByTestId('vault.item.edit')).toBeNull();
    fireEvent.click(screen.getByTestId(`vault.actions.${ITEM}.more`));
    expect(within(screen.getByTestId(`vault.actions.${ITEM}.menu`)).queryByTestId('vault.item.policy')).toBeNull();
  });

  it('sets who may use an item, with the rule of personal items, and shows it in the details', async () => {
    const { t, hub } = await page({
      seed: async (h, w) => {
        names(w);
        await h.add(ITEM);
      },
    });
    await screen.findByTestId(`vault.item.${ITEM}`);
    choose(ITEM, 'details');
    expect(screen.getByTestId('vault.policy.summary')).toHaveTextContent('No workgroup may use it.');
    expect(screen.getByTestId('vault.policy.summary')).toHaveTextContent('Every task of these workgroups');
    expect(screen.getByTestId('vault.vm.summary')).toHaveTextContent('Not released into any VM.');
    choose(ITEM, 'policy');
    const policy = screen.getByTestId('vault.policy');
    fireEvent.click(within(policy).getByTestId('vault.policy.personal'));
    expect(screen.getByTestId('vault.policy.personal.text')).toHaveTextContent('private organization');
    fireEvent.click(screen.getByTestId('vault.policy.personal.close'));
    fireEvent.click(within(policy).getByTestId('vault.policy.cancel'));
    choose(ITEM, 'policy');
    const form = screen.getByTestId('vault.policy');
    const wg = within(form).getByTestId(`vault.policy.wg.${t.wg}`);
    expect(wg.closest('label')).toHaveTextContent('Main (Acme)');
    fireEvent.click(wg);
    fireEvent.click(wg);
    fireEvent.click(wg);
    fireEvent.click(within(form).getByTestId('vault.policy.any-task'));
    fireEvent.change(within(form).getByTestId('vault.policy.tasks'), { target: { value: `${TASK}\n` } });
    fireEvent.click(within(form).getByTestId('vault.policy.any-tool'));
    expect(within(form).getByTestId('vault.policy.tool.ssh').closest('label')).toHaveTextContent(
      'also needs a release',
    );
    fireEvent.click(within(form).getByTestId('vault.policy.tool.web_request'));
    fireEvent.click(within(form).getByTestId('vault.policy.tool.ssh'));
    fireEvent.click(within(form).getByTestId('vault.policy.tool.ssh'));
    hub.handle = ((original) => (method: string, id: string, rest: string, body: Record<string, unknown>) => {
      if (rest === '/policy' && hub.writes.length === 0) {
        hub.writes.push({ method, target: rest, body });
        throw new HubError('forbidden', 403);
      }
      return original(method, id, rest, body);
    })(hub.handle.bind(hub));
    fireEvent.click(within(form).getByTestId('vault.policy.save'));
    expect(await within(form).findByTestId('vault.policy.failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(within(form).getByTestId('vault.policy.save'));
    await waitFor(() => expect(screen.queryByTestId('vault.policy')).toBeNull());
    expect(hub.rows.get(ITEM)!.policy).toEqual({ wgs: [t.wg], tasks: [TASK], tools: ['web_request'] });
    await ready();
    if (screen.queryByTestId(`vault.details.${ITEM}`) === null) choose(ITEM, 'details');
    const summary = await screen.findByTestId('vault.policy.summary');
    expect(summary).toHaveTextContent('Main (Acme)');
    // the named tasks: no count of the client, their IDs only on demand by the copy control (ADR-796 C9)
    expect(summary).toHaveTextContent('Only the named tasks');
    expect(summary).not.toHaveTextContent(/\(\d+\)/);
    expect(summary).not.toHaveTextContent(TASK);
    const copied = clipboard();
    fireEvent.click(within(summary).getByTestId('vault.policy.task-ids'));
    await waitFor(() => expect(copied).toEqual([TASK]));
    expect(await within(summary).findByTestId('vault.policy.task-ids.status')).toHaveTextContent('Copied');
    expect(summary).toHaveTextContent('Only these tools: Web requests');
  });

  it('says that no task and no tool may use an item whose policy names empty lists, and offers nothing to copy', async () => {
    const { hub } = await page({ seed: (h) => h.add(ITEM).then(() => undefined) });
    await screen.findByTestId(`vault.item.${ITEM}`);
    choose(ITEM, 'policy');
    const form = screen.getByTestId('vault.policy');
    // "Every task" off with an empty ID field, "Every tool" off with no tool chosen: the form saves empty lists
    fireEvent.click(within(form).getByTestId('vault.policy.any-task'));
    fireEvent.click(within(form).getByTestId('vault.policy.any-tool'));
    fireEvent.click(within(form).getByTestId('vault.policy.save'));
    await waitFor(() => expect(screen.queryByTestId('vault.policy')).toBeNull());
    expect(hub.rows.get(ITEM)!.policy).toEqual({ wgs: [], tasks: [], tools: [] });
    await ready();
    openDetails();
    const summary = await screen.findByTestId('vault.policy.summary');
    expect(within(summary).getByTestId('vault.policy.no-task')).toHaveTextContent('No task may use it.');
    expect(within(summary).getByTestId('vault.policy.no-tool')).toHaveTextContent('No tool may use it.');
    expect(summary).not.toHaveTextContent('Only the named tasks');
    expect(summary).not.toHaveTextContent('Only these tools');
    expect(within(summary).queryByTestId('vault.policy.task-ids')).toBeNull();
  });

  it('releases an SSH key into the VMs of a task with a confirmation per session, confirms one and ends it', async () => {
    const { hub } = await page({ seed: (h) => h.add(ITEM, { kind: 'ssh_key', body: SSH }).then(() => undefined) });
    await screen.findByTestId(`vault.item.${ITEM}`);
    choose(ITEM, 'vm');
    const vm = screen.getByTestId('vault.vm');
    expect(within(vm).queryByTestId('vault.vm.end')).toBeNull();
    expect(vm).toHaveTextContent('The item reaches the work and test VMs of this task.');
    // that a new release replaces the current one is said only while there is one
    expect(vm).not.toHaveTextContent('A new release replaces the current one.');
    fireEvent.click(within(vm).getByTestId('vault.vm.info'));
    expect(screen.getByTestId('vault.vm.info.text')).toHaveTextContent('as a masked variable, a file or an SSH agent');
    fireEvent.click(screen.getByTestId('vault.vm.info.close'));
    const save = within(vm).getByTestId('vault.vm.save');
    expect(save).toBeDisabled();
    fireEvent.change(within(vm).getByTestId('vault.vm.task'), { target: { value: TASK } });
    fireEvent.change(within(vm).getByTestId('vault.vm.minutes'), { target: { value: '0' } });
    expect(save).toBeDisabled();
    fireEvent.change(within(vm).getByTestId('vault.vm.minutes'), { target: { value: '' } });
    expect(save).toBeDisabled();
    fireEvent.change(within(vm).getByTestId('vault.vm.minutes'), { target: { value: '90' } });
    fireEvent.click(within(vm).getByTestId('vault.vm.confirm'));
    hub.handle = ((original) => (method: string, id: string, rest: string, body: Record<string, unknown>) => {
      if (rest === '/vm' && hub.writes.length === 0) {
        hub.writes.push({ method, target: rest, body });
        throw new HubError('forbidden', 403);
      }
      return original(method, id, rest, body);
    })(hub.handle.bind(hub));
    fireEvent.click(save);
    expect(await within(vm).findByTestId('vault.vm.failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(save);
    await waitFor(() => expect(screen.queryByTestId('vault.vm')).toBeNull());
    expect(hub.writes.at(-1)!.body).toEqual({ task_id: TASK, minutes: 90, confirm: true });
    await ready();
    // asked for a confirmation, none confirmed yet: no session IDs to copy, and no count
    openDetails();
    const asked = await screen.findByTestId('vault.vm.summary');
    expect(asked).toHaveTextContent('SSH forwarding only for sessions you confirm');
    expect(within(asked).queryByTestId('vault.vm.session-ids')).toBeNull();
    choose(ITEM, 'confirm');
    const confirm = screen.getByTestId('vault.confirm');
    expect(within(confirm).getByTestId('vault.confirm.save')).toBeDisabled();
    expect(confirm).toHaveTextContent('Once confirmed, the session uses SSH forwarding.');
    fireEvent.click(within(confirm).getByTestId('vault.confirm.info'));
    expect(screen.getByTestId('vault.confirm.info.text')).toHaveTextContent('must belong to the released task');
    fireEvent.click(screen.getByTestId('vault.confirm.info.close'));
    fireEvent.change(within(confirm).getByTestId('vault.confirm.session'), { target: { value: SESSION } });
    fireEvent.click(within(confirm).getByTestId('vault.confirm.save'));
    await waitFor(() => expect(hub.rows.get(ITEM)!.vm!.sessions).toEqual([SESSION]));
    await waitFor(() => expect(screen.queryByTestId('vault.confirm')).toBeNull());
    await ready();
    openDetails();
    const vmSummary = await screen.findByTestId('vault.vm.summary');
    expect(vmSummary).toHaveTextContent('SSH forwarding only for sessions you confirm');
    expect(vmSummary).not.toHaveTextContent(/confirmed: \d|\(\d+\)/);
    expect(vmSummary).not.toHaveTextContent(SESSION);
    const copied = clipboard();
    fireEvent.click(within(vmSummary).getByTestId('vault.vm.session-ids'));
    await waitFor(() => expect(copied).toEqual([SESSION]));
    choose(ITEM, 'vm');
    expect(within(screen.getByTestId('vault.vm')).getByTestId('vault.vm.confirm')).toBeChecked();
    expect(screen.getByTestId('vault.vm')).toHaveTextContent('A new release replaces the current one.');
    fireEvent.click(screen.getByTestId('vault.vm.end'));
    await waitFor(() => expect(hub.rows.get(ITEM)!.vm).toBeNull());
    await ready();
    choose(ITEM, 'vm');
    fireEvent.click(screen.getByTestId('vault.vm.cancel'));
    noSecret();
  });

  it('adds an SSH key with its key in a text area and keeps every tool and task by default', async () => {
    const { hub } = await page();
    await screen.findByTestId('vault.empty');
    fireEvent.change(screen.getByTestId('vault.form.kind'), { target: { value: 'ssh_key' } });
    expect(screen.getByTestId('vault.form.field.private_key').tagName).toBe('TEXTAREA');
    fireEvent.change(screen.getByTestId('vault.form.name'), { target: { value: SSH.name } });
    fireEvent.change(screen.getByTestId('vault.form.field.private_key'), { target: { value: KEY } });
    fireEvent.click(screen.getByTestId('vault.form.save'));
    await waitFor(() => expect(hub.rows.size).toBe(1));
    const id = [...hub.rows.keys()][0]!;
    await screen.findByTestId(`vault.item.${id}`);
    await ready();
    choose(id, 'policy');
    fireEvent.click(screen.getByTestId('vault.policy.save'));
    await waitFor(() => expect(screen.queryByTestId('vault.policy')).toBeNull());
    expect(hub.rows.get(id)!.policy).toEqual({ wgs: [], tasks: null, tools: null });
    noSecret();
  });

  it('names ten workgroups of a policy and leads to the page of all of them', async () => {
    const wgs = Array.from({ length: 12 }, (_, n) => `0190aaaa-0000-7000-8000-0000000001${10 + n}`);
    const { t, hub } = await page({
      seed: async (h, w) => {
        const teams = wgs.map((wg, n): readonly [string, string] => [wg, `Team ${n}`]);
        names(w, teams);
        await h.add(ITEM, { scope: 'org', scopeId: w.org, row: { policy: { wgs, tasks: null, tools: null } } });
      },
    });
    fireEvent.change(screen.getByTestId('vault.collection'), { target: { value: `org:${t.org}` } });
    await screen.findByTestId(`vault.item.${ITEM}`);
    openDetails();
    const summary = screen.getByTestId('vault.policy.summary');
    expect(within(summary).getAllByRole('listitem')).toHaveLength(10);
    expect(within(summary).getByTestId('vault.policy.workgroups.show-all')).toHaveAttribute(
      'href',
      `/settings/connections/vault/workgroups?item=${ITEM}`,
    );
    cleanup();
    mount(t, WORKGROUPS, `/w?item=${ITEM}`);
    const rows = await screen.findByTestId('vault.workgroups.rows');
    expect(within(rows).getAllByRole('listitem')).toHaveLength(12);
    expect(rows).toHaveTextContent('Team 11 (Acme)');
    expect(screen.getByTestId('vault.workgroups.intro')).toHaveTextContent(LOGIN.name);
    noSecret();
    cleanup();
    mount(t, WORKGROUPS, `/w?item=${ITEM2}`);
    expect(await screen.findByTestId('vault.failed')).toHaveAttribute('data-code', 'not_found');
    // the item is there now: "Try again" reads it, and its policy names no workgroup
    await hub.add(ITEM2, { scope: 'org', scopeId: t.org });
    fireEvent.click(screen.getByTestId('vault.retry'));
    expect(await screen.findByTestId('vault.workgroups.empty')).toHaveTextContent('No workgroup may use it.');
    expect(screen.queryByTestId('vault.failed')).toBeNull();
    expect(screen.queryByTestId('vault.item.unverifiable')).toBeNull();
  });

  it('orders the workgroups by the policy or by name, the choice in the address beside the item', async () => {
    const wgs = [1, 2, 3].map((n) => `0190aaaa-0000-7000-8000-00000000020${n}`);
    for (const [locale, policy, name] of [
      ['en', 'order of the policy', 'alphabetical'],
      ['de', 'Reihenfolge der Richtlinie', 'alphabetisch'],
    ] as const) {
      const { t, hub } = await vaultWorld();
      names(t, [
        [wgs[0]!, 'beta'],
        [wgs[1]!, 'Alpha'],
        [wgs[2]!, 'gamma'],
      ]);
      await hub.add(ITEM, { scope: 'org', scopeId: t.org, row: { policy: { wgs, tasks: null, tools: null } } });
      const { router } = mount(t, WORKGROUPS, `/w?item=${ITEM}`, locale);
      const sort = await screen.findByTestId('vault.workgroups.sort');
      const shown = () =>
        within(screen.getByTestId('vault.workgroups.rows'))
          .getAllByRole('listitem')
          .map((row) => row.textContent);
      const byPolicy = ['beta (Acme)', 'Alpha (Acme)', 'gamma (Acme)'];
      const byName = ['Alpha (Acme)', 'beta (Acme)', 'gamma (Acme)'];
      expect(
        within(sort)
          .getAllByRole('option')
          .map((node) => node.textContent),
      ).toEqual([policy, name]);
      expect(sort).toHaveValue('policy');
      expect(shown()).toEqual(byPolicy);
      fireEvent.change(sort, { target: { value: 'name' } });
      expect(shown()).toEqual(byName);
      expect(router.state.location.search).toBe(`?item=${ITEM}&sort=name`);
      fireEvent.change(sort, { target: { value: 'policy' } });
      expect(router.state.location.search).toBe(`?item=${ITEM}`);
      cleanup();
      mount(t, WORKGROUPS, `/w?item=${ITEM}&sort=name`, locale);
      await screen.findByTestId('vault.workgroups.sort');
      expect(shown()).toEqual(byName);
      cleanup();
    }
  });

  it('says that an item of the workgroups page is not verifiable, and reads it again once the log arrives', async () => {
    const { t, hub } = await vaultWorld();
    names(t);
    await hub.add(ITEM, { scope: 'org', scopeId: t.org, row: { policy: { wgs: [t.wg], tasks: null, tools: null } } });
    const entry = t.store.getState().orgs.byId[t.org]!;
    const put = (next: Partial<typeof entry>) =>
      act(() =>
        t.store.update('orgs', (orgs) => ({ ...orgs, byId: { ...orgs.byId, [t.org]: { ...entry, ...next } } })),
      );
    put({ log: null });
    mount(t, WORKGROUPS, `/w?item=${ITEM}`);
    const said = await screen.findByTestId('vault.item.unverifiable');
    expect(said).toHaveAttribute('data-code', 'log_empty');
    expect(said).toHaveTextContent('Not verifiable');
    const intro = screen.getByTestId('vault.workgroups.intro');
    expect(intro).toHaveTextContent('Item that cannot be opened');
    // the workgroups are the hub's answer and stay
    expect(within(screen.getByTestId('vault.workgroups.rows')).getAllByRole('listitem')).toHaveLength(1);
    // the log without the key of the collection: read again, still not to be opened, with the code of that
    put({ keys: new Map() });
    await waitFor(() =>
      expect(screen.getByTestId('vault.item.unverifiable')).toHaveAttribute('data-code', 'epoch_stale'),
    );
    put({});
    await waitFor(() => expect(screen.queryByTestId('vault.item.unverifiable')).toBeNull());
    expect(screen.getByTestId('vault.workgroups.intro')).toHaveTextContent(LOGIN.name);
    noSecret();
  });

  describe('the workgroups page of an item', () => {
    /** The reads of single items the page asked for, each answered or refused by the hub only when the test says so. */
    function heldReads(t: CredWorld) {
      const reads: { readonly id: string; readonly go: () => Promise<void> }[] = [];
      const answer = t.client.request.bind(t.client);
      t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
        const id = method === 'GET' ? /^\/v1\/vault\/items\/([^/?]+)$/.exec(target)?.[1] : undefined;
        if (id === undefined) return answer(method, target, options);
        await new Promise<void>((resolve) => {
          const go = () =>
            act(async () => {
              resolve();
              // so much later every step that follows the answer has run
              await new Promise((done) => setTimeout(done, 20));
            });
          reads.push({ id, go });
        });
        return answer(method, target, options);
      };
      return reads;
    }
    const back = () => screen.getByTestId('vault.workgroups.back');
    const LIST = '/settings/connections/vault';

    it("leads back to the item's collection, and to the vault's page while the item is not known", async () => {
      const { t, hub } = await vaultWorld();
      names(t);
      await hub.add(ITEM);
      await hub.add(ITEM2, { scope: 'org', scopeId: t.org, body: { ...LOGIN, name: 'Of the organization' } });
      await hub.add(ITEM3, { scope: 'wg', scopeId: t.wg, body: { ...LOGIN, name: 'Of the workgroup' } });
      for (const [id, key, name] of [
        [ITEM, `cred:${t.me.id}`, LOGIN.name],
        [ITEM2, `org:${t.org}`, 'Of the organization'],
        [ITEM3, `wg:${t.wg}`, 'Of the workgroup'],
      ] as const) {
        const { router } = mount(t, [...WORKGROUPS, ...ROUTES], `/w?item=${id}`);
        expect(back()).toHaveAttribute('href', LIST);
        await screen.findByText(name);
        fireEvent.click(back());
        // the list of the collection opens, with the item in it
        expect(await screen.findByTestId(`vault.item.${id}`)).toHaveTextContent(name);
        expect(router.state.location.pathname).toBe(LIST);
        expect(new URLSearchParams(router.state.location.search).get('collection')).toBe(key);
        cleanup();
      }
      mount(t, WORKGROUPS, '/w?item=0190f000-0000-7000-8000-0000000000cf');
      await screen.findByTestId('vault.failed');
      expect(back()).toHaveAttribute('href', LIST);
    });

    it('shows only the item of the address when the answer or the failure of a former one comes late', async () => {
      for (const former of ['answer', 'failure'] as const) {
        const { t, hub } = await vaultWorld();
        if (former === 'answer') await hub.add(ITEM);
        await hub.add(ITEM2, { body: { ...LOGIN, name: 'The second' } });
        const reads = heldReads(t);
        const { router } = mount(t, WORKGROUPS, `/w?item=${ITEM}`);
        await act(() => router.navigate(`/w?item=${ITEM2}`));
        expect(reads.map((read) => read.id)).toEqual([ITEM, ITEM2]);
        // before the answer of the second, then after it
        await reads[0]!.go();
        expect(screen.getByTestId('vault.items-loading')).toBeVisible();
        expect(screen.queryByTestId('vault.failed')).toBeNull();
        await reads[1]!.go();
        expect(screen.getByTestId('vault.workgroups.intro')).toHaveTextContent('The second');
        await act(() => router.navigate(`/w?item=${ITEM}`));
        await act(() => router.navigate(`/w?item=${ITEM2}`));
        expect(reads).toHaveLength(4);
        await reads[3]!.go();
        await reads[2]!.go();
        expect(screen.getByTestId('vault.workgroups.intro')).toHaveTextContent('The second');
        expect(screen.queryByTestId('vault.failed')).toBeNull();
        cleanup();
      }
    });

    it('takes no answer and waits for no log once the page is left', async () => {
      const { t, hub } = await vaultWorld();
      names(t);
      await hub.add(ITEM, { scope: 'org', scopeId: t.org });
      const entry = t.store.getState().orgs.byId[t.org]!;
      const put = (log: typeof entry.log) =>
        act(() => t.store.update('orgs', (orgs) => ({ ...orgs, byId: { ...orgs.byId, [t.org]: { ...entry, log } } })));
      const reads = heldReads(t);
      for (const id of [ITEM, ITEM2]) {
        // an item that does not open yet, and one the hub refuses
        put(null);
        reads.length = 0;
        const { router } = mount(t, WORKGROUPS, `/w?item=${id}`);
        expect(reads).toHaveLength(1);
        await act(() => router.navigate('/elsewhere'));
        await reads[0]!.go();
        put(entry.log);
        expect(screen.getByTestId('elsewhere')).toBeVisible();
        expect(reads).toHaveLength(1);
        cleanup();
      }
      // left after the answer: the log that arrives then is nobody's any more
      put(null);
      reads.length = 0;
      const { router } = mount(t, WORKGROUPS, `/w?item=${ITEM}`);
      await reads[0]!.go();
      expect(screen.getByTestId('vault.item.unverifiable')).toHaveAttribute('data-code', 'log_empty');
      await act(() => router.navigate('/elsewhere'));
      put(entry.log);
      expect(reads).toHaveLength(1);
    });

    it('says that a personal item does not open, and waits for no organization', async () => {
      const { t, hub } = await vaultWorld();
      names(t);
      await hub.add(ITEM, {
        author: await actor('vault ui stranger'),
        row: { policy: { wgs: [t.wg], tasks: null, tools: null } },
      });
      const reads = heldReads(t);
      mount(t, WORKGROUPS, `/w?item=${ITEM}`);
      await reads[0]!.go();
      expect(screen.getByTestId('vault.item.unverifiable')).toHaveAttribute('data-code', 'author_not_writer');
      expect(screen.getByTestId('vault.workgroups.intro')).toHaveTextContent('Item that cannot be opened');
      expect(within(screen.getByTestId('vault.workgroups.rows')).getAllByRole('listitem')).toHaveLength(1);
      expect(back()).toHaveAttribute('href', `${LIST}?collection=${encodeURIComponent(`cred:${t.me.id}`)}`);
      const { byId } = t.store.getState().orgs;
      act(() => t.store.update('orgs', (orgs) => ({ ...orgs, byId: { [t.org]: { ...byId[t.org]!, log: null } } })));
      expect(reads).toHaveLength(1);
      noSecret();
    });
  });

  it("names a policy's workgroups from the directory of the item's organization, in words otherwise, and offers only the workgroups its collection allows", async () => {
    // two workgroups of the organization the user has no explicit access to: one named in the directory, one not
    const OPS = '0190aaaa-0000-7000-8000-0000000000a1';
    const GONE = '0190bbbb-0000-7000-8000-0000000000a2';
    const PERSONAL = '0190f000-0000-7000-8000-0000000000c3';
    const policy = (wgs: string[]) => ({ policy: { wgs, tasks: null, tools: null } });
    const { t } = await page({
      seed: async (h, w) => {
        names(w, [[OPS, 'Ops']]);
        await h.add(PERSONAL, { row: policy([GONE]) });
        await h.add(ITEM, { scope: 'org', scopeId: w.org, row: policy([OPS, GONE]) });
        await h.add(ITEM2, { scope: 'wg', scopeId: w.wg, row: policy([w.wg]) });
      },
    });
    // a personal item's workgroup outside the user's release choices: no organization to name it from, words only
    await screen.findByTestId(`vault.item.${PERSONAL}`);
    choose(PERSONAL, 'details');
    expect(screen.getByTestId('vault.policy.summary')).toHaveTextContent('a workgroup (an organization)');
    const select = screen.getByTestId('vault.collection');
    fireEvent.change(select, { target: { value: `org:${t.org}` } });
    await screen.findByTestId(`vault.item.${ITEM}`);
    openDetails();
    const summary = screen.getByTestId('vault.policy.summary');
    expect(summary).toHaveTextContent('Ops (Acme)');
    expect(summary).toHaveTextContent('a workgroup (Acme)');
    choose(ITEM, 'policy');
    const form = screen.getByTestId('vault.policy');
    const offered = () =>
      [...form.querySelectorAll('[data-testid^="vault.policy.wg."]')].map((box) =>
        box.getAttribute('data-testid')!.slice('vault.policy.wg.'.length),
      );
    // an organization's collection: the organization's active workgroups and the ones the policy names already
    expect(offered()).toEqual([t.wg, OPS, GONE]);
    expect(within(form).getByTestId(`vault.policy.wg.${t.wg}`).closest('label')).toHaveTextContent('Main (Acme)');
    expect(within(form).getByTestId(`vault.policy.wg.${OPS}`).closest('label')).toHaveTextContent('Ops (Acme)');
    expect(within(form).getByTestId(`vault.policy.wg.${GONE}`).closest('label')).toHaveTextContent(
      'a workgroup (Acme)',
    );
    // never a part of an ID on the page (ADR-796 C9)
    for (const id of [OPS, GONE]) expect(document.body.textContent).not.toContain(id.slice(0, 8));
    fireEvent.click(within(form).getByTestId('vault.policy.cancel'));
    // a workgroup's collection: its own workgroup only
    fireEvent.change(select, { target: { value: `wg:${t.wg}` } });
    await screen.findByTestId(`vault.item.${ITEM2}`);
    choose(ITEM2, 'policy');
    expect(
      [...screen.getByTestId('vault.policy').querySelectorAll('[data-testid^="vault.policy.wg."]')].map((box) =>
        box.getAttribute('data-testid'),
      ),
    ).toEqual([`vault.policy.wg.${t.wg}`]);
  });

  it('offers in a policy only the workgroups the rule of its collection allows', () => {
    const meta = (scope: 'cred' | 'org' | 'wg', wgs: string[]) => ({
      scope,
      scopeId: 'own',
      policy: { wgs, tasks: null, tools: null },
    });
    const releasable = ['mine', 'other-org'];
    const orgWorkgroups = ['a', 'b'];
    expect(policyChoices(meta('wg', []), releasable, orgWorkgroups)).toEqual(['own']);
    expect(policyChoices(meta('wg', ['own']), releasable, orgWorkgroups)).toEqual(['own']);
    expect(policyChoices(meta('org', ['old']), releasable, orgWorkgroups)).toEqual(['a', 'b', 'old']);
    expect(policyChoices(meta('cred', ['mine']), releasable, orgWorkgroups)).toEqual(['mine', 'other-org']);
  });

  it('says so when the user may name no workgroup in a policy', async () => {
    await page({
      seed: async (h, t) => {
        await h.add(ITEM);
        setProfile(t.store, { orgs: [], settings: { model_access: 'auto', model_id: null, locale: 'en' } });
      },
    });
    await screen.findByTestId(`vault.item.${ITEM}`);
    choose(ITEM, 'policy');
    expect(screen.getByTestId('vault.policy.no-wgs')).toHaveTextContent('no workgroup');
  });

  it('releases a login without the confirmation per session and shows a release without it', async () => {
    const { hub } = await page({
      seed: (h, t) =>
        h
          .add(ITEM, {
            row: {
              vm: { task_id: TASK, until: '2026-11-21T14:00:00.000Z', set_by: t.me.id, confirm: false, sessions: [] },
            },
          })
          .then(() => undefined),
    });
    await screen.findByTestId(`vault.item.${ITEM}`);
    choose(ITEM, 'details');
    expect(screen.getByTestId('vault.vm.summary')).toHaveTextContent('Without a confirmation per session');
    choose(ITEM, 'vm');
    expect(screen.queryByTestId('vault.vm.confirm')).toBeNull();
    fireEvent.change(screen.getByTestId('vault.vm.task'), { target: { value: TASK } });
    fireEvent.click(screen.getByTestId('vault.vm.save'));
    await waitFor(() => expect(hub.writes.at(-1)!.body).toEqual({ task_id: TASK, minutes: 480, confirm: false }));
  });

  it('shows the items of a workgroup by name, without a reveal, and of the organization', async () => {
    const { t, hub } = await page({
      seed: async (h, w) => {
        names(w);
        await h.add(ITEM, {
          scope: 'wg',
          scopeId: w.wg,
          kind: 'secure_note',
          body: { name: 'Team note', fields: { text: SECRET } },
        });
      },
    });
    await screen.findByTestId('vault.empty');
    const select = screen.getByTestId('vault.collection');
    await waitFor(() => expect(within(select).getByRole('group', { name: 'Acme' })).toBeInTheDocument());
    expect(within(select).getByRole('option', { name: 'Workgroup Main' })).toBeInTheDocument();
    expect(within(select).getByRole('option', { name: 'Organization Acme' })).toBeInTheDocument();
    fireEvent.change(select, { target: { value: `wg:${t.wg}` } });
    const card = await screen.findByTestId(`vault.item.${ITEM}`);
    expect(screen.getByTestId('vault.section')).toHaveAttribute('data-collection', 'wg');
    expect(screen.getByTestId('vault.collection.about')).toHaveTextContent('Everyone who reads this collection');
    fireEvent.click(screen.getByTestId('vault.collection.info'));
    expect(screen.getByTestId('vault.collection.info.text')).toHaveTextContent('The policy of an item decides');
    fireEvent.click(screen.getByTestId('vault.collection.info.close'));
    expect(within(card).getByTestId('vault.item.kind')).toHaveTextContent('Secure note');
    fireEvent.click(screen.getByTestId(`vault.actions.${ITEM}.more`));
    expect(within(screen.getByTestId(`vault.actions.${ITEM}.menu`)).queryByTestId('vault.item.reveal')).toBeNull();
    fireEvent.change(select, { target: { value: `org:${t.org}` } });
    expect(await screen.findByTestId('vault.empty')).toBeVisible();
    expect(screen.getByTestId('vault.section')).toHaveAttribute('data-collection', 'org');
    expect(hub.rows.size).toBe(1);
    noSecret();
  });

  it('names collections in words before the names are read, and offers nothing to change where the user only reads', async () => {
    const { t } = await page({
      member: true,
      seed: (h, w) =>
        h
          .add(ITEM, { scope: 'org', scopeId: w.org, author: w.ada, key: h.scopeKey('org', w.org, 1) })
          .then(() => undefined),
    });
    await screen.findByTestId('vault.empty');
    const select = screen.getByTestId('vault.collection');
    expect(within(select).getByRole('option', { name: 'Organization An organization' })).toBeInTheDocument();
    expect(within(select).getByRole('option', { name: 'Workgroup a workgroup' })).toBeInTheDocument();
    fireEvent.change(select, { target: { value: `org:${t.org}` } });
    const card = await screen.findByTestId(`vault.item.${ITEM}`);
    expect(screen.getByTestId('vault.collection.about')).toHaveTextContent('only its writers');
    expect(screen.queryByTestId('vault.form')).toBeNull();
    // without the card "Add an item" the items take the whole width: no grid of two columns (#2269)
    expect(screen.queryByTestId('vault.add.card')).toBeNull();
    expect(screen.getByTestId('vault.section')).not.toHaveClass('lg:grid');
    expect(screen.getByTestId('vault.section')).not.toHaveClass('lg:grid-cols-2');
    // the row menu holds only "Details" for a reader: nothing to change, nothing to revoke
    fireEvent.click(within(card).getByTestId(`vault.actions.${ITEM}.more`));
    const menu = within(card).getByTestId(`vault.actions.${ITEM}.menu`);
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((item) => item.dataset.action),
    ).toEqual(['details']);
  });

  it('names an item that does not open with its code and offers only to revoke it', async () => {
    const stranger = await actor('vault ui stranger');
    await page({ seed: (h) => h.add(ITEM, { author: stranger }).then(() => undefined) });
    const card = await screen.findByTestId(`vault.item.${ITEM}`);
    expect(card).toHaveAttribute('data-status', 'unverifiable');
    expect(within(card).getByRole('heading')).toHaveTextContent('Item that cannot be opened');
    expect(within(card).getByTestId('vault.item.unverifiable')).toHaveAttribute('data-code', 'author_not_writer');
    expect(within(card).queryByTestId('vault.item.edit')).toBeNull();
    fireEvent.click(screen.getByTestId(`vault.actions.${ITEM}.more`));
    const menu = screen.getByTestId(`vault.actions.${ITEM}.menu`);
    expect(within(menu).queryByTestId('vault.item.reveal')).toBeNull();
    expect(within(menu).queryByTestId('vault.item.vm')).toBeNull();
    expect(within(menu).getByTestId('vault.item.revoke')).toBeVisible();
  });

  it('puts an item that does not open behind the named ones of the full list', async () => {
    const stranger = await actor('vault ui stranger');
    const { router } = await page({
      seed: async (h) => {
        await h.add(TWELVE[0]!, { body: { ...LOGIN, name: 'Beta' } });
        await h.add(ITEM, { author: stranger });
        await h.add(TWELVE[1]!, { body: { ...LOGIN, name: 'Alpha' } });
      },
    });
    await act(() => router.navigate(`/settings/connections/vault?collection=&sort=name`));
    const rows = await screen.findByTestId('vault.all.rows');
    await waitFor(() => expect(rows).toHaveAttribute('data-total', '3'));
    expect(screen.getByTestId(`vault.item.${ITEM}`)).toHaveAttribute('data-status', 'unverifiable');
    const order = [...rows.querySelectorAll('[data-testid^="vault.item."][data-status]')];
    expect(order.map((item) => item.getAttribute('data-testid'))).toEqual(
      [TWELVE[1]!, TWELVE[0]!, ITEM].map((id) => `vault.item.${id}`),
    );
  });

  it('lists the first ten items and the rest on request', async () => {
    const { t, hub, router } = await page({
      seed: async (h, w) => {
        await seedTwelve(h);
        h.rows.get(TWELVE[0]!)!.revokedAt = '2026-11-21T12:00:00.000Z';
        h.rows.get(TWELVE[1]!)!.vm = {
          task_id: TASK,
          until: '2099-01-01T00:00:00.000Z',
          set_by: w.me.id,
          confirm: false,
          sessions: [],
        };
      },
    });
    // the calm landing page (ADR-796): the hub's figures of the collection (`counts` of the list answer, counted by the
    // hub, never by the browser) and the first three items, "Show all 12" to the sub-page
    const list = await screen.findByTestId('vault.items');
    expect(list.children).toHaveLength(10);
    expect(screen.getByTestId('vault.count')).toHaveTextContent('12');
    expect(screen.getByTestId('vault.revoked-count')).toHaveTextContent('1 revoked');
    // no figure the browser computes from its clock: a VM release stays in the item's details
    expect(screen.queryByTestId('vault.overview.figure.vm')).toBeNull();
    expect(screen.queryByTestId('vault.overview.figures')).toBeNull();
    const all = screen.getByTestId('vault.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    // the page reads the items it shows and no further one
    expect(hub.lists.every((target) => target.endsWith('&limit=10'))).toBe(true);
    expect(all).toHaveAttribute('href', `/settings/connections/vault?collection=cred%3A${t.me.id}`);
    fireEvent.click(all);
    // the full list: every item in the windowed list `settings.vault`, the first window and the rest on request
    const rows = await screen.findByTestId('vault.all.rows');
    expect(hub.lists.at(-1)).toContain('&limit=200');
    expect(rows.closest('[data-list]')).toHaveAttribute('data-list', 'settings.vault');
    expect(rows).toHaveAttribute('data-total', '12');
    expect(screen.getByTestId('vault.all.collection')).toHaveTextContent('Personal');
    expect(screen.getByTestId('vault.all.count')).toHaveTextContent('12');
    // the names are sealed: the browser orders by them
    const names = () =>
      [...screen.getByTestId('vault.all.rows').children].map((row) => /Item \d+/.exec(row.textContent!)![0]);
    await waitFor(() => expect(names().slice(0, 4)).toEqual(['Item 0', 'Item 1', 'Item 2', 'Item 3']));
    fireEvent.change(screen.getByTestId('vault.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(names().slice(0, 4)).toEqual(['Item 0', 'Item 1', 'Item 10', 'Item 11']));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'seventh' } });
    await waitFor(() => expect(screen.getByTestId('vault.all.rows').children).toHaveLength(1));
    expect(screen.getByTestId(`vault.item.${TWELVE[7]}`)).toBeVisible();
    noSecret();
    // the way back leads to the vault's page, the tab "Vault" (the same address without a collection)
    fireEvent.click(screen.getByTestId('vault.all.back'));
    expect(router.state.location.pathname).toBe('/settings/connections/vault');
    expect(router.state.location.search).toBe('');
  });

  it("shows the hub's figures of the collection, not a count of the items the browser read", async () => {
    await page({
      seed: async (h) => {
        await seedTwelve(h);
        h.counts = { items: 4321, revoked: 17 };
      },
    });
    await screen.findByTestId('vault.items');
    expect(screen.getByTestId('vault.count')).toHaveTextContent('4,321');
    expect(screen.getByTestId('vault.revoked-count')).toHaveTextContent('17 revoked');
    expect(screen.getByTestId('vault.overview.show-all')).toHaveTextContent('Show all 4,321');
  });

  it('keeps the rows, their count and the cards of the full list while it reads them again after an action', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2);
    mount(t, ROUTES, '/settings/connections/vault?all');
    await screen.findByTestId(`vault.item.${ITEM2}`);
    // the next read of the list waits until the test lets it go
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const list = hub.list.bind(hub);
    hub.list = (async (target: string) => {
      await gate;
      return list(target);
    }) as never;
    choose(ITEM, 'policy');
    fireEvent.click(screen.getByTestId('vault.policy.save'));
    await waitFor(() => expect(hub.writes.some((write) => write.target.endsWith('/policy'))).toBe(true));
    await waitFor(() => expect(screen.queryByTestId('vault.policy')).toBeNull());
    // the re-read is pending: the list, its count and the other card stay, with no load state in their place
    expect(screen.getByTestId('vault.all.rows').children).toHaveLength(2);
    expect(screen.getByTestId('vault.all.count')).toHaveTextContent('2');
    expect(screen.queryByTestId('vault.items-loading')).toBeNull();
    choose(ITEM2, 'revoke');
    expect(within(screen.getByTestId(`vault.item.${ITEM2}`)).getByTestId('vault.revoke')).toBeVisible();
    await act(async () => release());
    await waitFor(() => expect(hub.rows.get(ITEM)!.policy).toMatchObject({ wgs: [] }));
    expect(screen.getByTestId('vault.all.rows').children).toHaveLength(2);
    expect(within(screen.getByTestId(`vault.item.${ITEM2}`)).getByTestId('vault.revoke')).toBeVisible();
  });

  it('starts a read of its own for a second action during a re-read and shows both changes', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2);
    mount(t, ROUTES, '/settings/connections/vault?all');
    await screen.findByTestId(`vault.item.${ITEM2}`);
    // the next read of the list waits until the test lets it go; later reads answer at once
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const list = hub.list.bind(hub);
    let reads = 0;
    hub.list = (async (target: string) => {
      reads += 1;
      if (reads === 1) await gate;
      return list(target);
    }) as never;
    const card = (id: string) => within(screen.getByTestId(`vault.item.${id}`));
    // first action: revoke one item (its re-read is held)
    choose(ITEM, 'revoke');
    fireEvent.click(card(ITEM).getByTestId('vault.revoke.yes'));
    await waitFor(() => expect(reads).toBe(1));
    expect(screen.getByTestId('vault.all.rows').children).toHaveLength(2);
    // second action during that re-read: revoke the other item
    choose(ITEM2, 'revoke');
    fireEvent.click(card(ITEM2).getByTestId('vault.revoke.yes'));
    await waitFor(() => expect(reads).toBe(2));
    expect(screen.getByTestId('vault.all.rows').children).toHaveLength(2);
    expect(screen.queryByTestId('vault.items-loading')).toBeNull();
    // the second read shows both revocations; the held, older answer that arrives later is discarded
    expect(await card(ITEM2).findByTestId('vault.item.revoked')).toBeVisible();
    expect(card(ITEM).getByTestId('vault.item.revoked')).toBeVisible();
    await act(async () => release());
    expect(card(ITEM).getByTestId('vault.item.revoked')).toBeVisible();
    expect(card(ITEM2).getByTestId('vault.item.revoked')).toBeVisible();
    expect(screen.getByTestId('vault.all.rows').children).toHaveLength(2);
    expect(reads).toBe(2);
  });

  it('discards an older answer that lands after the next action and before the next render', async () => {
    const { t, hub } = await vaultWorld();
    await hub.add(ITEM);
    await hub.add(ITEM2);
    mount(t, ROUTES, '/settings/connections/vault?all');
    await screen.findByTestId(`vault.item.${ITEM2}`);
    // the first re-read takes the list at once and then waits until the test lets it go; later reads answer at once
    let releaseRead = () => {};
    const readGate = new Promise<void>((resolve) => {
      releaseRead = resolve;
    });
    const list = hub.list.bind(hub);
    let reads = 0;
    hub.list = (async (target: string) => {
      reads += 1;
      const answer = list(target);
      if (reads === 1) await readGate;
      return answer;
    }) as never;
    const card = (id: string) => within(screen.getByTestId(`vault.item.${id}`));
    choose(ITEM, 'revoke');
    fireEvent.click(card(ITEM).getByTestId('vault.revoke.yes'));
    await waitFor(() => expect(reads).toBe(1));
    // the second revocation's write waits as well
    let releaseWrite = () => {};
    const writeGate = new Promise<void>((resolve) => {
      releaseWrite = resolve;
    });
    const handle = hub.handle.bind(hub);
    hub.handle = ((method: string, id: string, rest: string, body: Record<string, unknown>) =>
      method === 'POST'
        ? writeGate.then(() => handle(method, id, rest, body))
        : handle(method, id, rest, body)) as never;
    choose(ITEM2, 'revoke');
    fireEvent.click(card(ITEM2).getByTestId('vault.revoke.yes'));
    // the write and read A are let go in one act: read A's answer (without the second revocation) lands after the
    // write's reload and before React renders, and is discarded; the read of the reload shows both
    const settle = async () => {
      for (let round = 0; round < 40; round += 1) await new Promise((resolve) => setTimeout(resolve, 5));
    };
    await act(async () => {
      releaseWrite();
      await settle();
      releaseRead();
      await settle();
    });
    await waitFor(() => expect(reads).toBe(2));
    expect(await card(ITEM2).findByTestId('vault.item.revoked')).toBeVisible();
    expect(card(ITEM).getByTestId('vault.item.revoked')).toBeVisible();
    expect(hub.rows.get(ITEM2)!.revokedAt).not.toBeNull();
  });

  it('shows the full list of a workgroup the address names, and the personal one for an unknown name', async () => {
    const { t, hub } = await vaultWorld();
    names(t);
    await hub.add(ITEM, {
      scope: 'wg',
      scopeId: t.wg,
      kind: 'secure_note',
      body: { name: 'Team note', fields: { text: 'x' } },
    });
    // an item without a purpose and one that does not open (no name either) are searched by what they have
    await hub.add(ITEM2, { scope: 'wg', scopeId: t.wg, author: await actor('vault ui stranger 2') });
    mount(t, ROUTES, `/settings/connections/vault?collection=wg%3A${t.wg}`);
    expect(await screen.findByTestId(`vault.item.${ITEM}`)).toBeVisible();
    await waitFor(() => expect(screen.getByTestId('vault.all.collection')).toHaveTextContent('Workgroup Main'));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'team' } });
    await waitFor(() => expect(screen.getByTestId('vault.all.rows').children).toHaveLength(1));
    expect(screen.queryByTestId(`vault.item.${ITEM2}`)).toBeNull();
  });

  it('names an organization and a workgroup in words on the full list before their names are read', async () => {
    const { t } = await vaultWorld();
    mount(t, ROUTES, `/settings/connections/vault?collection=org%3A${t.org}`);
    expect(await screen.findByTestId('vault.empty')).toHaveTextContent('No item in this collection yet.');
    expect(screen.getByTestId('vault.all.collection')).toHaveTextContent('Organization An organization');
  });

  it('names a workgroup in words on the full list before its name is read', async () => {
    const { t } = await vaultWorld();
    mount(t, ROUTES, `/settings/connections/vault?collection=wg%3A${t.wg}`);
    expect(await screen.findByTestId('vault.empty')).toBeVisible();
    expect(screen.getByTestId('vault.all.collection')).toHaveTextContent('Workgroup a workgroup');
  });

  it('shows the loading and the failure of the full list, and the personal collection for an unknown one', async () => {
    const { t, hub } = await vaultWorld();
    hub.failList = new HubError('unavailable', 503);
    mount(t, ROUTES, '/settings/connections/vault?collection=wg%3Aunknown');
    expect(screen.getByTestId('vault.items-loading')).toBeVisible();
    expect(await screen.findByTestId('vault.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('vault.all.collection')).toHaveTextContent('Personal');
    hub.failList = null;
    await hub.add(ITEM);
    fireEvent.click(screen.getByTestId('vault.retry'));
    expect(await screen.findByTestId(`vault.item.${ITEM}`)).toBeVisible();
  });

  it('asks to sign in on the full list without a user', async () => {
    const { t } = await vaultWorld();
    mount({ ...t, store: createStore() } as never, ROUTES, '/settings/connections/vault?all');
    expect(screen.getByTestId('vault.signed-out')).toBeVisible();
  });

  it('reads the personal collection when the chosen one leaves the collections, never shows the old items', async () => {
    const { t } = await page({
      seed: async (h, w) => {
        await h.add(ITEM, {
          scope: 'wg',
          scopeId: w.wg,
          kind: 'secure_note',
          body: { name: 'Team note', fields: { text: 'x' } },
        });
        await h.add(ITEM2);
      },
    });
    await ready();
    fireEvent.change(screen.getByTestId('vault.collection'), { target: { value: `wg:${t.wg}` } });
    expect(await screen.findByTestId(`vault.item.${ITEM}`)).toBeVisible();
    expect(screen.getByTestId('vault.section')).toHaveAttribute('data-collection', 'wg');
    // the organization's log is blocked: its workgroup is no collection of the user any more
    act(() => blockOrg(t.store, t.org, { code: 'log_fork', evidence: {} } as never));
    expect(screen.getByTestId('vault.section')).toHaveAttribute('data-collection', 'cred');
    expect(screen.queryByTestId(`vault.item.${ITEM}`)).toBeNull();
    expect(await screen.findByTestId(`vault.item.${ITEM2}`)).toBeVisible();
    expect(screen.queryByTestId(`vault.item.${ITEM}`)).toBeNull();
  });

  it('reports a list that cannot be read and reads it again', async () => {
    const { hub } = await page({
      seed: async (h) => {
        h.failList = new HubError('unavailable', 503);
      },
    });
    expect(await screen.findByTestId('vault.failed')).toHaveAttribute('data-code', 'unavailable');
    hub.failList = null;
    await hub.add(ITEM2);
    fireEvent.click(screen.getByTestId('vault.retry'));
    expect(await screen.findByTestId(`vault.item.${ITEM2}`)).toBeVisible();
  });

  it('asks to sign in without a user', async () => {
    const { t } = await vaultWorld();
    const bare = { ...t, store: createStore() };
    mount(bare as never, [{ path: '/s', element: <VaultSection /> }], '/s');
    expect(screen.getByTestId('vault.signed-out')).toHaveTextContent('Sign in to see your vault.');
  });

  it('speaks German', async () => {
    await page({ locale: 'de', seed: (h) => h.add(ITEM).then(() => undefined) });
    const card = await screen.findByTestId(`vault.item.${ITEM}`);
    expect(within(card).getByTestId('vault.item.kind')).toHaveTextContent('Anmeldung');
    expect(within(card).getByTestId('vault.item.facts')).toHaveTextContent('Version 1');
    expect(screen.getByTestId('vault.add')).toHaveTextContent('Eintrag hinzufügen');
    await act(async () => undefined);
  });
});

describe('WorkgroupLabel (shared, ReleaseChoice.tsx)', () => {
  it("names a workgroup with its organization, by the start of its ID where a name is not known, or by the caller's words", async () => {
    const OTHER = '0190cccc-0000-7000-8000-0000000000a3';
    const { t } = await vaultWorld();
    names(t);
    const format = (workgroup: string, org: string) => `${workgroup} @ ${org}`;
    const words = { workgroup: 'a workgroup', org: 'an organization' };
    const label = (id: string, org: string | undefined, unknown?: typeof words) => {
      const wg = id.startsWith('known') ? t.wg : OTHER;
      return (
        <p data-testid={id}>
          <WorkgroupLabel org={org} wg={wg} format={format} {...(unknown === undefined ? {} : { unknown })} />
        </p>
      );
    };
    mount(
      t,
      [
        {
          path: '/s',
          element: (
            <>
              {label('known', t.org)}
              {label('unnamed', t.org)}
              {label('outside', undefined)}
              {label('known-words', t.org, words)}
              {label('unnamed-words', t.org, words)}
              {label('outside-words', undefined, words)}
            </>
          ),
        },
      ],
      '/s',
    );
    // without words (its callers outside the vault, unchanged): the start of the ID where no name is known (#963)
    expect(screen.getByTestId('known')).toHaveTextContent('Main @ Acme');
    expect(screen.getByTestId('unnamed')).toHaveTextContent('0190cccc @ Acme');
    expect(screen.getByTestId('outside')).toHaveTextContent(/^0190cccc$/);
    // with words: the names where known, the words otherwise, never a part of the ID
    expect(screen.getByTestId('known-words')).toHaveTextContent('Main @ Acme');
    expect(screen.getByTestId('unnamed-words')).toHaveTextContent(/^a workgroup @ Acme$/);
    expect(screen.getByTestId('outside-words')).toHaveTextContent(/^a workgroup @ an organization$/);
    await act(async () => undefined);
  });
});
