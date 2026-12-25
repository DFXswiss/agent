// The booking of a dedicated Mac by a workgroup in jsdom (ADR-1106): only while the hub has `mac_booking` on; a writer
// books it for an agent of the workgroup for at least the minimum period, sees the end, the minimum charge and the
// holder as the hub answered them, gives it to another agent and ends it once the minimum period passed; a refusal is
// shown in words; a reader sees the booking without a control; both languages name every text.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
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
    holders_truncated: false,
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

  it('says that a booking pending on an agent’s request cannot be cancelled', async () => {
    const t = await taskWorld();
    on(t);
    const pending = { ...EMPTY, booking: booking(FIRST, undefined, 'pending'), can_end: false };
    t.client.on(`GET /v1/workgroups/${t.wg}/mac-booking`, () => pending);
    page(t);
    await screen.findByTestId('wg-settings.mac.state');
    const hint = screen.getByTestId('wg-settings.mac.end.hint');
    expect(hint).toHaveTextContent("An agent's request made this booking");
    expect(hint).toHaveTextContent('it ends with that request');
    const waiting = within(openActions()).getByTestId('wg-settings.mac.end');
    expect(waiting).toHaveTextContent('Cancel the booking');
    expect(waiting).toBeDisabled();
  });

  it('cancels a member’s booking that still waits for its box, after a confirmation', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    let current: unknown = { ...EMPTY, booking: booking(FIRST, undefined, 'pending'), can_end: true };
    t.client.on(`GET ${path}`, () => current);
    t.client.on(`POST ${path}/end`, () => {
      current = EMPTY;
      const voided = { ...booking(FIRST, undefined, 'pending'), state: 'void', ended_at: '2026-12-14T11:00:00.000Z' };
      return { booking: { ...voided, ended_by: t.me.id } };
    });
    page(t);
    await screen.findByTestId('wg-settings.mac.state');
    expect(screen.queryByTestId('wg-settings.mac.end.hint')).toBeNull();
    fireEvent.click(within(openActions()).getByTestId('wg-settings.mac.end'));
    const dialog = await screen.findByTestId('wg-settings.mac.end.dialog');
    expect(dialog).toHaveTextContent('Cancel the booking of the Mac?');
    expect(within(dialog).getByTestId('wg-settings.mac.end.text')).toHaveTextContent('nothing is charged');
    fireEvent.click(within(dialog).getByTestId('wg-settings.mac.end.dialog.confirm'));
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
    // the booking's flag of the holders cap (MAC-BOOKING-HOLDERS-CAP) is required and a boolean
    const { holders_truncated: _flag, ...withoutFlag } = booking(FIRST);
    expect(() => parseView({ ...EMPTY, booking: withoutFlag })).toThrow('response_invalid');
    expect(() => parseView({ ...EMPTY, booking: { ...booking(FIRST), holders_truncated: 'no' } })).toThrow(
      'response_invalid',
    );
    expect(
      parseView({ ...EMPTY, booking: { ...booking(FIRST), holders_truncated: true } }).booking?.holdersTruncated,
    ).toBe(true);
    expect(parseView({ ...EMPTY, mac_hour_micro_usd: null }).macHourMicroUsd).toBeNull();
    const catalogs = [en, de] as Record<string, string>[];
    for (const catalog of catalogs) {
      for (const reason of ['exists', 'no_mac', 'other_device', 'booking_pending', 'minimum_not_passed']) {
        expect(catalog[`mac.${reason}`], reason).toBeTruthy();
      }
    }
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
  });

  it('tells a writer when no agent can take the Mac, and that no price list is in force', async () => {
    const t = await taskWorld();
    on(t);
    const none = { mac_hour_micro_usd: null, minimum_charge_micro_usd: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/mac-booking`, () => ({ ...EMPTY, agents: [AGENTS[2]], ...none }));
    page(t);
    expect(await screen.findByTestId('wg-settings.mac.no-agent')).toBeVisible();
    expect(screen.getByTestId('wg-settings.mac.prices')).toHaveTextContent('nothing (no price list in force)');
    expect(screen.queryByTestId('wg-settings.mac.book')).toBeNull();
  });

  it('names an unnumbered subagent and the same task twice, and books the first agent for the minimum', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    const unnumbered = { ...agent(FIRST, 0), task_number: null, subagent: true };
    const agents = [unnumbered, agent(SECOND, 42), agent(ELSEWHERE, 42)];
    t.client.on(`GET ${path}`, () => ({ ...EMPTY, agents }));
    t.client.on(`POST ${path}`, () => ({ ...EMPTY, agents, booking: booking(FIRST, undefined, 'pending') }));
    page(t);
    const choice = await screen.findByTestId('wg-settings.mac.book.agent');
    expect(
      within(choice)
        .getAllByRole('option')
        .map((item) => item.textContent),
    ).toEqual(['Task without a number, subagent', 'Task #42', 'Task #42 (2)']);
    // a form sent with hours outside the hub's range books nothing
    const hours = screen.getByTestId('wg-settings.mac.book.hours');
    fireEvent.change(hours, { target: { value: '24.5' } });
    fireEvent.submit(choice.closest('form')!);
    expect(t.client.of(`POST ${path}`)).toHaveLength(0);
    // without a choice: the first agent, for the minimum period
    fireEvent.change(hours, { target: { value: '' } });
    fireEvent.click(screen.getByTestId('wg-settings.mac.book'));
    expect(await screen.findByTestId('wg-settings.mac.holder')).toHaveTextContent('Task without a number, subagent');
    expect(t.client.of(`POST ${path}`).map((call) => call.body)).toEqual([{ session_id: FIRST, hours: 24 }]);
  });

  it('shows a booking without a holder, one held by an agent that has ended, and a booking not charged', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    const released = booking(FIRST);
    const free = {
      ...released,
      minimum_charged: false,
      holders: [{ ...released.holders[0]!, unassigned_at: '2026-12-14T11:00:00.000Z', reason: 'released' }],
    };
    t.client.on(`GET ${path}`, () => ({ ...EMPTY, booking: free }));
    page(t);
    expect(await screen.findByTestId('wg-settings.mac.holder')).toHaveTextContent('No agent (the Mac stays booked)');
    expect(screen.getByTestId('wg-settings.mac.minimum-charge')).toHaveTextContent('none (no price list in force');
    const holder = screen.getByTestId('wg-settings.mac.assign.agent');
    const offered = within(holder).getAllByRole('option');
    expect(offered.map((item) => item.getAttribute('value'))).toEqual(['', FIRST, SECOND]);
    const gone = '0190f000-0000-7000-8000-0000000000a9';
    t.client.on(`PUT ${path}/holder`, () => ({ ...EMPTY, booking: booking(gone) }));
    fireEvent.change(holder, { target: { value: FIRST } });
    fireEvent.click(screen.getByTestId('wg-settings.mac.assign'));
    const shown = () => screen.getByTestId('wg-settings.mac.holder');
    await waitFor(() => expect(shown()).toHaveTextContent('An agent that has ended'));
  });

  it('shows a failure without a booking reason by the error catalog', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    const { error } = createI18n('en');
    t.client.on(`GET ${path}`, () => ({ ...EMPTY, booking: booking(FIRST) }));
    page(t);
    await screen.findByTestId('wg-settings.mac.state');
    for (const [refusal, code] of [
      [new HubError('conflict', 409, { reason: 'unknown_reason' }), 'conflict'],
      [new HubError('rights_denied', 403), 'rights_denied'],
    ] as const) {
      t.client.on(`PUT ${path}/holder`, () => {
        throw refusal;
      });
      fireEvent.change(screen.getByTestId('wg-settings.mac.assign.agent'), { target: { value: SECOND } });
      fireEvent.click(screen.getByTestId('wg-settings.mac.assign'));
      await waitFor(() => expect(screen.getByTestId('wg-settings.mac.failed')).toHaveTextContent(error(code).title));
    }
  });

  it('shows a failed read in words', async () => {
    const failing = await taskWorld();
    on(failing);
    failing.client.on(`GET /v1/workgroups/${failing.wg}/mac-booking`, () => {
      throw new HubError('rights_denied', 403);
    });
    page(failing);
    const { error } = createI18n('en');
    expect(await screen.findByTestId('wg-settings.mac.failed')).toHaveTextContent(error('rights_denied').title);
    expect(screen.queryByTestId('wg-settings.mac.state')).toBeNull();
  });

  it('shows a failed read after the end of a booking', async () => {
    const t = await taskWorld();
    on(t);
    const path = `/v1/workgroups/${t.wg}/mac-booking`;
    let reads = 0;
    t.client.on(`GET ${path}`, () => {
      reads += 1;
      if (reads > 1) throw new HubError('unavailable', 503);
      return { ...EMPTY, booking: booking(FIRST, '2020-01-01T00:00:00.000Z'), can_end: true };
    });
    t.client.on(`POST ${path}/end`, () => ({ booking: { ...booking(FIRST), state: 'ended' } }));
    page(t);
    await screen.findByTestId('wg-settings.mac.state');
    fireEvent.click(within(openActions()).getByTestId('wg-settings.mac.end'));
    fireEvent.click(await screen.findByTestId('wg-settings.mac.end.dialog.confirm'));
    const { error } = createI18n('en');
    expect(await screen.findByTestId('wg-settings.mac.failed')).toHaveTextContent(error('unavailable').title);
    expect(reads).toBe(2);
  });

  it('drops an answer or a failure of the read that arrives after the section is gone', async () => {
    for (const fails of [false, true]) {
      const t = await taskWorld();
      on(t);
      const path = `/v1/workgroups/${t.wg}/mac-booking`;
      let answer: (value: unknown) => void = () => undefined;
      let refuse: (reason: unknown) => void = () => undefined;
      const later = new Promise((resolve, reject) => {
        answer = resolve;
        refuse = reject;
      });
      t.client.on(`GET ${path}`, () => later);
      page(t);
      await waitFor(() => expect(t.client.of(`GET ${path}`)).toHaveLength(1));
      on(t, false);
      expect(screen.queryByTestId('wg-settings.mac')).toBeNull();
      await act(async () => {
        if (fails) refuse(new HubError('unavailable', 503));
        else answer({ ...EMPTY });
        await later.catch(() => undefined);
      });
      expect(screen.queryByTestId('wg-settings.mac')).toBeNull();
      expect(screen.queryByTestId('wg-settings.mac.failed')).toBeNull();
    }
  });
});
