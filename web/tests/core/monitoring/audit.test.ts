// U-WEB-audit-filters: the filter state (URL query and the hub's query with the time window), rows, pages, the
// verification and the event links of the audit view (06-web.md section 9.2, 03-api.md section 4.11).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  ACTION_GROUPS,
  AUDIT_ACTIONS,
  AUDIT_PAGE,
  actorName,
  targetName,
  auditTarget,
  eventLink,
  filterQuery,
  agentMarker,
  isAuditRow,
  NO_FILTERS,
  parseAuditPage,
  parseFilters,
  parseVerify,
} from '../../../src/core/monitoring/audit';
import { HubError } from '../../../src/core/net/signedFetch';
import { auditRow, DEV, iso, ORG, S1, T0, TASK, WG } from './fixtures';

describe('actions', () => {
  it('equals the closed list of the contracts', () => {
    const file = join(import.meta.dirname, '../../../../contracts/enums/audit-actions.json');
    const contract = (JSON.parse(readFileSync(file, 'utf8')) as { actions: { action: string }[] }).actions;
    expect([...AUDIT_ACTIONS]).toEqual(contract.map((item) => item.action).sort());
    // the reads of the cost monitoring (ADR-1010 section 5) and of auto-merge (ADR-695)
    expect(AUDIT_ACTIONS).toEqual(
      expect.arrayContaining(['read.org.costs', 'read.org.costs.person', 'read.workgroup.auto_merge', 'pr.auto_merge']),
    );
    // whether the hub leads the pull requests of a workgroup, its read and its change (owner order of 2026-12-28)
    expect(AUDIT_ACTIONS).toEqual(expect.arrayContaining(['read.workgroup.hub_leads', 'workgroup.hub_leads']));
    // the read and the settings of the AI value overview (ADR-1164 sections 4 and 5)
    expect(AUDIT_ACTIONS).toEqual(expect.arrayContaining(['read.org.costs.value', 'org.ai_value_settings']));
    // conflict auto-fix (ADR-1088 section 10): its order events and the setting; the first version's recheck is gone
    expect(AUDIT_ACTIONS).toEqual(expect.arrayContaining(['pr.auto_fix', 'pr.auto_fix_setting']));
    expect(AUDIT_ACTIONS).not.toContain('pr.recheck');
    // the merge managers (ADR-1660, owner decision of 2026-12-18)
    expect(AUDIT_ACTIONS).toEqual(
      expect.arrayContaining(['org.merge_manager', 'org.merge_manager_end', 'read.org.merge_managers']),
    );
    expect(ACTION_GROUPS).toContain('log');
    expect(ACTION_GROUPS).toContain('read');
    expect([...ACTION_GROUPS]).toEqual([...ACTION_GROUPS].sort());
  });
});

describe('filter state', () => {
  it('reads the URL query and drops malformed values', () => {
    expect(parseFilters(new URLSearchParams(''))).toEqual(NO_FILTERS);
    const query = new URLSearchParams({
      action: 'operation',
      actor: ORG,
      wg: WG,
      task: 'not-a-uuid',
      session: S1,
      on_behalf_of: ORG,
      from: iso(T0),
      to: 'later',
    });
    expect(parseFilters(query)).toEqual({
      action: 'operation',
      actor: ORG,
      wg: WG,
      task: null,
      session: S1,
      on_behalf_of: ORG,
      from: T0,
      to: null,
    });
    expect(parseFilters(new URLSearchParams({ on_behalf_of: 'someone' })).on_behalf_of).toBeNull();
    expect(parseFilters(new URLSearchParams({ action: 'Bad Action', from: '' })).action).toBeNull();
    expect(parseFilters(new URLSearchParams({ action: 'a'.repeat(97) })).action).toBeNull();
  });

  it('writes the URL query with the time window as header times', () => {
    const filters = { ...NO_FILTERS, action: 'log', task: TASK, from: T0, to: T0 + 1000 };
    expect(filterQuery(filters)).toBe(
      `action=log&task=${TASK}&from=${encodeURIComponent(iso(T0))}&to=${encodeURIComponent(iso(T0 + 1000))}`,
    );
    expect(parseFilters(new URLSearchParams(filterQuery(filters)))).toEqual(filters);
    expect(filterQuery(NO_FILTERS)).toBe('');
  });

  it('builds the page requests with every filter: the hub applies the time window (rule E-58)', () => {
    expect(auditTarget(ORG, NO_FILTERS, null)).toBe(`/v1/orgs/${ORG}/audit?limit=${AUDIT_PAGE}`);
    expect(auditTarget(ORG, { ...NO_FILTERS, wg: WG }, 'cursor')).toBe(
      `/v1/orgs/${ORG}/audit?wg=${WG}&limit=${AUDIT_PAGE}&before=cursor`,
    );
    expect(auditTarget(ORG, { ...NO_FILTERS, from: T0, to: T0 + 999 }, null)).toBe(
      `/v1/orgs/${ORG}/audit?from=${encodeURIComponent(iso(T0))}&to=${encodeURIComponent(iso(T0 + 999))}&limit=${AUDIT_PAGE}`,
    );
    expect(auditTarget(ORG, { ...NO_FILTERS, wg: WG }, 'cursor', undefined, 'oldest')).toBe(
      `/v1/orgs/${ORG}/audit?wg=${WG}&limit=${AUDIT_PAGE}&before=cursor&sort=oldest`,
    );
  });
});

describe('rows and pages', () => {
  it('checks rows', () => {
    expect(isAuditRow(auditRow(1, T0))).toBe(true);
    expect(isAuditRow(auditRow(1, T0, { detail: { a: 'x', b: 2, c: true, d: null } }))).toBe(true);
    expect(isAuditRow(auditRow(1, T0, { detail: { a: {} } }))).toBe(false);
    expect(isAuditRow({ ...auditRow(1, T0), agent_id: '01a1ee56-5e00-7242-9e24-f87629ad2977' })).toBe(true);
    expect(isAuditRow({ ...auditRow(1, T0), agent_id: 7 })).toBe(false);
    const byAgent = { ...auditRow(1, T0), agent_id: 'a1' };
    const names = (id: string) => (id === 'a1' ? 'Claude Code' : null);
    expect(agentMarker(byAgent, names)).toBe('Claude Code');
    expect(agentMarker({ ...byAgent, agent_id: 'a2' }, names)).toBeNull();
    expect(agentMarker(auditRow(1, T0), names)).toBeUndefined();
    expect(isAuditRow(auditRow(1, T0, { detail: null }))).toBe(false);
    expect(isAuditRow(auditRow(1, T0, { seq: 1.5 }))).toBe(false);
    expect(isAuditRow(auditRow(1, T0, { at: 5 }))).toBe(false);
    expect(isAuditRow(auditRow(1, T0, { at: 'soon' }))).toBe(false);
    expect(isAuditRow(auditRow(1, T0, { result: null }))).toBe(false);
    expect(isAuditRow(auditRow(1, T0, { device_id: 4 }))).toBe(false);
    expect(isAuditRow(null)).toBe(false);
    expect(isAuditRow(auditRow(1, T0, { on_behalf_of: ORG }))).toBe(true);
    expect(isAuditRow(auditRow(1, T0, { on_behalf_of: null }))).toBe(false);
  });

  it('parses pages', () => {
    expect(parseAuditPage({ rows: [auditRow(2, T0), { seq: 'x' }], next_before: 'c' })).toEqual({
      rows: [auditRow(2, T0)],
      next: 'c',
      actors: {},
    });
    expect(parseAuditPage({ rows: [], next_before: null }).next).toBeNull();
    expect(() => parseAuditPage({ rows: {} })).toThrow(HubError);
    expect(() => parseAuditPage(null)).toThrow(HubError);
  });

  it('parses the verification', () => {
    const head = { seq: 9, hash: 'a'.repeat(64) };
    const checkpoint = { hub_key_id: 'hub-1', seq: 8, hash: 'b'.repeat(64), published_at: iso(T0), signature: 'sig' };
    expect(parseVerify({ ok: true, head, checkpoint })).toEqual({
      ok: true,
      state: null,
      head,
      checkpoint: { hub_key_id: 'hub-1', seq: 8, hash: 'b'.repeat(64), published_at: iso(T0) },
      stored: null,
      proof: null,
      anchor: null,
    });
    expect(parseVerify({ ok: false, head, checkpoint: null })).toEqual({
      ok: false,
      state: null,
      head,
      checkpoint: null,
      stored: null,
      proof: null,
      anchor: null,
    });
    const stored = {
      verified: { seq: 7, hash: 'c'.repeat(64), at: iso(T0) },
      unverified: 2,
      broken_seq: null,
      swept: { started_at: iso(T0), seq: 5 },
    };
    expect(parseVerify({ ok: true, head, checkpoint: null, ...stored }).stored).toEqual({
      verified: { seq: 7, hash: 'c'.repeat(64), at: iso(T0) },
      unverified: 2,
      brokenSeq: null,
      swept: { startedAt: iso(T0), seq: 5 },
    });
    const first = { verified: { seq: 0, hash: '0'.repeat(64), at: null }, unverified: 9, broken_seq: 3, swept: null };
    expect(parseVerify({ ok: false, head, checkpoint: null, ...first }).stored).toEqual({
      verified: { seq: 0, hash: '0'.repeat(64), at: null },
      unverified: 9,
      brokenSeq: 3,
      swept: null,
    });
    for (const bad of [
      null,
      { ok: 'yes', head, checkpoint: null },
      { ok: true, head: { seq: 1 }, checkpoint: null },
      { ok: true, head, checkpoint: { ...checkpoint, hub_key_id: 1 } },
      { ok: true, head, checkpoint: { ...checkpoint, published_at: null } },
      { ok: true, head, checkpoint: 'x' },
      { ok: true, head, checkpoint: null, ...stored, verified: { seq: 7 } },
      { ok: true, head, checkpoint: null, ...stored, verified: { ...stored.verified, at: 5 } },
      { ok: true, head, checkpoint: null, ...stored, unverified: -1 },
      { ok: true, head, checkpoint: null, ...stored, unverified: undefined },
      { ok: true, head, checkpoint: null, ...stored, broken_seq: 'x' },
      { ok: true, head, checkpoint: null, ...stored, swept: 'x' },
      { ok: true, head, checkpoint: null, ...stored, swept: { started_at: 1, seq: 5 } },
      { ok: true, head, checkpoint: null, ...stored, swept: { started_at: iso(T0), seq: -1 } },
    ]) {
      expect(() => parseVerify(bad)).toThrow(HubError);
    }
  });

  it("takes the hub's state as it comes", () => {
    const head = { seq: 9, hash: 'a'.repeat(64) };
    for (const state of ['intact', 'pending', 'broken']) {
      expect(parseVerify({ ok: true, state, head, checkpoint: null }).state).toBe(state);
    }
    const stored = { verified: { seq: 3, hash: 'c'.repeat(64), at: iso(T0) }, unverified: 6, swept: null };
    const row = parseVerify({ ok: false, state: 'broken_row', head, checkpoint: null, ...stored, broken_seq: 4 });
    expect([row.state, row.stored?.brokenSeq]).toEqual(['broken_row', 4]);
    expect(parseVerify({ ok: true, head, checkpoint: null }).state).toBeNull(); // a hub before ADR-1191
    for (const state of ['ok', 'broken-row', null, 1]) {
      expect(() => parseVerify({ ok: true, state, head, checkpoint: null })).toThrow(HubError);
    }
    // a broken row without its row is refused: without the stored fields, and with broken_seq null
    expect(() => parseVerify({ ok: false, state: 'broken_row', head, checkpoint: null })).toThrow(HubError);
    expect(() =>
      parseVerify({ ok: false, state: 'broken_row', head, checkpoint: null, ...stored, broken_seq: null }),
    ).toThrow(HubError);
  });

  it('takes the proof and the signed anchor as the hub sends them', () => {
    const head = { seq: 9, hash: 'a'.repeat(64) };
    const base = { ok: true, state: 'intact', head, checkpoint: null };
    const anchor = {
      hub_key_id: 'hub-1',
      seq: 5,
      hash: 'b'.repeat(64),
      kept: 3,
      kept_digest: 'c'.repeat(64),
      removed: 2,
      removed_first: 2,
      removed_last: 3,
      session_reads_before: iso(T0),
      device_reads_before: iso(T0),
      published_at: iso(T0),
      signature: 'sig',
    };
    expect(parseVerify({ ...base, proof: 'from_anchor', anchor })).toMatchObject({
      proof: 'from_anchor',
      anchor: {
        hub_key_id: 'hub-1',
        seq: 5,
        hash: 'b'.repeat(64),
        published_at: iso(T0),
        removed: 2,
        removed_first: 2,
        removed_last: 3,
      },
    });
    expect(parseVerify({ ...base, proof: 'full', anchor: null })).toMatchObject({ proof: 'full', anchor: null });
    // a hub before the anchor sends neither, or a null anchor alone
    expect(parseVerify({ ...base, anchor: null })).toMatchObject({ proof: null, anchor: null });
    for (const bad of [
      { proof: 'partial', anchor: null },
      { proof: 'full', anchor },
      { proof: 'full' },
      { anchor },
      { proof: 'from_anchor', anchor: null },
      { proof: 'from_anchor' },
      { proof: 'from_anchor', anchor: { ...anchor, hash: 1 } },
      { proof: 'from_anchor', anchor: { ...anchor, seq: -1 } },
      { proof: 'from_anchor', anchor: { ...anchor, hub_key_id: null } },
      { proof: 'from_anchor', anchor: { ...anchor, published_at: 5 } },
      { proof: 'from_anchor', anchor: { ...anchor, removed: -1 } },
      { proof: 'from_anchor', anchor: { ...anchor, removed_first: 'x' } },
      { proof: 'from_anchor', anchor: { ...anchor, removed_last: 1.5 } },
    ]) {
      expect(() => parseVerify({ ...base, ...bad })).toThrow(HubError);
    }
  });

  it('links the referenced event to its session or task', () => {
    const row = (extra: Record<string, unknown>) => parseAuditPage({ rows: [auditRow(1, T0, extra)] }).rows[0]!;
    expect(eventLink(ORG, row({ event_id: 'e', session_id: S1, task_id: TASK }))).toBe(`/o/${ORG}/s/${S1}`);
    expect(eventLink(ORG, row({ event_id: 'e', task_id: TASK }))).toBe(`/o/${ORG}/t/${TASK}`);
    expect(eventLink(ORG, row({ event_id: 'e', device_id: DEV }))).toBeNull();
    expect(eventLink(ORG, row({ task_id: TASK }))).toBeNull();
  });
});

describe('names', () => {
  const names = {
    member: (id: string) => (id === ORG ? 'Ada' : null),
    device: (id: string) => (id === DEV ? 'Mac' : null),
  };
  const row = (extra: Record<string, unknown>) => parseAuditPage({ rows: [auditRow(1, T0, extra)] }).rows[0]!;

  it('names users and devices as actors', () => {
    expect(actorName(row({}), names)).toBe('Ada');
    expect(actorName(row({ actor_kind: 'device', actor_id: DEV }), names)).toBe('Mac');
    expect(actorName(row({ actor_kind: 'hub', actor_id: null }), names)).toBeNull();
    expect(actorName(row({ actor_kind: 'session', actor_id: S1 }), names)).toBeNull();
  });

  it('names user and device targets', () => {
    expect(targetName(row({ target_kind: 'user', target_id: ORG }), names)).toBe('Ada');
    expect(targetName(row({ target_kind: 'device', target_id: DEV }), names)).toBe('Mac');
    expect(targetName(row({ target_kind: 'invite', target_id: 'inv' }), names)).toBeNull();
    expect(targetName(row({}), names)).toBeNull();
  });
});
