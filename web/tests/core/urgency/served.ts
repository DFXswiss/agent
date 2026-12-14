// The hold by urgency as the hub names it (ADR-1148 section 7): `urgency_hold` of a task's answer and `urgency_holds` of
// the summary of "My subscriptions", for the tests of the parser and of the lines that show them.
export const HELD = '2026-12-14T10:00:00.000Z';
export const MEASURED = '2026-12-14T10:05:00.000Z';

export const servedHold = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  session_id: '0190f000-0000-7000-8000-0000000000a1',
  urgency: 'normal',
  threshold: 6,
  variant: 'general',
  held_since: HELD,
  figure: { free_percent: 4.5, measured_at: MEASURED },
  ...overrides,
});

export const servedHolds = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  thresholds: { low: 10, normal: 6, high: 3 },
  orgs: [{ org_id: 'o1', held: 2, general: null, fable: null }],
  ...overrides,
});
