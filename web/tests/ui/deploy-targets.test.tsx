// The deploy targets of a workgroup in its settings in jsdom (ADR-849 section 4, `ui/release/DeployTargetsSection.tsx`)
// against the simulated routes (the hub serves them without a switch): a writer checks a draft, compares the three
// fingerprints before anything is stored, stores the target and sees the reader line to install; every target with its
// fingerprints, reader line and people to ask; the people to ask in the shared searchable picker; a retirement behind
// the confirmation; every failure in words; a reader of the workgroup gets no control.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { b64uEncode } from '../../src/core/encoding/b64u';
import { uuid7 } from '../../src/core/encoding/ids';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { DeployTargetsSection } from '../../src/ui/release/DeployTargetsSection';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { TargetsHub } from '../core/deploy/targets-hub';
import { device } from '../core/deploy/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

afterEach(() => cleanup());

async function setup() {
  const t = await taskWorld();
  const hub = new TargetsHub(t.client, t.wg, t.me.id);
  return { t, hub, one: await device() };
}

function show(t: TaskWorld, writer = true, members: readonly string[] = [t.me.id]) {
  const app = appStandIn({ store: t.store, tasks: t.context, userId: t.me.id, config: {} });
  return render(
    <MemoryRouter>
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <DeployTargetsSection org={t.org} wg={t.wg} writer={writer} members={members} />
        </I18nProvider>
      </AppEnvProvider>
    </MemoryRouter>,
  );
}

const section = () => screen.getByTestId('release.targets');
const type = (name: string, value: string) =>
  fireEvent.change(screen.getByTestId(`release.targets.field.${name}`), { target: { value } });

function fill(one: Awaited<ReturnType<typeof device>>) {
  type('label', 'Agent hub PRD');
  type('repository', 'DFXswiss/agent');
  type('target', 'agent-core/agent-hub');
  type('deviceSig', one.line);
  type('deviceKem', b64uEncode(one.kem.publicKey));
}

describe('the deploy targets section', () => {
  it('creates a target after the fingerprints were shown, lists it and retires it', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    // a field the gate would refuse
    fill(one);
    type('target', 'Agent/Hub');
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.create.failed')).toHaveTextContent('not in the form'),
    );
    type('target', 'agent-core/agent-hub');
    // the people to ask: chosen and chosen again
    const ask = screen.getByTestId('release.targets.field.ask');
    fireEvent.click(ask);
    fireEvent.click(ask);
    fireEvent.click(ask);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.prepared')).toBeVisible());
    expect(screen.getByTestId('release.targets.prepared.fp.device_sig')).toHaveTextContent(/^SHA256:/);
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/deploy-targets`)).toHaveLength(0);
    // back to the form, then check again and store
    fireEvent.click(screen.getByTestId('release.targets.back'));
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.created_notice')).toBeVisible());
    const item = screen.getByTestId('release.targets.item');
    expect(item).toHaveAttribute('data-retired', 'false');
    expect(within(item).getByTestId('release.targets.what')).toHaveTextContent(
      'DFXswiss/agent · agent-core/agent-hub · prd · main',
    );
    expect(within(item).getByTestId('release.targets.reader_line')).toHaveTextContent(hub.rows[0]!.reader_kem);
    expect(within(item).getAllByTestId('release.targets.person')).toHaveLength(1);
    expect(hub.rows[0]!.ask).toEqual([t.me.id]);
    // a second target, newest first
    fill(one);
    type('label', 'Second');
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getAllByTestId('release.targets.item')).toHaveLength(2));
    // retire the newest, a refusal first
    const newest = hub.rows[0]!.id;
    t.client.on(`POST /v1/deploy-targets/${newest}/retire`, () => {
      throw new HubError('forbidden', 403);
    });
    const retire = () => {
      fireEvent.click(screen.getAllByTestId('release.targets.retire.actions.more')[0]!);
      fireEvent.click(screen.getByTestId('release.targets.retire'));
      fireEvent.click(screen.getByTestId('release.targets.retire.confirm.confirm'));
    };
    retire();
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.retire.failed')).toHaveAttribute('data-code', 'forbidden'),
    );
    hub.serve(newest);
    retire();
    await waitFor(() =>
      expect(screen.getAllByTestId('release.targets.item').map((row) => row.dataset.retired)).toEqual([
        'true',
        'false',
      ]),
    );
    expect(screen.getAllByTestId('release.targets.state')[0]).toHaveTextContent('Retired');
    expect(screen.getAllByTestId('release.targets.retire.actions.more')).toHaveLength(1);
  });

  it('keeps a retirement when an older read of the list answers after it', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    const route = `GET /v1/workgroups/${t.wg}/deploy-targets`;
    const list = t.client.routes.get(route)!;
    let answer: (value: unknown) => void = () => undefined;
    const late = new Promise((resolve) => {
      answer = resolve;
    });
    // the read after the creation hangs
    t.client.on(route, () => late);
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.item')).toBeVisible());
    await waitFor(() => expect(t.client.of(route)).toHaveLength(2));
    const before = structuredClone(hub.rows);
    t.client.on(route, list);
    fireEvent.click(screen.getByTestId('release.targets.retire.actions.more'));
    fireEvent.click(screen.getByTestId('release.targets.retire'));
    fireEvent.click(screen.getByTestId('release.targets.retire.confirm.confirm'));
    await waitFor(() => expect(screen.getByTestId('release.targets.state')).toHaveTextContent('Retired'));
    await waitFor(() => expect(t.client.of(route)).toHaveLength(3));
    await act(async () => {
      answer({ targets: before, more: false, total: 1 });
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(screen.getByTestId('release.targets.state')).toHaveTextContent('Retired');
  });

  it('shows the newest ten targets and ten people to ask, each with one link to all of them', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.item')).toBeVisible());
    expect(screen.queryByTestId('release.targets.first.show-all')).toBeNull();
    cleanup();
    const [row] = hub.rows;
    const people = Array.from({ length: 12 }, (_, n) => uuid7(Date.UTC(2026, 11, 1) + n));
    const retired_at = '2026-12-19T10:00:00.000Z';
    for (let index = 0; index < 11; index += 1) {
      hub.rows.push({ ...row!, id: uuid7(Date.UTC(2026, 10, 1) + index), retired_at });
    }
    row!.ask = people;
    show(t);
    const all = await screen.findByTestId('release.targets.first.show-all');
    expect(all).toHaveAttribute('data-total', '12');
    expect(all).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings/deploy-targets`);
    expect(screen.getAllByTestId('release.targets.item')).toHaveLength(10);
    const asked = t.client.of(`GET /v1/workgroups/${t.wg}/deploy-targets`).map((call) => call.target.split('?')[1]);
    expect(new Set(asked)).toEqual(new Set(['limit=10&total=true&people=10']));
    const first = within(screen.getAllByTestId('release.targets.item')[0]!);
    expect(first.getAllByTestId('release.targets.person')).toHaveLength(10);
    const link = first.getByTestId('release.targets.ask.first.show-all');
    expect(link).toHaveAttribute('data-total', '12');
    expect(link).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings/deploy-targets/${row!.id}/people`);
    // a change of the people begins with every one of them, not with the ten of the row
    const whole = `GET /v1/deploy-targets/${row!.id}`;
    const reads = t.client.of(whole).length;
    const served = t.client.routes.get(whole)!;
    t.client.on(whole, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(first.getByTestId('release.targets.ask.change'));
    expect(await first.findByTestId('release.targets.ask.unread')).toBeVisible();
    expect(first.getByTestId('release.targets.ask.change')).toHaveTextContent('Try again');
    t.client.on(whole, served);
    fireEvent.click(first.getByTestId('release.targets.ask.change'));
    fireEvent.click(await first.findByTestId('release.targets.ask.save'));
    await waitFor(() => expect(row!.version).toBe(2));
    expect(row!.ask).toEqual(people);
    expect(t.client.of(whole).length).toBeGreaterThan(reads + 1);
  });

  it('says a failed store, and stores while the list could not be read', async () => {
    const { t, hub, one } = await setup();
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => {
      throw new HubError('unavailable', 503);
    });
    show(t, true, []);
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.failed')).toHaveAttribute('data-code', 'unavailable'),
    );
    expect(screen.queryByTestId('release.targets.field.ask')).toBeNull();
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    const route = `POST /v1/workgroups/${t.wg}/deploy-targets`;
    const stored = t.client.routes.get(route)!;
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.create.failed')).toHaveTextContent('was not stored'),
    );
    // the hub stores it, but its reply is lost: the same sealed request is sent again and answers the same ID
    t.client.on(route, (body, target) => {
      stored(body, target);
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(t.client.of(route)).toHaveLength(2));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeEnabled());
    t.client.on(route, stored);
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.created_notice')).toBeVisible());
    const bodies = t.client.of(route).map((call) => JSON.stringify(call.body));
    expect(new Set(bodies).size).toBe(1);
    expect(hub.rows).toHaveLength(1);
    // the list still says its failure; read again
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => ({ targets: hub.rows, more: false, total: 1 }));
    fireEvent.click(screen.getByTestId('release.targets.retry'));
    await waitFor(() => expect(section()).toHaveAttribute('data-status', 'ready'));
    expect(screen.getAllByTestId('release.targets.item')).toHaveLength(1);
  });

  it('changes the people to ask, and says a change somebody made meanwhile', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.item')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.ask.change'));
    const person = screen.getByTestId('release.targets.ask.person');
    fireEvent.click(person);
    fireEvent.click(person);
    fireEvent.click(person);
    fireEvent.click(screen.getByTestId('release.targets.ask.save'));
    await waitFor(() => expect(screen.getAllByTestId('release.targets.person')).toHaveLength(1));
    expect(hub.rows[0]!.ask).toEqual([t.me.id]);
    expect(hub.rows[0]!.version).toBe(2);
    // somebody else changed it meanwhile: the page read version 2, the hub holds 3
    hub.rows[0]!.version = 3;
    fireEvent.click(screen.getByTestId('release.targets.ask.change'));
    fireEvent.click(screen.getByTestId('release.targets.ask.person'));
    fireEvent.click(screen.getByTestId('release.targets.ask.save'));
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.ask.failed')).toHaveTextContent('changed the people to ask meanwhile'),
    );
    hub.client.on(`PUT /v1/deploy-targets/${hub.rows[0]!.id}/ask`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('release.targets.ask.save'));
    await waitFor(() => expect(screen.getByTestId('release.targets.ask.failed')).toHaveTextContent('were not changed'));
  });

  it('chooses the people to ask in the shared searchable picker, where Enter in the search never submits', async () => {
    const { t } = await setup();
    const others = Array.from({ length: 21 }, (_, n) => uuid7(Date.UTC(2026, 11, 1) + n));
    show(t, true, [t.me.id, ...others]);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    // more members than the picker shows: a search field and the note how many there are
    expect(screen.getAllByTestId('release.targets.field.ask')).toHaveLength(10);
    expect(screen.getByTestId('release.targets.field.ask.picker.more')).toBeVisible();
    const search = screen.getByTestId('release.targets.field.ask.picker.search');
    fireEvent.change(search, { target: { value: others[20]! } });
    const [last] = screen.getAllByTestId('release.targets.field.ask');
    expect(last).toHaveAttribute('data-person', others[20]);
    expect(screen.getByTestId('release.targets.field.ask.name')).toHaveTextContent(others[20]!);
    // Enter in the search narrows the list only; another key and Enter elsewhere are the browser's
    expect(fireEvent.keyDown(search, { key: 'Enter' })).toBe(false);
    expect(fireEvent.keyDown(search, { key: 'a' })).toBe(true);
    expect(fireEvent.keyDown(last!, { key: 'Enter' })).toBe(true);
    expect(screen.queryByTestId('release.targets.prepared')).toBeNull();
    expect(screen.queryByTestId('release.targets.field.ask.picker.chosen')).toBeNull();
    fireEvent.click(last!);
    expect(last).toBeChecked();
    // the chosen person stays named while the search hides the row, and stays chosen
    fireEvent.change(search, { target: { value: 'no such person' } });
    expect(screen.queryAllByTestId('release.targets.field.ask')).toHaveLength(0);
    expect(screen.getByTestId('release.targets.field.ask.picker.chosen')).toHaveTextContent(
      `Chosen (1): Name not known yet · ID: ${others[20]!}`,
    );
    fireEvent.change(search, { target: { value: others[20]! } });
    expect(screen.getByTestId('release.targets.field.ask')).toBeChecked();
  });

  it('lists a target whose record does not open and offers a reader no control', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.item')).toBeVisible());
    cleanup();
    hub.rows[0]!.record = null;
    hub.rows[0]!.ask = [];
    show(t, false);
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.unopened')).toHaveAttribute('data-code', 'header_invalid'),
    );
    expect(screen.getByTestId('release.targets.name')).toHaveTextContent('Deploy target without a readable name');
    expect(document.body.textContent).not.toContain(hub.rows[0]!.id);
    expect(screen.getByTestId('release.targets.ask')).toHaveTextContent('Nobody');
    expect(screen.getByTestId('release.targets.no_write')).toBeVisible();
    // one past the bound of the hub's count: more than that bound, never the number past it
    cleanup();
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => ({ targets: hub.rows, more: true, total: 201 }));
    show(t, false);
    expect(await screen.findByText('Show all, more than 200')).toHaveAttribute('data-over', '200');
    expect(screen.queryByTestId('release.targets.form')).toBeNull();
    expect(screen.queryByTestId('release.targets.retire.actions.more')).toBeNull();
  });

  it('links an active target to its open deploy request, and says when none waits or the read failed', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    // a new target: its mailbox is empty
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.request.none')).toHaveTextContent('No deploy waits'),
    );
    const id = hub.rows[0]!.id;
    const request = 'a'.repeat(64);
    const header = (kind: string, meta: Record<string, string>, n: number) => ({
      header: {
        v: 1,
        id: uuid7(Date.UTC(2026, 11, 19) + n),
        target: id,
        kind,
        ts: '2026-12-19T09:00:05.000Z',
        meta,
        enc_alg: 'HPKE-X25519-A256GCM',
      },
      boxes: {},
    });
    hub.append(id, header('proposal', { not_after: '2099-01-01T00:00:00Z', request }, 1));
    cleanup();
    show(t);
    const link = await screen.findByTestId('release.targets.request.link');
    expect(screen.getByTestId('release.targets.request')).toHaveAttribute('data-request', request);
    expect(link).toHaveAttribute('href', `/deploy/${id}/${request}`);
    expect(link).toHaveTextContent('Review and approve');
    // the device's later status names it deployed: no link
    hub.append(id, header('status', { deployed: request }, 2));
    cleanup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.request.none')).toBeVisible());
    // a read that stops before the newest entries decides nothing and says so
    t.client.on(`GET /v1/deploy-targets/${id}/entries`, (_body, target) => {
      const after = Number(new URLSearchParams(target.split('?')[1]).get('after'));
      return { entries: [], more: true, next: after };
    });
    cleanup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.request.cut')).toHaveTextContent('is not known'));
    expect(screen.queryByTestId('release.targets.request.none')).toBeNull();
    // a failed read in words; a retired target reads nothing
    t.client.on(`GET /v1/deploy-targets/${id}/entries`, () => {
      throw new HubError('unavailable', 503);
    });
    cleanup();
    show(t);
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.request.failed')).toHaveAttribute('data-code', 'unavailable'),
    );
    hub.rows[0]!.retired_at = '2026-12-19T10:00:00.000Z';
    cleanup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.item')).toHaveAttribute('data-retired', 'true'));
    expect(screen.queryByTestId('release.targets.request.failed')).toBeNull();
  });

  it('drops an open request read that comes after the section was left', async () => {
    const { t, hub, one } = await setup();
    show(t);
    await waitFor(() => expect(screen.getByTestId('release.targets.empty')).toBeVisible());
    fill(one);
    fireEvent.click(screen.getByTestId('release.targets.check'));
    await waitFor(() => expect(screen.getByTestId('release.targets.store')).toBeVisible());
    fireEvent.click(screen.getByTestId('release.targets.store'));
    await waitFor(() => expect(screen.getByTestId('release.targets.request.none')).toBeVisible());
    const route = `GET /v1/deploy-targets/${hub.rows[0]!.id}/entries`;
    let release: ((value: unknown) => void) | null = null;
    t.client.on(route, () => new Promise((resolve) => (release = resolve)));
    cleanup();
    const view = show(t);
    await waitFor(() => expect(release).not.toBeNull());
    view.unmount();
    release!({ entries: [], more: false, next: 0 });
    let fail: ((reason: unknown) => void) | null = null;
    t.client.on(route, () => new Promise((_r, reject) => (fail = reject)));
    const again = show(t);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    fail!(new HubError('unavailable', 503));
    await new Promise((resolve) => setTimeout(resolve, 10));
  });

  it('drops an answer that comes after the section was left', async () => {
    const { t } = await setup();
    let release: ((value: unknown) => void) | null = null;
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => new Promise((resolve) => (release = resolve)));
    const view = show(t);
    await waitFor(() => expect(release).not.toBeNull());
    view.unmount();
    release!({ targets: [] });
    let fail: ((reason: unknown) => void) | null = null;
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => new Promise((_r, reject) => (fail = reject)));
    const again = show(t);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    fail!(new HubError('unavailable', 503));
    await new Promise((resolve) => setTimeout(resolve, 10));
  });
});
