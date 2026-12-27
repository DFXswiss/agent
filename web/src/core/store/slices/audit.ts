// Slice `audit` (06-web.md section 9.2): one view per org and filter set (rows newest first, the cursor of the next
// page) and the newest chain verification per org. Every filter, the time window too, is the hub's
// (core/monitoring/audit.ts, rule E-58): a view shows the rows the hub sent. The agents named as actors (`actors` of
// each page, ADR-095 section 4) are kept with the view's rows.
import {
  type AuditActors,
  type AuditFilters,
  type AuditRow,
  auditTarget,
  filterQuery,
  parseAuditPage,
  parseVerify,
  type VerifyResult,
} from '../../monitoring/audit';
import { sendErrorCode } from '../../tasks/send';
import type { Slice, Store } from '../store';
import type { MonitoringContext } from './monitoring';

export interface AuditView {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
  readonly rows: readonly AuditRow[];
  /** The cursor of the next page, null at the end. */
  readonly next: string | null;
  /** The agent actors of the loaded pages (session ID → agent). */
  readonly actors: AuditActors;
}

export interface VerifyState {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
  readonly result: VerifyResult | null;
  /** When the result arrived (client clock). */
  readonly at: number | null;
}

export interface AuditState {
  readonly views: Readonly<Record<string, AuditView>>;
  readonly verify: Readonly<Record<string, VerifyState>>;
}

declare module '../store' {
  interface StoreState {
    audit: AuditState;
  }
}

export const slice: Slice<'audit'> = { name: 'audit', initial: () => ({ views: {}, verify: {} }) };

/** The store key of the view of `org` with the filters of `filters`; the first `limit` rows on a page that shows
 *  anything else as well are a view of their own. */
export const viewKey = (org: string, filters: AuditFilters, limit?: number): string =>
  `${org}?${filterQuery(filters)}${limit === undefined ? '' : `#${limit}`}`;

const EMPTY: AuditView = { status: 'loading', code: null, rows: [], next: null, actors: {} };

export const auditView = (state: AuditState, key: string): AuditView => state.views[key] ?? EMPTY;

function put(store: Store, key: string, view: AuditView): void {
  store.update('audit', (state) => ({ ...state, views: { ...state.views, [key]: view } }));
}

/** Loads the first page of a view (`more` false: the view starts again) or the next one (`more` true); `limit`: the
 *  view of the first rows alone (`viewKey`). */
export async function loadAudit(
  context: MonitoringContext,
  org: string,
  filters: AuditFilters,
  more = false,
  limit?: number,
): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  const key = viewKey(org, filters, limit);
  const start = more ? auditView(store.getState().audit, key) : EMPTY;
  if (more && start.next === null) return;
  put(store, key, { ...start, status: 'loading', code: null });
  try {
    const target = auditTarget(org, filters, start.next, limit);
    const found = parseAuditPage(await context.client.request('GET', target));
    const view = {
      status: 'ready' as const,
      code: null,
      rows: [...start.rows, ...found.rows],
      next: found.next,
      actors: { ...start.actors, ...found.actors },
    };
    if (store.generation === generation) put(store, key, view);
  } catch (error) {
    if (store.generation === generation) put(store, key, { ...start, status: 'error', code: sendErrorCode(error) });
  }
}

const NO_VERIFY: VerifyState = { status: 'ready', code: null, result: null, at: null };

export const verifyState = (state: AuditState, org: string): VerifyState => state.verify[org] ?? NO_VERIFY;

/** Verifies the audit chain (`GET /v1/orgs/{org}/audit/verify`, org admins). */
export async function verifyAudit(context: MonitoringContext, org: string): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  const set = (entry: VerifyState) =>
    store.update('audit', (state) => ({ ...state, verify: { ...state.verify, [org]: entry } }));
  set({ status: 'loading', code: null, result: null, at: null });
  try {
    const result = parseVerify(await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/audit/verify`));
    if (store.generation === generation) set({ status: 'ready', code: null, result, at: context.now() });
  } catch (error) {
    if (store.generation === generation) set({ status: 'error', code: sendErrorCode(error), result: null, at: null });
  }
}
