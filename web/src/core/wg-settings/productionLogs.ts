// Production logs of a workgroup (ADR-775 section 3, 03-api.md section 4.5): whether its sessions may query the
// production logs through the hub, who released it and since when, whether the hub holds a login at the log store,
// and the record of its sessions' log queries newest first - the LogQL text and metadata, never a log line.
//
// - `loadLogs`: `GET /v1/workgroups/{wg}/logs?limit=…[&before=…]` (ten beside anything else), checked by `parseLogs`
//   (anything outside the contract is `response_invalid`); the list page asks for its view with it (`lists/view.ts`:
//   the order, a search in the LogQL text, the outcome).
// - `setLogsRelease`: `PUT /v1/workgroups/{wg}/logs {enabled}` (an admin of the organization; the hub answers `403`
//   to anybody else); the release as it is now.
import { type HubView, readViewed } from '../lists/view';
import { pageTotal } from '../org/pages';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';

export const PAGE = 50;
/** The outcomes the hub filters by: `running` for a query without one yet, else the stored word. */
export const OUTCOMES = ['running', 'ok', 'params_invalid', 'upstream_error', 'timeout'] as const;

export interface LogQuery {
  readonly operationId: string;
  readonly attempt: number;
  readonly taskId: string;
  readonly sessionId: string;
  readonly ownerId: string;
  readonly triggeredBy: string | null;
  readonly query: string;
  readonly start: string;
  readonly end: string;
  readonly limit: number;
  readonly direction: string;
  /** null while the query still runs. */
  readonly outcome: string | null;
  readonly entries: number | null;
  readonly startedAt: string;
  readonly finishedAt: string | null;
}

export interface LogsRelease {
  readonly released: boolean;
  readonly setBy: string | null;
  readonly setAt: string | null;
}

export interface LogsView extends LogsRelease {
  readonly configured: boolean;
  readonly queries: readonly LogQuery[];
  readonly nextBefore: string | null;
  /** The log queries of the workgroup as the hub counted them; absent where it names no number (`pageTotal`). */
  readonly total?: number;
}

const text = (value: unknown): value is string => typeof value === 'string';
const optionalText = (value: unknown): value is string | null => value === null || text(value);
const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

function invalid(): never {
  throw new RequestError('response_invalid');
}

function parseRelease(body: Record<string, unknown>): LogsRelease {
  const { released, set_by: setBy, set_at: setAt } = body;
  if (typeof released !== 'boolean' || !optionalText(setBy) || !optionalText(setAt)) invalid();
  return { released, setBy, setAt };
}

function parseQuery(item: unknown): LogQuery {
  if (!isRecord(item)) invalid();
  const fields = [item.operation_id, item.task_id, item.session_id, item.owner_id, item.query, item.start, item.end];
  if (
    !fields.every(text) ||
    !text(item.direction) ||
    !text(item.started_at) ||
    !count(item.attempt) ||
    !count(item.limit) ||
    !optionalText(item.triggered_by) ||
    !optionalText(item.outcome) ||
    !optionalText(item.finished_at) ||
    !(item.entries === null || count(item.entries))
  ) {
    invalid();
  }
  return {
    operationId: item.operation_id as string,
    attempt: item.attempt,
    taskId: item.task_id as string,
    sessionId: item.session_id as string,
    ownerId: item.owner_id as string,
    triggeredBy: item.triggered_by,
    query: item.query as string,
    start: item.start as string,
    end: item.end as string,
    limit: item.limit,
    direction: item.direction,
    outcome: item.outcome,
    entries: item.entries as number | null,
    startedAt: item.started_at,
    finishedAt: item.finished_at,
  };
}

export function parseLogs(body: unknown): LogsView {
  if (!isRecord(body) || typeof body.configured !== 'boolean' || !Array.isArray(body.queries)) invalid();
  const next = body.next_before ?? null;
  if (!optionalText(next)) invalid();
  return {
    ...parseRelease(body),
    configured: body.configured,
    queries: body.queries.map(parseQuery),
    nextBefore: next,
    ...pageTotal(body),
  };
}

export async function loadLogs(
  context: RequestsContext,
  wg: string,
  before: string | null = null,
  limit = PAGE,
  view?: HubView,
): Promise<LogsView & { readonly viewed?: boolean }> {
  const path = `/v1/workgroups/${encodeURIComponent(wg)}/logs`;
  return readViewed(context.client, path, view, before, async (params) => {
    const query = new URLSearchParams({ limit: String(limit), ...params });
    if (before !== null) query.set('before', before);
    return parseLogs(await context.client.request('GET', `${path}?${query.toString()}`));
  });
}

export async function setLogsRelease(context: RequestsContext, wg: string, enabled: boolean): Promise<LogsRelease> {
  const body = await context.client.request('PUT', `/v1/workgroups/${encodeURIComponent(wg)}/logs`, {
    body: { enabled },
  });
  if (!isRecord(body)) invalid();
  return parseRelease(body);
}
