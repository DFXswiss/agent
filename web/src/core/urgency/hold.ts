// The pause of a task by its urgency (ADR-1148): while the net free figure of the subscriptions an organization's
// sessions may use is below the threshold of a task's urgency (`low`, `normal`, `high`; `urgent` never), the hub holds
// the task's main session and releases it by itself once the figure is back at the threshold and the hold has lasted
// at least 15 minutes. The hub names it, only while the feature `urgency_quota_pause` is on (`core/work/features.ts`):
//
// - with the task (`urgency_hold` of `GET /v1/tasks/{task}`, kept as received by `loadTask`, slice `tasks`): the
//   session, the urgency, the threshold, the variant of the figure, since when, and the figure now with the time of its
//   reading (null while none is measured) – `urgencyHold`;
// - on "My subscriptions" (`urgency_holds` of `GET /v1/me/subscriptions/summary`): the thresholds and, per organization
//   of the caller, how many tasks the rule holds now – `urgencyHolds`; the list page of these organizations reads them
//   page by page (`core/subscriptions/paused.ts`).
//
// Every number is the hub's; the client computes none (owner rule 2026-12-10). One that does not have this form counts
// as none.
import { parseTime } from '../encoding/time';
import { isRecord } from '../registry';

/** The urgencies the rule holds (`urgent` never pauses). */
export const HELD_URGENCIES = ['low', 'normal', 'high'] as const;
export type HeldUrgency = (typeof HELD_URGENCIES)[number];

/** The variants of the figure (ADR-1148 section 1.3): `fable` for a session whose model draws on the week of Fable,
 *  `openai` for a session of the second agent program. */
export const HOLD_VARIANTS = ['general', 'fable', 'openai'] as const;
export type HoldVariant = (typeof HOLD_VARIANTS)[number];

export interface HoldFigure {
  /** The net free figure in percent (0 … 100). */
  readonly freePercent: number;
  /** Unix ms of its oldest reading. */
  readonly measuredAt: number;
}

export interface UrgencyHold {
  readonly sessionId: string;
  readonly urgency: HeldUrgency;
  /** The threshold of the urgency in percent. */
  readonly threshold: number;
  readonly variant: HoldVariant;
  /** Unix ms since the hold. */
  readonly heldSince: number;
  /** The figure now, null while none is measured. */
  readonly figure: HoldFigure | null;
}

export interface OrgHolds {
  readonly orgId: string;
  /** The tasks the rule holds now in this organization, as the hub counts them. */
  readonly held: number;
}

export interface UrgencyHolds {
  readonly thresholds: Readonly<Record<HeldUrgency, number>>;
  /** The first organizations, the most held tasks first. */
  readonly orgs: readonly OrgHolds[];
  /** The hub's number of all of them, null from a hub that names every one without their number. */
  readonly total: number | null;
}

const oneOf = <T extends string>(list: readonly T[], value: unknown): value is T => list.includes(value as T);
const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isPercent = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100;

/** Unix ms of a time of the hub (`parseTime` refuses everything else), null when it is none. */
function time(value: unknown): number | null {
  try {
    return parseTime(value);
  } catch {
    return null;
  }
}

function figure(value: unknown): HoldFigure | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !isPercent(value.free_percent)) return undefined;
  const measuredAt = time(value.measured_at);
  return measuredAt === null ? undefined : { freePercent: value.free_percent, measuredAt };
}

/** The hold the hub names with a task (`urgency_hold`), null when it names none or a malformed one. */
export function urgencyHold(value: unknown): UrgencyHold | null {
  if (!isRecord(value) || !isText(value.session_id)) return null;
  if (!oneOf(HELD_URGENCIES, value.urgency) || !isPercent(value.threshold)) return null;
  if (!oneOf(HOLD_VARIANTS, value.variant)) return null;
  const heldSince = time(value.held_since);
  const found = figure(value.figure);
  if (heldSince === null || found === undefined) return null;
  return {
    sessionId: value.session_id,
    urgency: value.urgency,
    threshold: value.threshold,
    variant: value.variant,
    heldSince,
    figure: found,
  };
}

/** The organizations of a list of the hub, a malformed one and one without a held task left out. */
export function orgHolds(rows: readonly unknown[]): OrgHolds[] {
  return rows.flatMap((item): OrgHolds[] =>
    isRecord(item) && isText(item.org_id) && Number.isInteger(item.held) && (item.held as number) >= 1
      ? [{ orgId: item.org_id, held: item.held as number }]
      : [],
  );
}

/** The holds of "My subscriptions" (`urgency_holds`), null when the hub names none or malformed thresholds; a malformed
 *  organization is left out, and so is one that holds no task (the hub names only those that hold one, as the agent
 *  tool reads them). */
export function urgencyHolds(value: unknown): UrgencyHolds | null {
  if (!isRecord(value) || !isRecord(value.thresholds) || !Array.isArray(value.orgs)) return null;
  const { low, normal, high } = value.thresholds;
  if (!isPercent(low) || !isPercent(normal) || !isPercent(high)) return null;
  const total = Number.isInteger(value.orgs_total) ? (value.orgs_total as number) : null;
  return { thresholds: { low, normal, high }, orgs: orgHolds(value.orgs), total };
}
