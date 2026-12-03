// Organization skill sets (06-web.md section 8.2b, ADR-433 sections 1 and 6; twin of `src/agent_platform/orgskills.py`).
//
// The source of the team's Claude Code skills is a `settings.skills` event of the organization's scope, sealed with the
// organization's current key and signed by an admin; header `ref` = the organization (its source) or a workgroup (that
// workgroup's override). The newest verified event of a `ref` wins (`scope_seq`), also a `locked` one whose key this
// browser lacks (`unreadable`, as the runner keeps it); `source: null` removes it. There is
// no default: without an admin's setting no session gets skills.
//
// - `checkSource`: a body as the contract allows it - the source, `null` (removed) or `false` (outside the contract).
// - `parseSource`: the form input → a source, or the field that is wrong.
// - `loadSources`, `selectSources`: read the org scope's settings into the store; the newest verified setting per
//   target.
// - `usedSource`: the source a session of a workgroup uses (its override, else the organization's, else none).
// - `saveSource`: seals and sends a setting (admins only; `null` removes it).
// - `loadRecent`: the newest starts that recorded a skill set (`GET /v1/orgs/{org}/audit?action=session.skills`).
import { bodyJson } from '../encoding/json';
import { uuid7 } from '../encoding/ids';
import { formatTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import { epochKey, ORG } from '../log/state';
import { isAuditRow } from '../monitoring/audit';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { ScopeEvents } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { pullOnce, type TasksContext } from '../tasks/pull';

export const KIND = 'settings.skills';
export const AUDIT_ACTION = 'session.skills';
export const RECENT = 20;
/** `owner/name` of 03-api.md section 9. */
export const REPO_RE = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
/** A branch name or a full commit SHA (`contracts/ops/objects.json` `ref`). */
export const REF_RE = /^(?!\/)(?!.*\/\/)(?!.*\.\.)(?!.*@\{)[A-Za-z0-9._/-]{1,255}(?<![./])$/;
/** The protected names of a session (`agent_runner.github.tarsafe.PROTECTED_SEGMENTS`). */
const PROTECTED = new Set([
  '.claude',
  '.claude.json',
  '.mcp.json',
  'claude.md',
  'claude.local.md',
  'agents.md',
  '.gitconfig',
]);
// eslint-disable-next-line no-control-regex -- the contract refuses control characters in a path
const BAD_CHARS = /[\u0000-\u001f\u007f\\]/;

export interface SkillSource {
  readonly repo: string;
  readonly ref: string;
  readonly manifest: string;
}

export interface SourceSetting {
  readonly status: 'set' | 'removed' | 'invalid' | 'unreadable';
  readonly seq: number;
  readonly source: SkillSource | null;
  readonly author: string;
  readonly setting: string;
}

export interface UsedSource extends SourceSetting {
  readonly origin: 'org' | 'wg';
}

/** A repository-relative path of plain segments (`contracts/skills/manifest.json`, ADR-433 section 3). */
export function manifestOk(path: string): boolean {
  if (path.length === 0 || path.length > 255 || BAD_CHARS.test(path)) return false;
  return path
    .split('/')
    .every((segment) => segment.length > 0 && !segment.startsWith('.') && !PROTECTED.has(segment.toLowerCase()));
}

/** The source of a body: the source, `null` for `source: null`, `false` for a body outside the contract. */
export function checkSource(body: unknown): SkillSource | null | false {
  if (!isRecord(body) || Object.keys(body).join() !== 'source') return false;
  const source = body.source;
  if (source === null) return null;
  if (!isRecord(source) || Object.keys(source).sort().join() !== 'manifest,ref,repo') return false;
  const { repo, ref, manifest } = source;
  if (typeof repo !== 'string' || typeof ref !== 'string' || typeof manifest !== 'string') return false;
  if (!REPO_RE.test(repo) || !REF_RE.test(ref) || !manifestOk(manifest)) return false;
  return { repo, ref, manifest };
}

export type Parsed = { readonly source: SkillSource } | { readonly error: 'repo' | 'ref' | 'manifest' };

/** The form input as a source, or the field that is wrong. */
export function parseSource(input: SkillSource): Parsed {
  const source = { repo: input.repo.trim(), ref: input.ref.trim(), manifest: input.manifest.trim() };
  if (!REPO_RE.test(source.repo)) return { error: 'repo' };
  if (!REF_RE.test(source.ref)) return { error: 'ref' };
  if (!manifestOk(source.manifest)) return { error: 'manifest' };
  return { source };
}

const EMPTY: ReadonlyMap<string, SourceSetting> = new Map();

const sourcesOf = memoize((scope: ScopeEvents): ReadonlyMap<string, SourceSetting> => {
  const found = new Map<string, SourceSetting>();
  for (const entry of scope.entries.values()) {
    if ((entry.status !== 'verified' && entry.status !== 'locked') || entry.header!.kind !== KIND) continue;
    const target = entry.header!.ref as string;
    const known = found.get(target);
    if (known !== undefined && known.seq > entry.scopeSeq) continue;
    // a newest event whose key this browser lacks may name a source: the runner keeps it as unreadable too
    const locked = entry.status === 'locked';
    const source = locked ? false : checkSource(entry.body);
    found.set(target, {
      status: locked ? 'unreadable' : source === false ? 'invalid' : source === null ? 'removed' : 'set',
      seq: entry.scopeSeq,
      source: source === false ? null : source,
      author: entry.header!.author as string,
      setting: entry.header!.id as string,
    });
  }
  return found;
});

/** The newest verified setting per target of the organization (module comment; stable per scope state). */
export const selectSources =
  (org: string) =>
  (state: StoreState): ReadonlyMap<string, SourceSetting> => {
    const scope = state.events[org];
    return scope === undefined ? EMPTY : sourcesOf(scope);
  };

/** Reads the organization's `settings.skills` events into the store (`selectSources` shows them). */
export const loadSources = (context: TasksContext, org: string): Promise<number> =>
  pullOnce(context, org, org, { kinds: [KIND] });

/** The source a session of `wg` uses: the workgroup's override, else the organization's, else none. */
export function usedSource(
  sources: ReadonlyMap<string, SourceSetting>,
  org: string,
  wg: string | null,
): UsedSource | null {
  const candidates: [UsedSource['origin'], SourceSetting | undefined][] = [
    ['wg', wg === null ? undefined : sources.get(wg)],
    ['org', sources.get(org)],
  ];
  for (const [origin, setting] of candidates) {
    if (setting !== undefined && setting.status !== 'removed') return { origin, ...setting };
  }
  return null;
}

/** A refused save with a catalog code. */
export class SkillsError extends Error {
  readonly code: string;

  constructor(code: string) {
    super(code);
    this.name = 'SkillsError';
    this.code = code;
  }
}

function refuse(code: string): never {
  throw new SkillsError(code);
}

/** Seals and sends a setting of `target` (the organization or one of its workgroups); returns its `scope_seq`. */
export async function saveSource(
  context: TasksContext,
  input: { readonly org: string; readonly target: string; readonly source: SkillSource | null },
): Promise<number> {
  const { store } = context;
  const { userId, identity } = store.getState().me;
  const entry = orgEntry(store.getState().orgs, input.org);
  if (userId === null || identity === null) refuse('unauthorized');
  if (entry.blocked !== null) refuse(entry.blocked.code);
  const log = entry.log ?? refuse('log_empty');
  if (!log.state.isAdmin(userId)) refuse('forbidden');
  if (input.target !== input.org && !log.state.workgroups.has(input.target)) refuse('params_invalid');
  if (checkSource({ source: input.source }) === false) refuse('params_invalid');
  const epoch = log.state.epoch(ORG, input.org);
  const key = entry.keys.get(epochKey(ORG, input.org, epoch)) ?? refuse('epoch_stale');
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org: input.org,
    scope: ORG,
    scope_id: input.org,
    epoch,
    author: userId,
    kind: KIND,
    ts: formatTime(now),
    lh: log.head.seq,
    ref: input.target,
  });
  const event = await sealEvent(key, header, bodyJson({ source: input.source }), identity.sig.privateKey);
  const answer = await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : undefined;
  if (!isRecord(result) || result.id !== header.id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  await context.ingest(input.org, input.org, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
  return result.scope_seq as number;
}

export interface RecentStart {
  readonly at: string;
  readonly taskId: string | null;
  readonly sessionId: string | null;
  readonly outcome: string | null;
  readonly origin: string | null;
  readonly sha: string | null;
  readonly skills: number | null;
  readonly error: string | null;
}

const text = (value: unknown): string | null => (typeof value === 'string' ? value : null);

/** The newest starts that recorded a skill set (of `wg` when given), newest first. */
export async function loadRecent(context: TasksContext, org: string, wg: string | null): Promise<RecentStart[]> {
  const query = new URLSearchParams({ action: AUDIT_ACTION, limit: String(RECENT) });
  if (wg !== null) query.set('wg', wg);
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/audit?${query.toString()}`);
  const rows = isRecord(answer) && Array.isArray(answer.rows) ? answer.rows : [];
  return rows
    .filter(isAuditRow)
    .filter((row) => row.action === AUDIT_ACTION)
    .map((row) => ({
      at: row.at,
      taskId: row.task_id,
      sessionId: row.session_id,
      outcome: text(row.detail.outcome),
      origin: text(row.detail.origin),
      sha: text(row.detail.sha),
      skills: typeof row.detail.skills === 'number' ? row.detail.skills : null,
      error: text(row.detail.error),
    }));
}
