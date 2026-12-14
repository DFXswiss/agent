// The booking of a dedicated Mac by a workgroup in jsdom (ADR-1106): only while the hub has `mac_booking` on; a writer
// books it for an agent of the workgroup for at least the minimum period, sees the end, the minimum charge and the
// holder as the hub answered them, gives it to another agent and ends it once the minimum period passed; a refusal is
// shown in words; a reader sees the booking without a control; both languages name every text.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import de from '../../src/core/i18n/lazy/wg-settings.de.json';
import en from '../../src/core/i18n/lazy/wg-settings.en.json';
import { HubError } from '../../src/core/net/signedFetch';
import { setLog } from '../../src/core/store/slices/orgs';
import { parseView } from '../../src/core/wg-settings/macBooking';
import { routes } from '../../src/ui/screens/wg-settings/routes';
import { idOf } from '../core/log/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const FIRST = '0190f000-0000-7000-8000-0000000000a1';
const SECOND = '0190f000-0000-7000-8000-0000000000a2';
const ELSEWHERE = '0190f000-0000-7000-8000-0000000000a3';
const THIRD = '0190f000-0000-7000-8000-0000000000a4';
const BOOKING = '0190f000-0000-7000-8000-0000000000b1';
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const TASK = '0190f000-0000-7000-8000-0000000000c1';

const agent = (session: string, number: number, takes = true) => ({
  session_id: session,
  task_id: TASK,
  task_number: number,
  subagent: false,
  device_id: DEVICE,
  takes_mac: takes,
});

const AGENTS = [agent(FIRST, 41), agent(SECOND, 42), agent(ELSEWHERE, 43, false)];
const PRICES = { mac_hour_micro_usd: 864_000, minimum_charge_micro_usd: 20_736_000 };
const EMPTY = { booking: null, can_end: false, agents: AGENTS, hours: { minimum: 24, maximum: 168 }, ...PRICES };

/** Opens the menu of the booking's actions, where the end stands apart in its destructive group. */
function openActions() {
  fireEvent.click(screen.getByTestId('wg-settings.mac.actions.more'));
  return screen.getByTestId('wg-settings.mac.actions.destructive');
}

function booking(holder: string, minimumUntil = '2026-12-15T10:00:00.000Z', state = 'active') {
  return {
    booking_id: BOOKING,
    state,
    device_id: DEVICE,
    booked_by: null,
    minimum_hours: 24,
    created_at: '2026-12-14T10:00:00.000Z',
    started_at: state === 'pending' ? null : '2026-12-14T10:00:00.000Z',
    minimum_until: minimumUntil,
    ends_at: '2026-12-16T10:00:00.000Z',
    ended_at: null,
    ended_by: null,
    minimum_charged: state !== 'pending',
    holders: [
      {
        session_id: holder,
        task_id: TASK,
        assigned_by: null,
        assigned_at: '2026-12-14T10:00:00.000Z',
        unassigned_at: null,
        reason: null,
      },
    ],
  };
}

function on(t: TaskWorld, value = true) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { mac_booking: value } } as never,
    })),
  );
}

function page(t: TaskWorld, wg = t.wg) {
  t.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on(`GET /v1/workgroups/${wg}/logs`, () => ({
    released: false,
    set_by: null,
    set_at: null,
    configured: true,
    queries: [],
    next_before: null,
  }));
  t.client.on(`GET /v1/workgroups/${wg}/auto-merge`, () => ({
    enabled: false,
    identity_id: null,
    set_by: null,
    set_at: null,
  }));
  mount(t, routes as never, `/o/${t.org}/w/${wg}/settings`);
}

describe('the booking of a dedicated Mac', () => {
  it('lets a writer book the Mac for an agent, give it to another and see the hub’s figures', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    t.client.on(`GET ${path}`, () => EMPTY);
    t.client.on(`POST ${path}`, () => ({ ...EMPTY, booking: booking(SECOND, undefined, 'pending') }));
    page(t);
    expect(await screen.findByTestId('wg-settings.mac.none')).toHaveTextContent('no booked Mac');
    // the prices as the hub named them
    expect(screen.getByTestId('wg-settings.mac.prices')).toHaveTextContent('$20.74');
    expect(screen.getByTestId('wg-settings.mac.prices')).toHaveTextContent('$0.86');
    // only agents that can take the Mac are offered
    const choice = screen.getByTestId('wg-settings.mac.book.agent');
    expect(within(choice).getAllByRole('option')).toHaveLength(2);
    const hours = screen.getByTestId('wg-settings.mac.book.hours');
    expect(hours).toHaveValue(24);
    fireEvent.change(hours, { target: { value: '23' } });
    expect(screen.getByTestId('wg-settings.mac.book')).toBeDisabled();
    fireEvent.change(hours, { target: { value: '48' } });
    fireEvent.change(choice, { target: { value: SECOND } });
    fireEvent.click(screen.getByTestId('wg-settings.mac.book'));
    const state = await screen.findByTestId('wg-settings.mac.state');
    expect(state).toHaveAttribute('data-state', 'pending');
    expect(t.client.of(`POST ${path}`)[0]!.body).toEqual({ session_id: SECOND, hours: 48 });
    // the holder by its task's number; its session ID is no visible text, only behind "Copy ID"
    const shown = screen.getByTestId('wg-settings.mac.holder');
    expect(shown).toHaveTextContent('Task #42');
    expect(shown.textContent).not.toContain(SECOND.slice(-8));
    expect(within(shown).getByTestId('calm.copy-id')).toBeVisible();
    for (const option of within(choice).queryAllByRole('option')) expect(option.textContent).not.toMatch(/[0-9a-f]{8}/);
    expect(screen.getByTestId('wg-settings.mac.minimum-until')).toHaveTextContent('24 hours');
    expect(screen.getByTestId('wg-settings.mac.minimum-charge')).toHaveTextContent('$20.74');
    // the end is the destructive action of the shared group, set apart, and the hub does not allow it yet
    const destructive = openActions();
    const end = within(destructive).getByTestId('wg-settings.mac.end');
    expect(end).toHaveAttribute('data-destructive', 'true');
    expect(end).toBeDisabled();
    expect(screen.getByTestId('wg-settings.mac.end.hint')).toBeVisible();
    fireEvent.click(screen.getByTestId('wg-settings.mac.actions.more'));
    // give it to another agent of the device
    t.client.on(`PUT ${path}/holder`, () => ({ ...EMPTY, booking: booking(FIRST) }));
    const holder = screen.getByTestId('wg-settings.mac.assign.agent');
    expect(
      within(holder)
        .getAllByRole('option')
        .map((item) => item.getAttribute('value')),
    ).toEqual(['', FIRST]);
    fireEvent.change(holder, { target: { value: FIRST } });
    fireEvent.click(screen.getByTestId('wg-settings.mac.assign'));
    await waitFor(() => expect(screen.getByTestId('wg-settings.mac.holder')).toHaveTextContent('Task #41'));
    expect(t.client.of(`PUT ${path}/holder`)[0]!.body).toEqual({ booking_id: BOOKING, session_id: FIRST });
    // a refusal is shown in words
    t.client.on(`PUT ${path}/holder`, () => {
      throw new HubError('conflict', 409, { reason: 'other_device' });
    });
    fireEvent.change(screen.getByTestId('wg-settings.mac.assign.agent'), { target: { value: SECOND } });
    fireEvent.click(screen.getByTestId('wg-settings.mac.assign'));
    expect(await screen.findByTestId('wg-settings.mac.failed')).toHaveTextContent('another device');
  });

  it('sends only an agent of the hub’s current list after a refresh dropped the chosen one', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    const third = agent(THIRD, 44);
    const shrunk = [agent(FIRST, 41), third];
    let current: unknown = { ...EMPTY, agents: [...AGENTS, third] };
    t.client.on(`GET ${path}`, () => current);
    t.client.on(`POST ${path}`, () => ({ ...EMPTY, booking: booking(SECOND), can_end: true }));
    t.client.on(`POST ${path}/end`, () => {
      current = { ...EMPTY, agents: shrunk };
      return { booking: { ...booking(SECOND), state: 'ended', ended_at: '2026-12-15T11:00:00.000Z' } };
    });
    page(t);
    await screen.findByTestId('wg-settings.mac.none');
    // the booking form: SECOND is chosen and booked, the booking ends, and the next read no longer lists SECOND
    fireEvent.change(screen.getByTestId('wg-settings.mac.book.agent'), { target: { value: SECOND } });
    fireEvent.click(screen.getByTestId('wg-settings.mac.book'));
    await screen.findByTestId('wg-settings.mac.state');
    fireEvent.click(within(openActions()).getByTestId('wg-settings.mac.end'));
    fireEvent.click(await screen.findByTestId('wg-settings.mac.end.dialog.confirm'));
    await screen.findByTestId('wg-settings.mac.none');
    const choice = screen.getByTestId('wg-settings.mac.book.agent');
    expect(choice).toHaveValue(FIRST);
    t.client.on(`POST ${path}`, () => ({ ...EMPTY, agents: shrunk, booking: booking(FIRST), can_end: true }));
    fireEvent.click(screen.getByTestId('wg-settings.mac.book'));
    await screen.findByTestId('wg-settings.mac.state');
    expect(t.client.of(`POST ${path}`).map((call) => call.body)).toEqual([
      { session_id: SECOND, hours: 24 },
      { session_id: FIRST, hours: 24 },
    ]);
    // the move: THIRD is chosen, the next read (after an end the hub answered with a new booking) no longer lists it
    const holder = screen.getByTestId('wg-settings.mac.assign.agent');
    fireEvent.change(holder, { target: { value: THIRD } });
    expect(holder).toHaveValue(THIRD);
    current = { ...EMPTY, agents: [agent(FIRST, 41)], booking: booking(FIRST), can_end: true };
    t.client.on(`POST ${path}/end`, () => ({ booking: { ...booking(FIRST), state: 'ended' } }));
    fireEvent.click(within(openActions()).getByTestId('wg-settings.mac.end'));
    fireEvent.click(await screen.findByTestId('wg-settings.mac.end.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('wg-settings.mac.end.dialog')).toBeNull());
    await waitFor(() => expect(screen.getByTestId('wg-settings.mac.assign.agent')).toHaveValue(''));
    expect(screen.getByTestId('wg-settings.mac.assign')).toBeDisabled();
    expect(t.client.of(`PUT ${path}/holder`)).toHaveLength(0);
  });

  it('follows the hub’s answer whether the booking can end, never the clock', async () => {
    const t = await taskWorld();
    on(t);
    // the minimum period passed long ago by the clock, but the hub says no
    t.client.on(`GET /v1/workgroups/${t.wg}/mac-booking`, () => ({
      ...EMPTY,
      booking: booking(FIRST, '2020-01-01T00:00:00.000Z'),
      can_end: false,
    }));
    page(t);
    await screen.findByTestId('wg-settings.mac.state');
    expect(within(openActions()).getByTestId('wg-settings.mac.end')).toBeDisabled();
  });

  it('ends a booking once the hub allows it, after a confirmation in the danger tone', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    let current: unknown = { ...EMPTY, booking: booking(FIRST, '2020-01-01T00:00:00.000Z'), can_end: true };
    t.client.on(`GET ${path}`, () => current);
    t.client.on(`POST ${path}/end`, () => {
      const ended = {
        ...booking(FIRST, '2020-01-01T00:00:00.000Z'),
        state: 'ended',
        ended_at: '2026-12-15T11:00:00.000Z',
      };
      current = EMPTY;
      return { booking: { ...ended, ended_by: t.me.id } };
    });
    page(t);
    await screen.findByTestId('wg-settings.mac.state');
    expect(screen.queryByTestId('wg-settings.mac.end.hint')).toBeNull();
    const end = within(openActions()).getByTestId('wg-settings.mac.end');
    expect(end).toBeEnabled();
    fireEvent.click(end);
    // nothing is ended before the confirmation; cancelling ends nothing
    const dialog = await screen.findByTestId('wg-settings.mac.end.dialog');
    expect(within(dialog).getByTestId('wg-settings.mac.end.text')).toHaveTextContent('the Mac is erased');
    expect(within(dialog).getByTestId('wg-settings.mac.end.dialog.confirm').className).toContain('bg-red-800');
    expect(t.client.of(`POST ${path}/end`)).toHaveLength(0);
    fireEvent.click(within(dialog).getByTestId('wg-settings.mac.end.dialog.cancel'));
    expect(screen.queryByTestId('wg-settings.mac.end.dialog')).toBeNull();
    expect(t.client.of(`POST ${path}/end`)).toHaveLength(0);
    fireEvent.click(within(openActions()).getByTestId('wg-settings.mac.end'));
    fireEvent.click(await screen.findByTestId('wg-settings.mac.end.dialog.confirm'));
    expect(await screen.findByTestId('wg-settings.mac.none')).toBeVisible();
    expect(t.client.of(`POST ${path}/end`)[0]!.body).toEqual({ booking_id: BOOKING });
  });

  it('shows a reader the booking without a control, and nothing while the hub has it off', async () => {
    const t = await taskWorld({ member: true });
    const read = await idOf('wg mac-booking read');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: read, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: read, access: 'read' }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    on(t);
    t.client.on(`GET /v1/workgroups/${read}/mac-booking`, () => ({ ...EMPTY, booking: booking(FIRST) }));
    page(t, read);
    expect(await screen.findByTestId('wg-settings.mac.state')).toHaveAttribute('data-state', 'active');
    expect(screen.queryByTestId('wg-settings.mac.actions')).toBeNull();
    expect(screen.queryByTestId('wg-settings.mac.assign')).toBeNull();
    const off = await taskWorld();
    on(off, false);
    page(off);
    await screen.findAllByTestId('wg-settings.auto-merge.state');
    expect(off.client.of(`GET /v1/workgroups/${off.wg}/mac-booking`)).toHaveLength(0);
  });

  it('refuses an answer outside the contract and names every text in both languages', () => {
    expect(() => parseView({ ...EMPTY, agents: [{ ...AGENTS[0], takes_mac: 1 }] })).toThrow('response_invalid');
    expect(() => parseView({ ...EMPTY, booking: { ...booking(FIRST), state: 'odd' } })).toThrow('response_invalid');
    expect(() => parseView({ ...EMPTY, can_end: 'yes' })).toThrow('response_invalid');
    expect(parseView({ ...EMPTY, mac_hour_micro_usd: null }).macHourMicroUsd).toBeNull();
    const catalogs = [en, de] as Record<string, string>[];
    for (const catalog of catalogs) {
      for (const reason of ['exists', 'no_mac', 'other_device', 'booking_pending', 'minimum_not_passed']) {
        expect(catalog[`mac.${reason}`], reason).toBeTruthy();
      }
    }
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
  });
});
