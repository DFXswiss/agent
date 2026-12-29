// Subscription quota windows (ADR-010, ADR-081 section 6): the windows a polling execution device last read for a
// subscription – `five_hour`, `seven_day` and `weekly:<model>` – as bars with the reset time, as `GET
// /v1/orgs/{org}/quotas` sends them for each own subscription (`orgQuotas.ts`). The hub keeps the newest reading of every
// subscription with its record (`hub.subscription_quota`), and the page shows the rows as the hub names them. Bars are
// ordered 5 h, week, then per model by name. Malformed rows are left out.
// The settings section "My own subscription" that read `GET /v1/me/quotas` into a store slice is gone (rule E-61,
// ADR-642: the own subscription is a row of the overview "My subscriptions").
import { isRecord } from '../registry';

export interface QuotaBar {
  /** `five_hour`, `seven_day` or `weekly:<model>`. */
  readonly window: string;
  /** The model of a per-model window, else null. */
  readonly model: string | null;
  readonly usedPercent: number;
  /** Unix ms of the reset, null when unknown. */
  readonly resetsAt: number | null;
  readonly severity: string | null;
  /** Unix ms of the device's read. */
  readonly fetchedAt: number;
}

export const WINDOW_RE = /^(five_hour|seven_day|weekly:[A-Za-z0-9._-]{1,64})$/;

const time = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

/** One row of the answer as a bar, or null when it is malformed. */
export function quotaBar(value: unknown): QuotaBar | null {
  if (!isRecord(value) || typeof value.window !== 'string' || !WINDOW_RE.test(value.window)) return null;
  const used = value.used_percent;
  if (typeof used !== 'number' || !Number.isFinite(used) || used < 0) return null;
  const fetchedAt = time(value.fetched_at);
  const resetsAt = value.resets_at === null ? null : time(value.resets_at);
  if (fetchedAt === null || (value.resets_at !== null && resetsAt === null)) return null;
  const severity = typeof value.severity === 'string' ? value.severity : null;
  const model = value.window.startsWith('weekly:') ? value.window.slice('weekly:'.length) : null;
  return { window: value.window, model, usedPercent: used, resetsAt, severity, fetchedAt };
}

const rank = (window: string): number => (window === 'five_hour' ? 0 : window === 'seven_day' ? 1 : 2);

/** Windows in the order 5 hours, week, week per model (by model). */
export function orderedWindows<T extends { readonly window: string }>(windows: readonly T[]): T[] {
  return [...windows].sort(
    (a, b) => rank(a.window) - rank(b.window) || Number(a.window > b.window) - Number(a.window < b.window),
  );
}

/** The bars of the hub's rows, ordered (module comment): the browser picks no row (owner rule 2026-12-10). */
export function quotaBars(rows: readonly unknown[]): QuotaBar[] {
  return orderedWindows(rows.map(quotaBar).filter((bar) => bar !== null));
}
