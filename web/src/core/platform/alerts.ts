// The alert rules of the platform as the hub evaluated them last (`GET /v1/platform/alerts`, 03-api.md section 4.17,
// ADR-4754), for platform admins only. States, order and times are the hub's; the browser evaluates nothing (E-101).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export const ALERTS_TARGET = '/v1/platform/alerts';
export const ALERT_STATES = ['firing', 'pending', 'no_data', 'ok'] as const;
export type AlertState = (typeof ALERT_STATES)[number];
export const ALERT_REASONS = [
  'device_only',
  'device_similar',
  'device_first_only',
  'device_sync_stopped',
  'ci_controller',
  'git_mirror',
  'figures_old',
  'no_series',
  'no_history',
  'more_series',
] as const;
export type AlertReason = (typeof ALERT_REASONS)[number];

/** A rule, or one series of it that is not in order. */
export interface Alert {
  readonly rule: string;
  /** The name of the rule in the operator's monitoring (English). */
  readonly title: string;
  readonly critical: boolean;
  /** What the series is about, by the name of the label; empty for the rule itself. */
  readonly labels: Readonly<Record<string, string>>;
  /** The name of the device `labels.device`; null without one. */
  readonly deviceName: string | null;
  readonly state: AlertState;
  /** Since when it has this state (Unix ms). */
  readonly since: number;
  readonly reason: AlertReason | null;
  /** Until when its own evaluation counts (Unix ms): a row is also evaluated between two evaluations of all. */
  readonly staleAt: number;
}

/** When the hub evaluated the rules, and until when that counts (Unix ms). */
export interface Evaluated {
  readonly evaluatedAt: number;
  readonly staleAt: number;
}

export interface Alerts {
  /** In the hub's order, the most urgent first. */
  readonly alerts: readonly Alert[];
  /** The oldest evaluation among the rows; null without a row. */
  readonly evaluated: Evaluated | null;
}

const malformed = (): never => {
  throw new HubError('unavailable', 200);
};

function timeOf(value: unknown): number {
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? at : malformed();
}

const oneOf = <T extends string>(known: readonly T[], value: unknown): T =>
  known.find((item) => item === value) ?? malformed();

export const isLabels = (value: unknown): value is Readonly<Record<string, string>> =>
  isRecord(value) && Object.values(value).every((text) => typeof text === 'string');

function alertOf(value: unknown): Alert {
  if (
    !isRecord(value) ||
    typeof value.rule !== 'string' ||
    typeof value.title !== 'string' ||
    !isLabels(value.labels) ||
    !(value.device_name === null || typeof value.device_name === 'string')
  )
    return malformed();
  return {
    rule: value.rule,
    title: value.title,
    critical: oneOf(['critical', 'warning'], value.severity) === 'critical',
    labels: value.labels,
    deviceName: value.device_name,
    state: oneOf(ALERT_STATES, value.state),
    since: timeOf(value.since),
    reason: value.reason === null ? null : oneOf(ALERT_REASONS, value.reason),
    staleAt: timeOf(value.stale_at),
  };
}

/** The hub's answer; a malformed one is `unavailable`. */
export function parseAlerts(body: unknown): Alerts {
  if (!isRecord(body) || !Array.isArray(body.alerts)) return malformed();
  const alerts: readonly Alert[] = body.alerts.map(alertOf);
  if (alerts.length === 0) return { alerts, evaluated: null };
  const rows = body.alerts as readonly Record<string, unknown>[];
  return {
    alerts,
    evaluated: {
      evaluatedAt: Math.min(...rows.map((row) => timeOf(row.evaluated_at))),
      staleAt: Math.min(...alerts.map(({ staleAt }) => staleAt)),
    },
  };
}

export async function loadAlerts(context: Pick<RequestsContext, 'client'>): Promise<Alerts> {
  return parseAlerts(await context.client.request('GET', ALERTS_TARGET));
}

/** The key of a row: its rule and what it is about. */
export const alertKey = (alert: Alert): string => `${alert.rule} ${JSON.stringify(alert.labels)}`;
