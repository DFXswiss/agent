// The age filter of the one page "Pull Requests" (ADR-1516 section 11, the owner's order of 2026-12-22; the feature
// `pulls_age_filter`, contracts/changes/PULLS-AGE-FILTER.md): "All", "> 24h", "> 3d" and "> 7d" at the top of the page,
// one choice at a time. The choice stands in the address under `AGE_KEY` and reaches every read of the page as the
// query `age`; the hub filters and counts (rule E-58), the client only names the choice.
//
// The address of before named the old figure "Older than 24 h" as `age=stale`: such a link keeps working and means
// "> 24h" (`ageOf`). "All" is `all` in the address, and any other value names no choice (`filters.ts`, which also holds
// the default of the one page).

/** The key of the address that holds the chosen age, the key the list's former filter "Age" had as well. */
export const AGE_KEY = 'age';

/** The choices in the order of the page, each the hub's value of the query `age`. */
export const AGE_CHOICES = ['24h', '3d', '7d'] as const;
export type AgeChoice = (typeof AGE_CHOICES)[number];

/** The former value of the address for "older than 24 hours" (the figure and the list filter of before). */
export const FORMER_STALE = 'stale';

/** The age a value of the address names, null for any other value. */
export function ageOf(value: string): AgeChoice | null {
  if (value === FORMER_STALE) return '24h';
  return (AGE_CHOICES as readonly string[]).includes(value) ? (value as AgeChoice) : null;
}
