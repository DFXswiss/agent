// The bodies of the mission every orchestrator of the user shares (`contracts/credentials/orchestrator_*.json`), twin of
// the checks of `agent_platform.credentials`. The agent tool writes them (`agent-platform mission`); the web lists,
// rotates and deletes the records.
import { isRecord } from '../registry';

export const MISSION_MAX_CHARS = 20000;
export const STATE_MAX_CHARS = 40000;
export const INSTRUCTION_MAX_CHARS = 4000;
export const MAX_REPOSITORIES = 200;
export const MAX_INSTRUCTIONS = 100;

const REPOSITORY_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
const DATE_RE = /^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$/;

const hasOnly = (value: Record<string, unknown>, keys: readonly string[]): boolean =>
  Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));

/** 1 to `limit` characters (code points), at least one that is not a space, tab or line break, no NUL. */
const isText = (value: unknown, limit: number): boolean =>
  typeof value === 'string' && /[^\t\n\r ]/.test(value) && !value.includes('\u0000') && [...value].length <= limit;

/** A day the calendar has, as YYYY-MM-DD. */
const isDate = (value: unknown): boolean => {
  if (typeof value !== 'string' || !DATE_RE.test(value) || value.startsWith('0000')) return false;
  const [year, month, day] = value.split('-').map(Number) as [number, number, number];
  return new Date(Date.UTC(year, month - 1, day)).getUTCDate() === day;
};

const isTextBody =
  (limit: number) =>
  (value: unknown): boolean =>
    isRecord(value) && hasOnly(value, ['text']) && isText(value.text, limit);

export const isMissionBody = isTextBody(MISSION_MAX_CHARS);
export const isStateBody = isTextBody(STATE_MAX_CHARS);

export const isRepositoriesBody = (value: unknown): boolean =>
  isRecord(value) &&
  hasOnly(value, ['repositories']) &&
  Array.isArray(value.repositories) &&
  value.repositories.length <= MAX_REPOSITORIES &&
  value.repositories.every((item) => typeof item === 'string' && REPOSITORY_RE.test(item)) &&
  new Set(value.repositories.map((item: string) => item.toLowerCase())).size === value.repositories.length;

export const isInstructionsBody = (value: unknown): boolean =>
  isRecord(value) &&
  hasOnly(value, ['instructions']) &&
  Array.isArray(value.instructions) &&
  value.instructions.length <= MAX_INSTRUCTIONS &&
  value.instructions.every(
    (item) =>
      isRecord(item) &&
      hasOnly(item, ['text', 'date']) &&
      isText(item.text, INSTRUCTION_MAX_CHARS) &&
      isDate(item.date),
  );

/** The number of entries of a checked `repositories` or `instructions` body. */
export const missionEntries = (body: Record<string, unknown>): number =>
  ((body.repositories ?? body.instructions) as readonly unknown[]).length;
