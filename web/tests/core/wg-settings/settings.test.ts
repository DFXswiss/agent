// Workgroup settings (06-web.md section 8.1, 03-api.md section 9): form parsing with the repository regex and the
// pattern set, the newest verified `settings.workgroup` event, sealing and sending with the concurrent-edit check.
import { describe, expect, it, vi } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { formatTime, parseTime } from '../../../src/core/encoding/time';
import { WINDOW_SECONDS } from '../../../src/core/net/responseCheck';
import { HubError } from '../../../src/core/net/signedFetch';
import type { EventEntry } from '../../../src/core/store/slices/events';
import { putEvents } from '../../../src/core/store/slices/events';
import { blockOrg, ensureOrg, orgEntry } from '../../../src/core/store/slices/orgs';
import { epochKey, WG } from '../../../src/core/log/state';
import {
  checkBody,
  constraintsBody,
  constraintsRef,
  DEFAULTS,
  keptDiffers,
  loadCompared,
  publishConstraints,
  publishNewest,
  mergeValues,
  parseConstraints,
  parseSettings,
  REPO_RE,
  orderOf,
  saveSettings,
  selectCurrent,
  settingsOf,
  signedInTime,
  toInput,
} from '../../../src/core/wg-settings/settings';
import { taskWorld, type TaskWorld } from '../tasks/world';

const VALID = { repositories: ['dfx/agent'], protected_branches: ['main'], pr_draft_default: false };

describe('parseSettings', () => {
  it('lowercases and de-duplicates repositories, keeps patterns and the draft flag', () => {
    expect(
      parseSettings({
        repositories: ' DFX/Agent \n\ndfx/agent\nowner/name.js',
        protectedBranches: 'main\nrelease/*\nmain',
        prDraftDefault: false,
      }),
    ).toEqual({
      ok: true,
      settings: {
        repositories: ['dfx/agent', 'owner/name.js'],
        protected_branches: ['main', 'release/*'],
        pr_draft_default: false,
      },
    });
  });

  it('reports each invalid line and too long lists', () => {
    const result = parseSettings({
      repositories: 'ok/repo\nno-slash\nbad/re po',
      protectedBranches: 'ma in',
      prDraftDefault: true,
    });
    expect(result).toEqual({
      ok: false,
      errors: [
        { field: 'repositories', line: 2, code: 'repo_invalid', value: 'no-slash' },
        { field: 'repositories', line: 3, code: 'repo_invalid', value: 'bad/re po' },
        { field: 'protected_branches', line: 1, code: 'pattern_invalid', value: 'ma in' },
      ],
    });
    const many = Array.from({ length: 101 }, (_, i) => `b${i}`).join('\n');
    expect(parseSettings({ repositories: '', protectedBranches: many, prDraftDefault: true })).toEqual({
      ok: false,
      errors: [{ field: 'protected_branches', line: 0, code: 'too_many', value: '101' }],
    });
  });

  it('applies the regex of 03-api.md section 9', () => {
    expect(REPO_RE.test(`${'a'.repeat(39)}/${'b'.repeat(100)}`)).toBe(true);
    expect(REPO_RE.test(`${'a'.repeat(40)}/b`)).toBe(false);
    expect(REPO_RE.test(`a/${'b'.repeat(101)}`)).toBe(false);
    expect(REPO_RE.test('a_b/c')).toBe(false);
    expect(REPO_RE.test('a/b/c')).toBe(false);
  });

  it('round-trips through the form input', () => {
    expect(parseSettings(toInput(VALID))).toEqual({ ok: true, settings: VALID });
    expect(toInput(DEFAULTS).protectedBranches).toBe(''); // ADR-079: no default
  });
});

describe('checkBody', () => {
  it('accepts the contract shape only', () => {
    expect(checkBody(VALID)).toEqual(VALID);
    for (const bad of [
      null,
      { ...VALID, extra: 1 },
      { ...VALID, repositories: ['DFX/agent'] },
      { ...VALID, protected_branches: ['a b'] },
      { ...VALID, pr_draft_default: 'yes' },
      { ...VALID, repositories: 'dfx/agent' },
    ]) {
      expect(checkBody(bad)).toBeNull();
    }
  });
});

/** A settings event at `seq`, signed at `ts` (default: `seq` seconds after 12:00, later positions signed later). */
function entry(
  t: TaskWorld,
  seq: number,
  body: unknown,
  status: EventEntry['status'] = 'verified',
  kind = 'settings.workgroup',
  ts = `2026-11-21T12:00:${String(seq).padStart(2, '0')}.000Z`,
  id = `s${seq}`,
): EventEntry {
  const header = { kind, author: t.me.id, id, ts };
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status,
    code: null,
    header,
    body,
  };
}

describe('selectCurrent', () => {
  it('is the newest verified settings event; invalid bodies are reported', async () => {
    const t = await taskWorld();
    expect(selectCurrent(t.wg)(t.store.getState())).toEqual({ status: 'none' });
    putEvents(t.store, t.wg, [
      entry(t, 5, VALID),
      entry(t, 3, { ...VALID, pr_draft_default: true }),
      entry(t, 9, VALID, 'unverifiable'),
      entry(t, 8, { title: 'x' }, 'verified', 'task.meta'),
    ]);
    const current = selectCurrent(t.wg)(t.store.getState());
    const ts5 = '2026-11-21T12:00:05.000Z';
    expect(current).toEqual({ status: 'set', seq: 5, ts: ts5, id: 's5', settings: VALID, author: t.me.id });
    expect(settingsOf(current)).toEqual(VALID);
    expect(orderOf(current)).toBe(`${ts5} s5`);
    putEvents(t.store, t.wg, [entry(t, 6, { junk: true })]);
    const invalid = selectCurrent(t.wg)(t.store.getState());
    expect(invalid).toEqual({ status: 'invalid', seq: 6, ts: '2026-11-21T12:00:06.000Z', id: 's6' });
    expect(settingsOf(invalid)).toEqual(DEFAULTS);
    expect(orderOf({ status: 'none' })).toBe('');
  });

  it('orders by the signed time, then the event ID, never by the scope position', async () => {
    const t = await taskWorld();
    const later = '2026-11-21T12:40:00.000Z';
    putEvents(t.store, t.wg, [
      entry(t, 1, VALID, 'verified', 'settings.workgroup', later),
      entry(t, 2, { ...VALID, repositories: [] }, 'verified', 'settings.workgroup', '2026-11-21T12:20:00.000Z'),
    ]);
    expect(selectCurrent(t.wg)(t.store.getState())).toMatchObject({ seq: 1, ts: later, settings: VALID });
    const same = '2026-11-21T12:50:00.000Z';
    putEvents(t.store, t.wg, [
      entry(t, 3, { ...VALID, pr_draft_default: true }, 'verified', 'settings.workgroup', same, 'b'),
      entry(t, 4, { ...VALID, repositories: [] }, 'verified', 'settings.workgroup', same, 'a'),
    ]);
    expect(selectCurrent(t.wg)(t.store.getState())).toMatchObject({ seq: 3, ts: same });
  });
});

describe('saveSettings', () => {
  it('seals the settings with the workgroup key and reads the own event back', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 12, replayed: false }] };
    });
    const { order: saved, scopeSeq } = await saveSettings(t.context, {
      org: t.org,
      wg: t.wg,
      settings: VALID,
      base: '',
    });
    expect(scopeSeq).toBe(12);
    const sent = (
      t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: Record<string, unknown> } }[] }
    ).events[0]!.event;
    expect(sent.header).toMatchObject({
      kind: 'settings.workgroup',
      scope: 'wg',
      scope_id: t.wg,
      wg: t.wg,
      task: '',
      author: t.me.id,
      ts: formatTime(t.clock.now),
    });
    expect(saved).toBe(`${sent.header.ts as string} ${sent.header.id as string}`);
    const key = orgEntry(t.store.getState().orgs, t.org).keys.get(epochKey(WG, t.wg, sent.header.epoch as number))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, sent, t.me.identity.sigPublic())))).toEqual(VALID);
    expect(t.ingested).toEqual([
      { org: t.org, scope: t.wg, items: [{ scope_seq: 12, received_at: null, event: sent }] },
    ]);
  });

  it('publishes the merge constraints of the saved settings to the hub (ADR-1316 D-7)', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 12, replayed: false }] };
    });
    t.client.on(`PUT /v1/workgroups/${t.wg}/merge-constraints`, () => ({}));
    const settings = { ...VALID, merge_criteria: { github_approvals: 2 }, separate_duties: true };
    const { publication } = await saveSettings(t.context, { org: t.org, wg: t.wg, settings, base: '' });
    expect(publication).toEqual({ published: true });
    const sent = (t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: { id: string } } }[] })
      .events[0]!.event;
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/merge-constraints`).map((call) => call.body)).toEqual([
      {
        scope_seq: 12,
        event_id: sent.header.id,
        merge_criteria: { passed_verdicts: 0, verdict_profile: 'review', checks_green: false, github_approvals: 2 },
        separate_duties: true,
        protected_branches: ['main'],
      },
    ]);
  });

  it('names the digest of the merge constraints in the signed header of the settings event', async () => {
    // the same values as the hub's and the tool's tests: the three build one digest
    const none = 'mc1:deb6065397e7c59616ac33c47ccc317306d2e42b2816c1fdaf3929745c52276b';
    const strict = 'mc1:f7fc62578af52012121bbdb733faee5c2e9db03a6c40252aafb38b6a73a6b4cd';
    expect(await constraintsRef(DEFAULTS)).toBe(none);
    expect(await constraintsRef({ ...VALID, protected_branches: [], merge_criteria: {} })).toBe(none);
    const settings = {
      ...VALID,
      protected_branches: ['main', 'release/*'],
      merge_criteria: { passed_verdicts: 1, checks_green: true, github_approvals: 2 },
      separate_duties: true,
    };
    expect(await constraintsRef(settings)).toBe(strict);
    expect(await constraintsRef({ ...settings, protected_branches: ['release/*', 'main'] })).not.toBe(strict);
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 12, replayed: false }] };
    });
    t.client.on(`PUT /v1/workgroups/${t.wg}/merge-constraints`, () => ({}));
    await saveSettings(t.context, { org: t.org, wg: t.wg, settings, base: '' });
    const sent = (t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: { ref: string } } }[] })
      .events[0]!.event;
    expect(sent.header.ref).toBe(strict);
  });

  it('names a stored event whose constraints the hub refused, with its reason', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 3, replayed: false }] };
    });
    t.client.on(`PUT /v1/workgroups/${t.wg}/merge-constraints`, () => {
      throw new HubError('conflict', 409, { reason: 'settings_stale' });
    });
    const saved = await saveSettings(t.context, { org: t.org, wg: t.wg, settings: DEFAULTS, base: '' });
    expect(saved).toEqual({
      order: expect.stringContaining(' ') as unknown,
      scopeSeq: 3,
      publication: { published: false, reason: 'settings_stale' },
    });
    // a refusal is final: nothing is asked again
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/merge-constraints`)).toHaveLength(1);
    expect(t.ingested).toHaveLength(1);
    expect(constraintsBody(DEFAULTS, 0, null)).toEqual({
      scope_seq: 0,
      event_id: null,
      merge_criteria: { passed_verdicts: 0, verdict_profile: 'review', checks_green: false, github_approvals: 0 },
      separate_duties: false,
      protected_branches: [],
    });
  });

  it('refuses a save over a newer event unless told to overwrite', async () => {
    const t = await taskWorld();
    putEvents(t.store, t.wg, [entry(t, 5, VALID)]);
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 7 }] };
    });
    const older = '2026-11-21T12:00:04.000Z s4';
    await expect(saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: older })).rejects.toMatchObject(
      { code: 'settings_conflict' },
    );
    const saved = await saveSettings(t.context, {
      org: t.org,
      wg: t.wg,
      settings: VALID,
      base: older,
      overwrite: true,
    });
    expect(saved.order > orderOf(selectCurrent(t.wg)(t.store.getState()))).toBe(true);
    // the form started from the newest event: no conflict
    const shown = orderOf(selectCurrent(t.wg)(t.store.getState()));
    await expect(
      saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: shown }),
    ).resolves.toMatchObject({ scopeSeq: 7 });
  });

  it('signs now, but after the latest signed event when this clock is behind it', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 9 }] };
    });
    const signed = (index: number) =>
      (t.client.of('POST /v1/events')[index]!.body as { events: { event: { header: { ts: string } } }[] }).events[0]!
        .event.header.ts;
    const before = formatTime(t.clock.now - 60_000);
    putEvents(t.store, t.wg, [entry(t, 5, VALID, 'verified', 'settings.workgroup', before)]);
    const shown = () => orderOf(selectCurrent(t.wg)(t.store.getState()));
    await saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: shown() });
    expect(signed(0)).toBe(formatTime(t.clock.now));
    const ahead = formatTime(t.clock.now + 60_000);
    putEvents(t.store, t.wg, [entry(t, 6, { junk: true }, 'verified', 'settings.workgroup', ahead)]);
    await saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: shown() });
    expect(signed(1)).toBe(formatTime(parseTime(ahead) + 1));
    // an event this user cannot open (`locked`) still has a checked signed time; unverifiable events and other kinds
    // do not count
    const locked = formatTime(t.clock.now + 90_000);
    const beyond = formatTime(t.clock.now + 100_000);
    putEvents(t.store, t.wg, [
      entry(t, 20, null, 'locked', 'settings.workgroup', locked),
      entry(t, 21, VALID, 'verified', 'settings.workgroup', before),
      entry(t, 22, null, 'unverifiable', 'settings.workgroup', beyond),
      entry(t, 23, { title: 'x' }, 'verified', 'task.meta', beyond),
    ]);
    await saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: shown() });
    expect(signed(2)).toBe(formatTime(parseTime(locked) + 1));
  });

  it('leaves out an event signed more than two minutes after the hub received it', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 9 }] };
    });
    const received = formatTime(t.clock.now - 60_000);
    const shownTs = formatTime(t.clock.now - 120_000);
    putEvents(t.store, t.wg, [
      { ...entry(t, 1, VALID, 'verified', 'settings.workgroup', shownTs), receivedAt: received },
      {
        ...entry(t, 2, { ...VALID, repositories: [] }, 'verified', 'settings.workgroup', '9999-12-31T23:59:59.999Z'),
        receivedAt: received,
      },
      { ...entry(t, 3, null, 'locked', 'settings.workgroup', '9999-12-31T23:59:59.999Z'), receivedAt: received },
    ]);
    const current = selectCurrent(t.wg)(t.store.getState());
    expect(current).toMatchObject({ seq: 1, ts: shownTs, settings: VALID });
    await saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: orderOf(current) });
    const sent = (t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: { ts: string } } }[] })
      .events[0]!.event.header.ts;
    expect(sent).toBe(formatTime(t.clock.now));
    expect(signedInTime('2026-11-21T12:22:00.000Z', '2026-11-21T12:20:00.000Z', 0)).toBe(true);
    expect(signedInTime('2026-11-21T12:22:00.001Z', '2026-11-21T12:20:00.000Z', 0)).toBe(false);
    expect(signedInTime('2026-11-21T12:00:00.000Z', 'yesterday', 0)).toBe(false);
  });

  it('bounds an event of the live stream, which carries no receipt time, by this clock', async () => {
    const t = await taskWorld();
    const ahead = formatTime(Date.now() + 86_400_000);
    putEvents(t.store, t.wg, [
      entry(t, 1, VALID),
      entry(t, 2, { ...VALID, repositories: [] }, 'verified', 'settings.workgroup', ahead),
    ]);
    expect(selectCurrent(t.wg)(t.store.getState())).toMatchObject({ seq: 1, settings: VALID });
    const now = parseTime('2026-11-21T12:20:00.000Z');
    expect(signedInTime('2026-11-21T12:22:00.000Z', null, now)).toBe(true);
    expect(signedInTime('2026-11-21T12:22:00.001Z', null, now)).toBe(false);
  });

  it('keeps a live stream event left out when this clock goes on and the scope changes', async () => {
    const t = await taskWorld();
    // arrived at 12:00 by this clock, signed more than two minutes later; the clock of every later read is past both
    const arrivedAt = parseTime('2026-11-21T12:00:00.000Z');
    putEvents(t.store, t.wg, [
      { ...entry(t, 1, VALID, 'verified', 'settings.workgroup', '2026-11-21T11:59:00.000Z'), arrivedAt },
      {
        ...entry(t, 2, { ...VALID, repositories: [] }, 'verified', 'settings.workgroup', '2026-11-21T12:02:00.001Z'),
        arrivedAt,
      },
    ]);
    expect(selectCurrent(t.wg)(t.store.getState())).toMatchObject({ seq: 1, settings: VALID });
    putEvents(t.store, t.wg, [{ ...entry(t, 3, { title: 'x' }, 'verified', 'task.meta'), arrivedAt }]);
    expect(selectCurrent(t.wg)(t.store.getState())).toMatchObject({ seq: 1, settings: VALID });
  });

  it('refuses a save after an event two minutes or more ahead of this clock', async () => {
    const t = await taskWorld();
    const ahead = formatTime(t.clock.now + WINDOW_SECONDS * 1000);
    putEvents(t.store, t.wg, [{ ...entry(t, 1, VALID, 'verified', 'settings.workgroup', ahead), receivedAt: ahead }]);
    const base = orderOf(selectCurrent(t.wg)(t.store.getState()));
    await expect(saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base })).rejects.toMatchObject({
      code: 'time_skew',
    });
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('refuses readers, invalid bodies, missing keys, blocked and unknown orgs, and anonymous users', async () => {
    const reader = await taskWorld({ member: true });
    const other = [...reader.world.state.workgroups.keys()].find((wg) => wg !== reader.wg);
    await expect(
      saveSettings(reader.context, { org: reader.org, wg: other ?? 'none', settings: VALID, base: '' }),
    ).rejects.toMatchObject({ code: 'forbidden' });
    const t = await taskWorld();
    await expect(
      saveSettings(t.context, { org: t.org, wg: t.wg, settings: { ...VALID, repositories: ['A/B'] }, base: '' }),
    ).rejects.toMatchObject({ code: 'params_invalid' });
    const keyless = await taskWorld();
    keyless.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [keyless.org]: { ...orgs.byId[keyless.org]!, keys: new Map() } },
    }));
    await expect(
      saveSettings(keyless.context, { org: keyless.org, wg: keyless.wg, settings: VALID, base: '' }),
    ).rejects.toMatchObject({
      code: 'epoch_stale',
    });
    ensureOrg(t.store, 'other-org');
    await expect(
      saveSettings(t.context, { org: 'other-org', wg: t.wg, settings: VALID, base: '' }),
    ).rejects.toMatchObject({
      code: 'log_empty',
    });
    blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
    await expect(saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: '' })).rejects.toMatchObject({
      code: 'log_fork',
    });
    t.store.reset();
    await expect(saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: '' })).rejects.toMatchObject({
      code: 'unauthorized',
    });
  });

  it('refuses an answer for another event', async () => {
    const t = await taskWorld();
    for (const answer of [{ results: [{ id: 'other', scope_seq: 1 }] }, { results: [] }, null]) {
      t.client.on('POST /v1/events', () => answer);
      await expect(saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: '' })).rejects.toBeInstanceOf(
        HubError,
      );
    }
  });

  it('reads nothing in when the hub answers after a sign-out, and still returns the order', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      // a sign-out while the settings are saved
      t.store.reset();
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 12, replayed: false }] };
    });
    const saved = await saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: '' });
    const sent = (
      t.client.of('POST /v1/events')[0]!.body as { events: { event: { header: Record<string, unknown> } }[] }
    ).events[0]!.event;
    expect(saved.order).toBe(`${sent.header.ts as string} ${sent.header.id as string}`);
    expect(saved.publication).toEqual({ published: false, reason: 'unauthorized' });
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/merge-constraints`)).toEqual([]);
    expect(t.ingested).toEqual([]);
  });

  it('reads nothing in after a sign-out while the constraints are published', async () => {
    const t = await taskWorld();
    t.client.on('POST /v1/events', (body) => {
      const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
      return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: 12 }] };
    });
    t.client.on(`PUT /v1/workgroups/${t.wg}/merge-constraints`, () => {
      t.store.reset();
      return {};
    });
    const saved = await saveSettings(t.context, { org: t.org, wg: t.wg, settings: VALID, base: '' });
    expect(saved.publication).toEqual({ published: true });
    expect(t.ingested).toEqual([]);
  });
});

describe('publishConstraints', () => {
  const PAUSES = [1, 1];
  const put = (t: TaskWorld) => `PUT /v1/workgroups/${t.wg}/merge-constraints`;
  /** The hub fails with each of `failures` in turn, then takes the publication. */
  const failing = (t: TaskWorld, ...failures: Error[]) =>
    t.client.on(put(t), () => {
      const failure = failures.shift();
      if (failure !== undefined) throw failure;
      return {};
    });

  it('asks again after a failure that may pass, with the same event and values', async () => {
    for (const failure of [
      new HubError('unavailable', 0),
      new HubError('unavailable', 503),
      new HubError('internal', 500),
      new HubError('rate_limited', 429),
    ]) {
      const t = await taskWorld();
      failing(t, failure);
      await expect(publishConstraints(t.context, t.wg, VALID, 3, 'e', PAUSES)).resolves.toEqual({ published: true });
      const sent = t.client.of(put(t)).map((call) => call.body);
      expect(sent).toEqual([constraintsBody(VALID, 3, 'e'), constraintsBody(VALID, 3, 'e')]);
    }
  });

  it('gives up after a bounded number of attempts and names the code', async () => {
    const t = await taskWorld();
    failing(t, ...Array.from({ length: 9 }, () => new HubError('unavailable', 503)));
    await expect(publishConstraints(t.context, t.wg, VALID, 3, 'e', PAUSES)).resolves.toEqual({
      published: false,
      reason: 'unavailable',
    });
    expect(t.client.of(put(t))).toHaveLength(3);
  });

  it('takes a refusal, an answer that does not verify and a long wait as final', async () => {
    for (const [failure, reason] of [
      [new HubError('conflict', 409, { reason: 'constraints_mismatch' }), 'constraints_mismatch'],
      [new HubError('conflict', 409, { reason: 'not_settings_author' }), 'not_settings_author'],
      [new HubError('conflict', 409, { reason: 'constraints_not_of_event' }), 'constraints_not_of_event'],
      [new HubError('conflict', 409, { reason: 'settings_event_unbound' }), 'settings_event_unbound'],
      [new HubError('conflict', 409, { reason: 'something_new' }), 'conflict'],
      [new HubError('forbidden', 403), 'forbidden'],
      [new HubError('signature_invalid', 503), 'signature_invalid'],
      [new HubError('rate_limited', 429, null, 60), 'rate_limited'],
      [new Error('unexpected'), 'unavailable'],
    ] as const) {
      const t = await taskWorld();
      failing(t, failure);
      await expect(publishConstraints(t.context, t.wg, VALID, 3, 'e', PAUSES)).resolves.toEqual({
        published: false,
        reason,
      });
      expect(t.client.of(put(t))).toHaveLength(1);
    }
  });

  it('asks nothing again after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(put(t), () => {
      t.store.reset();
      throw new HubError('unavailable', 0);
    });
    await expect(publishConstraints(t.context, t.wg, VALID, 3, 'e', PAUSES)).resolves.toMatchObject({
      published: false,
    });
    expect(t.client.of(put(t))).toHaveLength(1);
  });

  it('ends an attempt the hub never answers and counts it as lost', async () => {
    const t = await taskWorld();
    vi.useFakeTimers();
    try {
      const client = {
        request: (_method: string, _target: string, options: { signal?: AbortSignal } = {}) =>
          new Promise<unknown>((_, reject) => {
            options.signal?.addEventListener('abort', () => reject(new Error('aborted')));
          }),
      };
      const outcome = publishConstraints({ ...t.context, client }, t.wg, VALID, 3, 'e', []);
      await vi.advanceTimersByTimeAsync(8000);
      await expect(outcome).resolves.toEqual({ published: false, reason: 'unavailable' });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('the constraints the hub keeps', () => {
  const kept = (seq: number, disputed = false) => ({ scope_seq: seq, current: true, disputed });

  it('takes the state the hub names', () => {
    for (const state of ['current', 'stale', 'disputed', 'unpublished']) {
      expect(parseConstraints({ constraints: kept(4), newest_seq: 4, state })).toEqual({ state, newestSeq: 4 });
    }
  });

  it('works out no state where the hub names none or an unknown one (KONZEPT E-101)', () => {
    for (const constraints of [null, kept(3), kept(4), kept(4, true)]) {
      for (const named of [{}, { state: null }, { state: 'paused' }]) {
        expect(parseConstraints({ constraints, newest_seq: 4, ...named })).toEqual({ state: null, newestSeq: 4 });
      }
    }
  });

  it('refuses an answer of another form', () => {
    for (const answer of [null, {}, { constraints: null, newest_seq: -1, state: 'current' }, { state: 'current' }]) {
      expect(() => parseConstraints(answer)).toThrow(HubError);
    }
  });
});

describe('publishNewest', () => {
  const path = (t: TaskWorld) => `/v1/workgroups/${t.wg}/merge-constraints`;
  const hub = (t: TaskWorld, newest: number) => {
    t.client.on(`GET ${path(t)}`, () => ({ constraints: null, newest_seq: newest, state: 'stale' }));
    t.client.on(`PUT ${path(t)}`, () => ({}));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
  };
  const sent = (t: TaskWorld) => t.client.of(`PUT ${path(t)}`).map((call) => call.body);
  /** The outcome names the settings event it was for. */
  const published = (scopeSeq: number) => ({ scopeSeq, publication: { published: true } });

  it('publishes the settings of exactly the newest event without a new event', async () => {
    const t = await taskWorld();
    hub(t, 5);
    putEvents(t.store, t.wg, [entry(t, 4, DEFAULTS), entry(t, 5, VALID)]);
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual(published(5));
    expect(sent(t)).toEqual([constraintsBody(VALID, 5, 's5')]);
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('publishes the defaults of a workgroup without settings', async () => {
    const t = await taskWorld();
    hub(t, 0);
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual(published(0));
    expect(sent(t)).toEqual([constraintsBody(DEFAULTS, 0, null)]);
  });

  it('pulls the settings again when the hub holds a newer event', async () => {
    const t = await taskWorld();
    hub(t, 6);
    putEvents(t.store, t.wg, [entry(t, 5, DEFAULTS)]);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      putEvents(t.store, t.wg, [entry(t, 6, VALID)]);
      return { events: [], next_after: null };
    });
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual(published(6));
    expect(sent(t)).toEqual([constraintsBody(VALID, 6, 's6')]);
  });

  it('publishes nothing for settings it does not hold or cannot read', async () => {
    const t = await taskWorld();
    hub(t, 6);
    putEvents(t.store, t.wg, [entry(t, 5, VALID)]);
    const unread = { scopeSeq: 6, publication: { published: false, reason: 'settings_unread' } };
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual(unread);
    putEvents(t.store, t.wg, [entry(t, 6, { junk: true })]);
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual(unread);
    expect(sent(t)).toEqual([]);
  });

  it('names the failure of the read before it', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${path(t)}`, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual({
      scopeSeq: null,
      publication: { published: false, reason: 'unavailable' },
    });
  });

  it('names the failure of the pull of newer settings', async () => {
    const t = await taskWorld();
    hub(t, 6);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(publishNewest(t.context, t.org, t.wg)).resolves.toEqual({
      scopeSeq: 6,
      publication: { published: false, reason: 'unavailable' },
    });
    expect(sent(t)).toEqual([]);
  });
});

describe('loadCompared', () => {
  const path = (t: TaskWorld) => `/v1/workgroups/${t.wg}/merge-constraints`;
  const WRITTEN = { passed_verdicts: 0, verdict_profile: 'review', checks_green: false, github_approvals: 0 };
  /** The hub keeps constraints for the settings event `seq`/`id`, every default written out unless `values` say
   *  otherwise, and calls them current until a publication disputes them; `newest`: its newest settings event. */
  const hub = (t: TaskWorld, seq: number, id: string | null, values: object = {}, newest = seq) => {
    let state = 'current';
    const kept = { scope_seq: seq, event_id: id, merge_criteria: WRITTEN, separate_duties: false, ...values };
    t.client.on(`GET ${path(t)}`, () => ({
      constraints: { protected_branches: [], ...kept, current: seq === newest, disputed: state === 'disputed' },
      newest_seq: newest,
      state,
    }));
    t.client.on(`PUT ${path(t)}`, () => {
      state = 'disputed';
      throw new HubError('conflict', 409, { reason: 'constraints_mismatch' });
    });
  };
  const sent = (t: TaskWorld) => t.client.of(`PUT ${path(t)}`).map((call) => call.body);
  const state = async (t: TaskWorld, writer = true) => (await loadCompared(t.context, t.wg, writer)).state;

  it('takes settings that name no criterion and kept defaults as the same: nothing is published', async () => {
    const t = await taskWorld();
    hub(t, 5, 's5');
    putEvents(t.store, t.wg, [entry(t, 5, DEFAULTS)]);
    expect(DEFAULTS).not.toHaveProperty('merge_criteria');
    expect(DEFAULTS).not.toHaveProperty('separate_duties');
    await expect(loadCompared(t.context, t.wg, true)).resolves.toMatchObject({ state: 'current', newestSeq: 5 });
    expect(keptDiffers(t.context, t.wg, { constraints: null, newest_seq: 5, state: 'stale' })).toBe(false);
    expect(sent(t)).toEqual([]);
    expect(t.client.of(`GET ${path(t)}`)).toHaveLength(1);
  });

  it('publishes the held settings over other kept constraints of their event and shows the dispute', async () => {
    const t = await taskWorld();
    const saved = { ...VALID, protected_branches: ['main', 'release/*'] };
    hub(t, 5, 's5', { protected_branches: ['release/*', 'main'] }); // the same patterns in another order
    putEvents(t.store, t.wg, [entry(t, 5, saved)]);
    await expect(state(t)).resolves.toBe('disputed');
    expect(sent(t)).toEqual([constraintsBody(saved, 5, 's5')]);
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('finds weaker kept criteria and a missing separation as well', async () => {
    for (const settings of [
      { ...VALID, merge_criteria: { checks_green: true } },
      { ...VALID, merge_criteria: { github_approvals: 1 } },
      { ...VALID, separate_duties: true },
    ]) {
      const t = await taskWorld();
      hub(t, 5, 's5', { protected_branches: ['main'] });
      putEvents(t.store, t.wg, [entry(t, 5, settings)]);
      await expect(state(t)).resolves.toBe('disputed');
      expect(sent(t)).toEqual([constraintsBody(settings, 5, 's5')]);
    }
  });

  it('publishes nothing as a reader and never shows such constraints as current', async () => {
    const t = await taskWorld();
    hub(t, 5, 's5', { separate_duties: true });
    putEvents(t.store, t.wg, [entry(t, 5, DEFAULTS)]);
    await expect(state(t, false)).resolves.toBeNull();
    expect(sent(t)).toEqual([]);
  });

  it('compares nothing for settings it cannot read, that break the contract or of another event', async () => {
    const other = { separate_duties: true };
    const cases: [number, string | null, number, EventEntry[]][] = [];
    const t0 = await taskWorld();
    cases.push([6, 's6', 6, [entry(t0, 5, DEFAULTS)]]); // the hub's newest event is not held here
    cases.push([5, 's5', 5, [entry(t0, 5, { junk: true })]]); // the contract
    cases.push([5, 'other', 5, [entry(t0, 5, DEFAULTS)]]); // another event of that number
    cases.push([4, 's4', 5, [entry(t0, 4, DEFAULTS), entry(t0, 5, DEFAULTS)]]); // kept for an older event
    cases.push([0, null, 0, [entry(t0, 5, DEFAULTS, 'locked')]]); // no key of the only settings event
    for (const [seq, id, newest, entries] of cases) {
      const t = await taskWorld();
      hub(t, seq, id, other, newest);
      putEvents(
        t.store,
        t.wg,
        entries.map((held) => ({ ...held, org: t.org, scopeId: t.wg })),
      );
      await expect(loadCompared(t.context, t.wg, true)).resolves.toMatchObject({ state: 'current' });
      expect(sent(t)).toEqual([]);
    }
  });

  it('takes what an answer leaves out as the default, and compares nothing of another form', async () => {
    const t = await taskWorld();
    putEvents(t.store, t.wg, [entry(t, 5, DEFAULTS)]);
    const differs = (kept: object) =>
      keptDiffers(t.context, t.wg, {
        constraints: { scope_seq: 5, event_id: 's5', ...kept },
        newest_seq: 5,
        state: 'current',
      });
    expect(differs({})).toBe(false);
    expect(differs({ separate_duties: true })).toBe(true);
    expect(differs({ separate_duties: true, merge_criteria: 'x' })).toBe(false);
    expect(differs({ separate_duties: true, protected_branches: 'main' })).toBe(false);
  });

  it('compares the defaults of a workgroup without any settings event', async () => {
    const t = await taskWorld();
    hub(t, 0, null, { separate_duties: true });
    await expect(state(t)).resolves.toBe('disputed');
    expect(sent(t)).toEqual([constraintsBody(DEFAULTS, 0, null)]);
  });
});

describe('merge criteria and separate duties (ADR-094)', () => {
  const BASE = { repositories: '', protectedBranches: '', prDraftDefault: true };

  it('writes nothing new while every field is off', () => {
    expect(parseSettings(BASE)).toEqual({ ok: true, settings: DEFAULTS });
    expect(parseSettings(toInput(DEFAULTS))).toEqual({ ok: true, settings: DEFAULTS });
  });

  it('writes the criteria and the separation when set and reads them back', () => {
    const parsed = parseSettings({
      ...BASE,
      mergeVerdicts: 1,
      mergeVerdictProfile: ' ',
      mergeChecksGreen: true,
      mergeApprovals: 0,
      separateDuties: true,
    });
    const settings = {
      ...DEFAULTS,
      merge_criteria: { passed_verdicts: 1, verdict_profile: 'review', checks_green: true, github_approvals: 0 },
      separate_duties: true,
    };
    expect(parsed).toEqual({ ok: true, settings });
    expect(checkBody(settings)).toEqual(settings);
    expect(parseSettings(toInput(settings))).toEqual({ ok: true, settings });
    expect(parseSettings({ ...BASE, mergeVerdictProfile: 'qa' })).toMatchObject({
      settings: { merge_criteria: { verdict_profile: 'qa' } },
    });
  });

  it('gives the merge fields with their defaults', () => {
    expect(mergeValues(BASE)).toEqual({ verdicts: 0, profile: 'review', approvals: 0, green: false, separate: false });
    expect(
      mergeValues({
        ...BASE,
        mergeVerdicts: 2,
        mergeVerdictProfile: 'qa',
        mergeApprovals: 1,
        mergeChecksGreen: true,
        separateDuties: true,
      }),
    ).toEqual({ verdicts: 2, profile: 'qa', approvals: 1, green: true, separate: true });
  });

  it('refuses invalid counts and profile names', () => {
    const parsed = parseSettings({ ...BASE, mergeVerdicts: -1, mergeApprovals: 1.5, mergeVerdictProfile: 'Bad' });
    expect(parsed.ok).toBe(false);
    expect(parsed.ok ? [] : parsed.errors.map((item) => item.code)).toEqual([
      'count_invalid',
      'count_invalid',
      'profile_invalid',
    ]);
  });

  it('accepts the optional keys of the contract only', () => {
    const base = { repositories: [], protected_branches: [], pr_draft_default: true };
    expect(checkBody({ ...base, merge_criteria: {} })).toEqual({ ...base, merge_criteria: {} });
    expect(checkBody({ ...base, separate_duties: false })).toEqual({ ...base, separate_duties: false });
    for (const bad of [
      { merge_criteria: [] },
      { merge_criteria: { other: 1 } },
      { merge_criteria: { passed_verdicts: -1 } },
      { merge_criteria: { github_approvals: 'x' } },
      { merge_criteria: { verdict_profile: 'Bad' } },
      { merge_criteria: { verdict_profile: 1 } },
      { merge_criteria: { checks_green: 1 } },
      { separate_duties: 'yes' },
      { unsigned_commits: 'yes' },
    ]) {
      expect(checkBody({ ...base, ...bad })).toBeNull();
    }
  });
});

describe('unsigned commits (FIX-03)', () => {
  const BASE = { repositories: '', protectedBranches: '', prDraftDefault: true };

  it('keeps a stored permission through the form and writes nothing while it is off', () => {
    const settings = { ...DEFAULTS, unsigned_commits: true };
    expect(checkBody(settings)).toEqual(settings);
    expect(checkBody({ ...DEFAULTS, unsigned_commits: false })).toEqual({ ...DEFAULTS, unsigned_commits: false });
    expect(toInput(settings).unsignedCommits).toBe(true);
    expect(parseSettings(toInput(settings))).toEqual({ ok: true, settings });
    expect(parseSettings({ ...BASE, unsignedCommits: false })).toEqual({ ok: true, settings: DEFAULTS });
    expect(toInput(DEFAULTS).unsignedCommits).toBe(false);
  });
});

describe('fixed tasks (CI-04)', () => {
  const BASE = { repositories: '', protectedBranches: '', prDraftDefault: true };
  const TASK = '0193000c-0000-7000-8000-0000000000c3';

  it('keeps stored fixed tasks through the form and writes none while there are none', () => {
    const settings = { ...DEFAULTS, fixed_tasks: { 'example-org/example-repo': TASK } };
    expect(checkBody(settings)).toEqual(settings);
    expect(checkBody({ ...DEFAULTS, fixed_tasks: {} })).toEqual({ ...DEFAULTS, fixed_tasks: {} });
    expect(toInput(settings).fixedTasks).toEqual({ 'example-org/example-repo': TASK });
    expect(parseSettings(toInput(settings))).toEqual({ ok: true, settings });
    expect(toInput(DEFAULTS).fixedTasks).toEqual({});
    expect(parseSettings(toInput(DEFAULTS))).toEqual({ ok: true, settings: DEFAULTS });
    expect(parseSettings(BASE)).toEqual({ ok: true, settings: DEFAULTS });
  });

  it('refuses a body whose fixed tasks do not fit the contract', () => {
    const many = Object.fromEntries(Array.from({ length: 501 }, (_, i) => [`example-org/r${i}`, TASK]));
    for (const bad of [
      [],
      'x',
      { 'Example-Org/example-repo': TASK },
      { 'example-org/example-repo': 'ci-task' },
      { 'example-org/example-repo': 7 },
      many,
    ]) {
      expect(checkBody({ ...DEFAULTS, fixed_tasks: bad })).toBeNull();
    }
  });
});
