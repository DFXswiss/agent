// Organization skill sets (06-web.md section 8.2b, ADR-433): the body and form rules, the newest verified setting per
// target, the source a workgroup's sessions use, sealing and sending (admins only) and the newest starts.
import { describe, expect, it } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { epochKey, ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  checkSource,
  KIND,
  loadRecent,
  loadSources,
  manifestOk,
  parseSource,
  REF_RE,
  saveSource,
  selectSources,
  type SkillSource,
  usedSource,
} from '../../../src/core/org-skills/skills';
import type { EventEntry } from '../../../src/core/store/slices/events';
import { putEvents } from '../../../src/core/store/slices/events';
import { blockOrg, ensureOrg, orgEntry } from '../../../src/core/store/slices/orgs';
import { taskWorld, type TaskWorld } from '../tasks/world';

const SOURCE: SkillSource = { repo: 'example-org/team-skills', ref: 'main', manifest: 'skills.json' };
const OVERRIDE: SkillSource = { repo: 'example-org/wg-skills', ref: 'a'.repeat(40), manifest: 's/skills.json' };

describe('the rules of a source', () => {
  it('accepts plain manifest paths only', () => {
    expect(manifestOk('skills.json')).toBe(true);
    expect(manifestOk('claude/team/skills.json')).toBe(true);
    expect(manifestOk('a/CLAUDE.md')).toBe(true); // only read by the runner, never installed into a session
    for (const path of ['', 'a'.repeat(256), '.claude/s.json', 'a/.hidden', 'a//b', 'a\\b', 'a\nb', 'ä.json'])
      expect(manifestOk(path)).toBe(false);
  });

  it('accepts branches and commits, never a path out of the refs', () => {
    for (const ref of ['main', 'release/v1', 'a'.repeat(40)]) expect(REF_RE.test(ref)).toBe(true);
    for (const ref of ['', '/main', 'a//b', 'a..b', 'x.', 'x/', 'a@{1}', 'a b']) expect(REF_RE.test(ref)).toBe(false);
  });

  it('reads a body as the contract allows it', () => {
    expect(checkSource({ source: SOURCE })).toEqual(SOURCE);
    expect(checkSource({ source: null })).toBeNull();
    for (const body of [
      null,
      {},
      { source: SOURCE, extra: 1 },
      { source: 'x' },
      { source: { repo: 'a/b', ref: 'main' } },
      { source: { ...SOURCE, repo: 7 } },
      { source: { ...SOURCE, repo: 'not a repo' } },
      { source: { ...SOURCE, ref: '../x' } },
      { source: { ...SOURCE, manifest: '.claude/x' } },
      // the contract's skill_ref and skill_manifest_path (review 1 round 9 of #433)
      { source: { ...SOURCE, ref: 'v1+2' } },
      { source: { ...SOURCE, manifest: '.github/skills.json' } },
      { source: { ...SOURCE, manifest: 'a\\b' } },
      { source: { ...SOURCE, manifest: 'ä.json' } },
    ])
      expect(checkSource(body)).toBe(false);
    for (const manifest of ['team/a b/skills.json', 'docs/CLAUDE.md'])
      expect(checkSource({ source: { ...SOURCE, manifest } })).not.toBe(false);
  });

  it('parses the form input and names the wrong field', () => {
    expect(parseSource({ repo: ' example-org/team-skills ', ref: 'main ', manifest: ' skills.json' })).toEqual({
      source: SOURCE,
    });
    expect(parseSource({ ...SOURCE, repo: 'x' })).toEqual({ error: 'repo' });
    expect(parseSource({ ...SOURCE, ref: 'a..b' })).toEqual({ error: 'ref' });
    expect(parseSource({ ...SOURCE, manifest: '.x' })).toEqual({ error: 'manifest' });
  });
});

function entry(
  t: TaskWorld,
  seq: number,
  ref: string,
  body: unknown,
  status: EventEntry['status'] = 'verified',
  kind = KIND,
): EventEntry {
  const header = { kind, author: t.me.id, id: `s${seq}`, ref };
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status,
    code: null,
    header,
    body,
  };
}

describe('selectSources and usedSource', () => {
  it('keeps the newest verified setting per target and finds the one a workgroup uses', async () => {
    const t = await taskWorld();
    expect(selectSources(t.org)(t.store.getState()).size).toBe(0);
    expect(usedSource(selectSources(t.org)(t.store.getState()), t.org, t.wg)).toBeNull();
    putEvents(t.store, t.org, [
      entry(t, 5, t.org, { source: SOURCE }),
      entry(t, 3, t.org, { source: OVERRIDE }),
      entry(t, 6, t.wg, { source: OVERRIDE }),
      entry(t, 7, 'other-wg', { source: 'broken' }),
      entry(t, 8, t.org, { source: null }, 'unverifiable'),
      entry(t, 9, t.org, { name: 'x' }, 'verified', 'org.profile'),
    ]);
    const sources = selectSources(t.org)(t.store.getState());
    expect(sources.get(t.org)).toEqual({ status: 'set', seq: 5, source: SOURCE, author: t.me.id, setting: 's5' });
    expect(sources.get('other-wg')).toMatchObject({ status: 'invalid', source: null });
    expect(usedSource(sources, t.org, t.wg)).toMatchObject({ origin: 'wg', source: OVERRIDE });
    expect(usedSource(sources, t.org, null)).toMatchObject({ origin: 'org', source: SOURCE });
    expect(usedSource(sources, t.org, 'third-wg')).toMatchObject({ origin: 'org' });
    putEvents(t.store, t.org, [entry(t, 10, t.wg, { source: null }), entry(t, 11, t.org, { source: null })]);
    const removed = selectSources(t.org)(t.store.getState());
    expect(removed.get(t.wg)).toMatchObject({ status: 'removed', source: null });
    expect(usedSource(removed, t.org, t.wg)).toBeNull();
    // a newest event whose key this browser lacks names the setting in use, unreadable (as the runner keeps it)
    putEvents(t.store, t.org, [entry(t, 12, t.org, { source: SOURCE }, 'locked')]);
    const locked = selectSources(t.org)(t.store.getState());
    expect(locked.get(t.org)).toMatchObject({ status: 'unreadable', source: null, seq: 12 });
    expect(usedSource(locked, t.org, t.wg)).toMatchObject({ origin: 'org', status: 'unreadable' });
  });
});

describe('saveSource', () => {
  const answer = (t: TaskWorld, seq: number) =>
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.org, scope_seq: seq }] };
    });

  it('seals the source with the organization key, ref = the target, and reads it back', async () => {
    const t = await taskWorld();
    answer(t, 21);
    expect(await saveSource(t.context, { org: t.org, target: t.wg, source: OVERRIDE })).toBe(21);
    const sent = (
      t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: Record<string, unknown> } }[] }
    ).events[0]!.event;
    expect(sent.header).toMatchObject({ kind: KIND, scope: 'org', scope_id: t.org, ref: t.wg, wg: '', task: '' });
    const key = orgEntry(t.store.getState().orgs, t.org).keys.get(epochKey(ORG, t.org, sent.header.epoch as number))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, sent, t.me.identity.sigPublic())))).toEqual({ source: OVERRIDE });
    expect(t.ingested[0]).toMatchObject({ org: t.org, scope: t.org });
    expect(await saveSource(t.context, { org: t.org, target: t.org, source: null })).toBe(21);
  });

  it('refuses members, unknown targets, invalid sources, missing keys, blocked and unknown orgs and anonymous users', async () => {
    const member = await taskWorld({ member: true });
    await expect(
      saveSource(member.context, { org: member.org, target: member.org, source: SOURCE }),
    ).rejects.toMatchObject({
      code: 'forbidden',
    });
    const t = await taskWorld();
    await expect(saveSource(t.context, { org: t.org, target: 'not-a-wg', source: SOURCE })).rejects.toMatchObject({
      code: 'params_invalid',
    });
    await expect(
      saveSource(t.context, { org: t.org, target: t.org, source: { ...SOURCE, repo: 'x' } }),
    ).rejects.toMatchObject({ code: 'params_invalid' });
    const keyless = await taskWorld();
    keyless.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [keyless.org]: { ...orgs.byId[keyless.org]!, keys: new Map() } },
    }));
    await expect(
      saveSource(keyless.context, { org: keyless.org, target: keyless.org, source: SOURCE }),
    ).rejects.toMatchObject({
      code: 'epoch_stale',
    });
    ensureOrg(t.store, 'other-org');
    await expect(
      saveSource(t.context, { org: 'other-org', target: 'other-org', source: SOURCE }),
    ).rejects.toMatchObject({
      code: 'log_empty',
    });
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
    await expect(saveSource(t.context, { org: t.org, target: t.org, source: SOURCE })).rejects.toMatchObject({
      code: 'log_fork',
    });
    t.store.reset();
    await expect(saveSource(t.context, { org: t.org, target: t.org, source: SOURCE })).rejects.toMatchObject({
      code: 'unauthorized',
    });
  });

  it('refuses an answer for another event', async () => {
    const t = await taskWorld();
    for (const reply of [{ results: [{ id: 'other', scope_seq: 1 }] }, { results: [] }, null]) {
      t.client.on('POST /v1/events', () => reply);
      await expect(saveSource(t.context, { org: t.org, target: t.org, source: SOURCE })).rejects.toBeInstanceOf(
        HubError,
      );
    }
  });
});

describe('loadSources and loadRecent', () => {
  it('pulls the settings of the organization scope', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
    await loadSources(t.context, t.org);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=settings.skills');
  });

  it('lists the starts of the audit, newest first, and leaves out malformed rows', async () => {
    const t = await taskWorld();
    const row = (detail: Record<string, unknown>, action = 'session.skills') => ({
      seq: 1,
      at: '2026-12-02T12:00:00.000Z',
      actor_id: null,
      actor_kind: 'device',
      action,
      result: 'ok',
      org_id: t.org,
      wg_id: t.wg,
      task_id: 't1',
      session_id: 's1',
      device_id: null,
      target_kind: 'session',
      target_id: 's1',
      detail,
      event_id: null,
    });
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({
      rows: [
        row({ outcome: 'loaded', origin: 'org', sha: 'b'.repeat(40), skills: 3, error: null }),
        row({ outcome: 'failed', origin: 'wg', sha: null, skills: 0, error: 'source_not_found' }),
        row({ outcome: 'loaded', skills: 'x' }),
        row({}, 'session.failed'),
        { seq: 'bad' },
      ],
    }));
    const found = await loadRecent(t.context, t.org, t.wg);
    expect(found).toEqual([
      {
        at: '2026-12-02T12:00:00.000Z',
        taskId: 't1',
        sessionId: 's1',
        outcome: 'loaded',
        origin: 'org',
        sha: 'b'.repeat(40),
        skills: 3,
        error: null,
      },
      {
        at: '2026-12-02T12:00:00.000Z',
        taskId: 't1',
        sessionId: 's1',
        outcome: 'failed',
        origin: 'wg',
        sha: null,
        skills: 0,
        error: 'source_not_found',
      },
      {
        at: '2026-12-02T12:00:00.000Z',
        taskId: 't1',
        sessionId: 's1',
        outcome: 'loaded',
        origin: null,
        sha: null,
        skills: null,
        error: null,
      },
    ]);
    const target = t.client.of(`GET /v1/orgs/${t.org}/audit`)[0]!.target;
    expect(target).toContain('action=session.skills');
    expect(target).toContain(`wg=${t.wg}`);
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => null);
    expect(await loadRecent(t.context, t.org, null)).toEqual([]);
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)[1]!.target).not.toContain('wg=');
  });
});
