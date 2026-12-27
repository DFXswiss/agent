/** The least time between two reads of a list that waits for what was just logged in: a record is listed once its first
 *  measurement ended, seconds after its login (ADR-1892 section 6d). */
export const RELOAD_MS = 5000;
