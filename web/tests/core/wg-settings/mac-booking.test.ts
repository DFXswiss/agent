// The answers of `/v1/workgroups/{wg}/mac-booking` as the web client checks them (ADR-1106): every field outside the
// contract is `response_invalid`, a refusal's reason is read only from a hub refusal, and every request names its path.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { RequestError } from '../../../src/core/requests/client';
import {
  assignMac,
  bookMac,
  endMacBooking,
  loadMacBooking,
  parseBooking,
  parseView,
  refusalReason,
} from '../../../src/core/wg-settings/macBooking';

const HOLDER = {
  session_id: 's',
  task_id: 't',
  assigned_by: null,
  assigned_at: 'a',
  unassigned_at: null,
  reason: null,
};
const BOOKING = {
  booking_id: 'b',
  state: 'active',
  device_id: 'd',
  booked_by: null,
  minimum_hours: 24,
  created_at: 'c',
  started_at: null,
  minimum_until: 'm',
  ends_at: 'e',
  ended_at: null,
  ended_by: null,
  minimum_charged: true,
  holders: [HOLDER],
  holders_truncated: false,
};
const AGENT = { session_id: 's', task_id: 't', task_number: null, subagent: true, device_id: 'd', takes_mac: true };
const VIEW = {
  booking: BOOKING,
  can_end: true,
  agents: [AGENT],
  hours: { minimum: 24, maximum: 168 },
  mac_hour_micro_usd: null,
  minimum_charge_micro_usd: 1,
};

const refused = (body: unknown) => expect(() => parseView(body), JSON.stringify(body)).toThrow(RequestError);

/** A requests context whose client answers `answer` and records the call. */
function context(answer: unknown) {
  const calls: { method: string; target: string; body: unknown }[] = [];
  const client = {
    request: async (method: string, target: string, options: { body?: unknown } = {}) => {
      calls.push({ method, target, body: options.body });
      return answer;
    },
  };
  return { calls, context: { client } as never };
}

describe('mac booking answers', () => {
  it('reads a complete answer with every optional field set', () => {
    const holder = { ...HOLDER, assigned_by: 'u', unassigned_at: 'x', reason: 'moved' };
    const booking = {
      ...BOOKING,
      booked_by: 'u',
      started_at: 's',
      ended_at: 'x',
      ended_by: 'u',
      holders: [holder],
      holders_truncated: true,
    };
    const agent = { ...AGENT, task_number: 7, subagent: false, takes_mac: false };
    const prices = { mac_hour_micro_usd: 2, minimum_charge_micro_usd: null };
    expect(parseView({ ...VIEW, booking, agents: [agent], ...prices })).toEqual({
      booking: {
        bookingId: 'b',
        state: 'active',
        deviceId: 'd',
        bookedBy: 'u',
        minimumHours: 24,
        createdAt: 'c',
        startedAt: 's',
        minimumUntil: 'm',
        endsAt: 'e',
        endedAt: 'x',
        endedBy: 'u',
        minimumCharged: true,
        holders: [
          { sessionId: 's', taskId: 't', assignedBy: 'u', assignedAt: 'a', unassignedAt: 'x', reason: 'moved' },
        ],
        holdersTruncated: true,
      },
      canEnd: true,
      agents: [{ sessionId: 's', taskId: 't', taskNumber: 7, subagent: false, deviceId: 'd', takesMac: false }],
      hours: { minimum: 24, maximum: 168 },
      macHourMicroUsd: 2,
      minimumChargeMicroUsd: null,
    });
    expect(parseView({ ...VIEW, booking: null }).booking).toBeNull();
  });

  it('refuses a view outside the contract', () => {
    refused(null);
    refused({ ...VIEW, agents: {} });
    refused({ ...VIEW, hours: null });
    refused({ ...VIEW, hours: { minimum: 1.5, maximum: 168 } });
    refused({ ...VIEW, hours: { minimum: 24, maximum: '168' } });
    refused({ ...VIEW, mac_hour_micro_usd: '1' });
    refused({ ...VIEW, minimum_charge_micro_usd: 0.5 });
    refused({ ...VIEW, can_end: 'yes' });
  });

  it('refuses a booking outside the contract', () => {
    const bad: Record<string, unknown>[] = [
      { booking_id: 1 },
      { state: 1 },
      { state: 'odd' },
      { device_id: null },
      { booked_by: 1 },
      { minimum_hours: '24' },
      { created_at: null },
      { started_at: 1 },
      { minimum_until: null },
      { ends_at: null },
      { ended_at: 1 },
      { ended_by: 1 },
      { minimum_charged: 'yes' },
      { holders: {} },
      { holders_truncated: 'no' },
      { holders_truncated: undefined },
    ];
    refused({ ...VIEW, booking: 'b' });
    // the form before MAC-BOOKING-HOLDERS-CAP, without the flag
    const { holders_truncated: _flag, ...before } = BOOKING;
    refused({ ...VIEW, booking: before });
    for (const field of bad) refused({ ...VIEW, booking: { ...BOOKING, ...field } });
  });

  it('refuses a holder outside the contract', () => {
    const bad: Record<string, unknown>[] = [
      { session_id: 1 },
      { task_id: 1 },
      { assigned_by: 1 },
      { assigned_at: null },
      { unassigned_at: 1 },
      { reason: 1 },
      { reason: 'odd' },
    ];
    refused({ ...VIEW, booking: { ...BOOKING, holders: ['h'] } });
    for (const field of bad) refused({ ...VIEW, booking: { ...BOOKING, holders: [{ ...HOLDER, ...field }] } });
  });

  it('refuses an agent outside the contract', () => {
    const bad: Record<string, unknown>[] = [
      { session_id: 1 },
      { task_id: 1 },
      { task_number: 1.5 },
      { subagent: 'no' },
      { device_id: 1 },
      { takes_mac: 1 },
    ];
    refused({ ...VIEW, agents: ['a'] });
    for (const field of bad) refused({ ...VIEW, agents: [{ ...AGENT, ...field }] });
  });

  it('reads the reason only from a refusal of the hub', () => {
    expect(refusalReason(new HubError('conflict', 409, { reason: 'exists' }))).toBe('exists');
    expect(refusalReason(new HubError('conflict', 409, { reason: 5 }))).toBeNull();
    expect(refusalReason(new HubError('conflict', 409))).toBeNull();
    expect(refusalReason(new RequestError('response_invalid'))).toBeNull();
  });
});

describe('mac booking requests', () => {
  it('reads, books, assigns and ends at the workgroup’s booking path', async () => {
    const read = context(VIEW);
    expect((await loadMacBooking(read.context, 'w/1')).canEnd).toBe(true);
    await bookMac(read.context, 'w/1', 's', 48);
    await assignMac(read.context, 'w/1', 'b', 's');
    const base = '/v1/workgroups/w%2F1/mac-booking';
    expect(read.calls).toEqual([
      { method: 'GET', target: base, body: undefined },
      { method: 'POST', target: base, body: { session_id: 's', hours: 48 } },
      { method: 'PUT', target: `${base}/holder`, body: { booking_id: 'b', session_id: 's' } },
    ]);
    const ended = context({ booking: { ...BOOKING, state: 'ended' } });
    expect(await endMacBooking(ended.context, 'w', 'b')).toEqual({ ...parseBooking(BOOKING), state: 'ended' });
    expect(ended.calls).toEqual([
      { method: 'POST', target: '/v1/workgroups/w/mac-booking/end', body: { booking_id: 'b' } },
    ]);
  });

  it('refuses an end answer outside the contract', async () => {
    await expect(endMacBooking(context(null).context, 'w', 'b')).rejects.toThrow(RequestError);
    await expect(endMacBooking(context({ booking: null }).context, 'w', 'b')).rejects.toThrow(RequestError);
  });
});
