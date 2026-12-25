// The booking of a dedicated Mac by a workgroup (ADR-1106; the twin of the agent tool's `wg mac-booking`): a member
// books a Mac for an agent of the workgroup for at least the minimum period (24 hours, the leasing minimum of the macOS
// licence), sees the booking with its end and its minimum charge, gives it to another agent of the workgroup at any
// time and ends it once the minimum period passed. Only while the hub has `mac_booking` on (`macBookingOn`). Every
// figure comes from the hub (KONZEPT E-58): the client computes no price, no end and no minimum.
//
// - `loadMacBooking`: `GET /v1/workgroups/{wg}/mac-booking` (`wg:read`).
// - `bookMac`: `POST /v1/workgroups/{wg}/mac-booking {session_id, hours}` (`wg:write`).
// - `assignMac`: `PUT /v1/workgroups/{wg}/mac-booking/holder {booking_id, session_id}` (`wg:write`).
// - `endMacBooking`: `POST /v1/workgroups/{wg}/mac-booking/end {booking_id}` (`wg:write`).
//
// Every answer is checked by `parseView` (anything outside the contract is `response_invalid`). A refusal of the hub
// with a reason (`conflict`: `exists`, `no_mac`, `other_device`, `booking_pending`, `minimum_not_passed`) is read with
// `refusalReason`. Whether the booking can be ended now is the hub's answer (`canEnd`), never the client's computation.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';
import type { StoreState } from '../store';
import { featureOn } from '../work/features';

export const MAC_BOOKING = 'mac_booking';

/** Whether this hub has the booking of a dedicated Mac switched on. */
export const macBookingOn = (state: StoreState): boolean => featureOn(state.config.config, MAC_BOOKING);

export type BookingState = 'pending' | 'active' | 'ended' | 'void';
export type HolderReason = 'moved' | 'released' | 'ended' | 'session_ended' | 'task_closed' | 'request_failed';

export interface MacHolder {
  readonly sessionId: string;
  readonly taskId: string;
  /** The member who gave the Mac to this agent, null when the agent's own `mac.request` took it. */
  readonly assignedBy: string | null;
  readonly assignedAt: string;
  readonly unassignedAt: string | null;
  readonly reason: HolderReason | null;
}

export interface MacBooking {
  readonly bookingId: string;
  readonly state: BookingState;
  readonly deviceId: string;
  readonly bookedBy: string | null;
  readonly minimumHours: number;
  readonly createdAt: string;
  readonly startedAt: string | null;
  readonly minimumUntil: string;
  readonly endsAt: string;
  readonly endedAt: string | null;
  readonly endedBy: string | null;
  readonly minimumCharged: boolean;
  /** The newest holders, at most the hub's cap (100), oldest first; the current one is among them. */
  readonly holders: readonly MacHolder[];
  /** Whether older holders exist than the listed ones (the hub's `holders_truncated`). */
  readonly holdersTruncated: boolean;
}

export interface MacAgent {
  readonly sessionId: string;
  readonly taskId: string;
  readonly taskNumber: number | null;
  readonly subagent: boolean;
  readonly deviceId: string;
  /** The hub's answer whether this agent can take the Mac now (on the booking's device, or on one that carries one). */
  readonly takesMac: boolean;
}

export interface MacBookingView {
  readonly booking: MacBooking | null;
  /** The hub's answer whether a member may end the booking now (active, its minimum period passed), or cancel it (a
   * member's booking that still waits for its box). */
  readonly canEnd: boolean;
  readonly agents: readonly MacAgent[];
  readonly hours: { readonly minimum: number; readonly maximum: number };
  /** micro-USD of one Mac hour and of the minimum period, null while no price list is in force. */
  readonly macHourMicroUsd: number | null;
  readonly minimumChargeMicroUsd: number | null;
}

const text = (value: unknown): value is string => typeof value === 'string';
const optionalText = (value: unknown): value is string | null => value === null || typeof value === 'string';
const whole = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value);
const optionalWhole = (value: unknown): value is number | null => value === null || whole(value);
const STATES: readonly string[] = ['pending', 'active', 'ended', 'void'];
const REASONS: readonly string[] = ['moved', 'released', 'ended', 'session_ended', 'task_closed', 'request_failed'];

function invalid(): never {
  throw new RequestError('response_invalid');
}

function parseHolder(body: unknown): MacHolder {
  if (!isRecord(body)) invalid();
  const { session_id, task_id, assigned_by, assigned_at, unassigned_at, reason } = body;
  if (!text(session_id) || !text(task_id) || !optionalText(assigned_by) || !text(assigned_at)) invalid();
  if (!optionalText(unassigned_at) || !(reason === null || (text(reason) && REASONS.includes(reason)))) invalid();
  return {
    sessionId: session_id,
    taskId: task_id,
    assignedBy: assigned_by,
    assignedAt: assigned_at,
    unassignedAt: unassigned_at,
    reason: reason as HolderReason | null,
  };
}

export function parseBooking(body: unknown): MacBooking {
  if (!isRecord(body)) invalid();
  const { booking_id, state, device_id, booked_by, minimum_hours, created_at, started_at, minimum_until } = body;
  const { ends_at, ended_at, ended_by, minimum_charged, holders, holders_truncated } = body;
  if (!text(booking_id) || !text(state) || !STATES.includes(state) || !text(device_id) || !optionalText(booked_by)) {
    invalid();
  }
  if (!whole(minimum_hours) || !text(created_at) || !optionalText(started_at) || !text(minimum_until)) invalid();
  if (!text(ends_at) || !optionalText(ended_at) || !optionalText(ended_by) || typeof minimum_charged !== 'boolean') {
    invalid();
  }
  if (!Array.isArray(holders) || typeof holders_truncated !== 'boolean') invalid();
  return {
    bookingId: booking_id,
    state: state as BookingState,
    deviceId: device_id,
    bookedBy: booked_by,
    minimumHours: minimum_hours,
    createdAt: created_at,
    startedAt: started_at,
    minimumUntil: minimum_until,
    endsAt: ends_at,
    endedAt: ended_at,
    endedBy: ended_by,
    minimumCharged: minimum_charged,
    holders: holders.map(parseHolder),
    holdersTruncated: holders_truncated,
  };
}

function parseAgent(body: unknown): MacAgent {
  if (!isRecord(body)) invalid();
  const { session_id, task_id, task_number, subagent, device_id, takes_mac } = body;
  if (!text(session_id) || !text(task_id) || !optionalWhole(task_number) || typeof subagent !== 'boolean') invalid();
  if (!text(device_id) || typeof takes_mac !== 'boolean') invalid();
  return {
    sessionId: session_id,
    taskId: task_id,
    taskNumber: task_number,
    subagent,
    deviceId: device_id,
    takesMac: takes_mac,
  };
}

export function parseView(body: unknown): MacBookingView {
  if (!isRecord(body)) invalid();
  const { booking, can_end: canEnd, agents, hours, mac_hour_micro_usd: hour, minimum_charge_micro_usd: minimum } = body;
  if (!Array.isArray(agents) || !isRecord(hours) || !whole(hours.minimum) || !whole(hours.maximum)) invalid();
  if (!optionalWhole(hour) || !optionalWhole(minimum) || typeof canEnd !== 'boolean') invalid();
  return {
    booking: booking === null ? null : parseBooking(booking),
    canEnd,
    agents: agents.map(parseAgent),
    hours: { minimum: hours.minimum, maximum: hours.maximum },
    macHourMicroUsd: hour,
    minimumChargeMicroUsd: minimum,
  };
}

/** The reason of a refusal of the hub (`detail.reason`), null for any other failure. */
export function refusalReason(error: unknown): string | null {
  if (!(error instanceof HubError) || !isRecord(error.detail)) return null;
  const { reason } = error.detail;
  return text(reason) ? reason : null;
}

const path = (wg: string) => `/v1/workgroups/${encodeURIComponent(wg)}/mac-booking`;

export async function loadMacBooking(context: RequestsContext, wg: string): Promise<MacBookingView> {
  return parseView(await context.client.request('GET', path(wg)));
}

export async function bookMac(
  context: RequestsContext,
  wg: string,
  sessionId: string,
  hours: number,
): Promise<MacBookingView> {
  return parseView(await context.client.request('POST', path(wg), { body: { session_id: sessionId, hours } }));
}

export async function assignMac(
  context: RequestsContext,
  wg: string,
  bookingId: string,
  sessionId: string,
): Promise<MacBookingView> {
  const body = { booking_id: bookingId, session_id: sessionId };
  return parseView(await context.client.request('PUT', `${path(wg)}/holder`, { body }));
}

/** End the booking; the answer is the ended booking (`loadMacBooking` then shows none). */
export async function endMacBooking(context: RequestsContext, wg: string, bookingId: string): Promise<MacBooking> {
  const body = await context.client.request('POST', `${path(wg)}/end`, { body: { booking_id: bookingId } });
  if (!isRecord(body)) invalid();
  return parseBooking(body.booking);
}
