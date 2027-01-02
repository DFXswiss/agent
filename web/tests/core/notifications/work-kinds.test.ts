// The extension point of the notification kinds in the web client (ADR-906 section 9; WM-17): every kind the hub knows
// - its registry `src/agent_hub/<area>/notification_kinds.py:KINDS` and the contract's `notification_kind` - has a
// sentence here, every kind of the hub's registry its entry with the hub's preference key, and every preference key of
// the contract (`settings.work_notifications`) its switch. A later package that adds a kind to the hub without its
// sentence and switch fails here.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { notificationMessage, notificationNames, type Names } from '../../../src/core/notifications/text';
import {
  EXPIRING_REASONS,
  fieldsOf,
  PREFERENCES,
  preferencesOf,
  WORK_KINDS,
} from '../../../src/core/notifications/work-kinds';
import { createStore } from '../../../src/core/store';
import { NOTIFICATION_KINDS, type NotificationRow } from '../../../src/core/store/slices/notifications';

const ROOT = join(import.meta.dirname, '../../../..');
const HUB = join(ROOT, 'src/agent_hub');

/**
 * The kinds of one `notification_kinds.py` and their preference keys: the entries of its `KINDS`, each keyed by a
 * constant of the module (`NAME = "a.b"`, or a tuple assignment) or by a string literal. Every `NotificationKind(` of
 * the block must be read, so an entry of a form this parser does not know fails instead of being left out.
 */
function parseKinds(text: string, area: string): Map<string, string> {
  const constants = new Map<string, string>();
  for (const [, name, value] of text.matchAll(/^([A-Z][A-Z0-9_]*) = "([a-z_]+\.[a-z_]+)"$/gm)) {
    constants.set(name!, value!);
  }
  for (const [, names, values] of text.matchAll(/^([A-Z][A-Z0-9_, ]*) = \(([^)]*)\)/gm)) {
    const left = names!
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean);
    const right = [...values!.matchAll(/"([a-z_]+\.[a-z_]+)"/g)].map((match) => match[1]!);
    if (left.length === right.length) left.forEach((name, index) => constants.set(name, right[index]!));
  }
  const at = text.search(/^KINDS = \{/m);
  if (at < 0) throw new Error(`${area}/notification_kinds.py names no KINDS`);
  const block = text.slice(at);
  const found = new Map<string, string>();
  const entries =
    /(?:(\w+)|"([a-z_]+\.[a-z_]+)"|'([a-z_]+\.[a-z_]+)'): NotificationKind\(\s*preference="([a-z0-9_]+)"/g;
  for (const [, key, double, single, preference] of block.matchAll(entries)) {
    const kind = key === undefined ? (double ?? single)! : constants.get(key);
    if (kind === undefined) throw new Error(`${area}: the constant ${key} names no kind`);
    found.set(kind, preference!);
  }
  const written = block.split('NotificationKind(').length - 1;
  if (found.size !== written) throw new Error(`${area}: ${written} entries, ${found.size} read`);
  return found;
}

/** The kinds of the hub's registry and their preference keys, read from the Python sources (module comment). */
function hubKinds(): Map<string, string> {
  const found = new Map<string, string>();
  for (const area of readdirSync(HUB, { withFileTypes: true })) {
    if (!area.isDirectory()) continue;
    let text: string;
    try {
      text = readFileSync(join(HUB, area.name, 'notification_kinds.py'), 'utf8');
    } catch {
      continue;
    }
    for (const [kind, preference] of parseKinds(text, area.name)) found.set(kind, preference);
  }
  return found;
}

const contract = JSON.parse(readFileSync(join(ROOT, 'contracts/api/objects.json'), 'utf8')) as {
  $defs: Record<string, { enum?: string[]; properties?: Record<string, { properties?: Record<string, unknown> }> }>;
};

const NAMES: Names = { org: 'Acme', wg: 'Research', task: 'PAY-2 Checkout', subject: 'Someone', agent: 'Claude' };
const BY = '01930011-0000-7000-8000-000000000011';

function row(kind: string, detail: Record<string, unknown> | null): NotificationRow {
  return {
    notification_id: '0193f1a0-0000-7000-8000-000000000061',
    kind,
    org_id: '01930001-0000-7000-8000-000000000001',
    wg_id: '01930002-0000-7000-8000-000000000002',
    task_id: '01930003-0000-7000-8000-000000000003',
    ref: null,
    detail,
    target: { kind: 'task', org: '01930001-0000-7000-8000-000000000001', task: '01930003-0000-7000-8000-000000000003' },
    created_at: '2026-12-19T10:00:00.000Z',
    read_at: null,
  };
}

describe('the notification kinds of the hub in the web client', () => {
  const hub = hubKinds();

  it('reads every form of a registry entry, and fails on one it cannot read', () => {
    const module = [
      'A = "task.one"',
      'B, C = (',
      '    "task.two",',
      '    "task.three",',
      ')',
      'KINDS = {',
      '    A: NotificationKind(preference="one", detail=_d),',
      '    B: NotificationKind(preference="two", detail=_d),',
      '    "task.four": NotificationKind(preference="four", detail=_d),',
      '    \'task.five\': NotificationKind(preference="five", detail=_d),',
      '}',
    ].join('\n');
    expect([...parseKinds(module, 'x')]).toEqual([
      ['task.one', 'one'],
      ['task.two', 'two'],
      ['task.four', 'four'],
      ['task.five', 'five'],
    ]);
    expect(() => parseKinds('X = 1', 'x')).toThrow('names no KINDS');
    expect(() => parseKinds('KINDS = {\n    D: NotificationKind(preference="d", detail=_d),\n}', 'x')).toThrow(
      'the constant D names no kind',
    );
    expect(() =>
      parseKinds('KINDS = {\n    **OTHER, "a.b": NotificationKind(preference=PREF, detail=_d),\n}', 'x'),
    ).toThrow('1 entries, 0 read');
  });

  it('reads the registry of the hub (not an empty set)', () => {
    expect([...hub.keys()].sort()).toEqual(
      expect.arrayContaining(['pr.conflict_unfixable', 'sprint.state', 'task.assigned', 'task.due', 'task.mentioned']),
    );
  });

  it('has an entry for every kind of the hub registry, with the hub preference key', () => {
    for (const [kind, preference] of hub) {
      expect(WORK_KINDS[kind]?.preference, `the web entry of ${kind}`).toBe(preference);
    }
    // and no entry the hub does not register
    expect(Object.keys(WORK_KINDS).sort()).toEqual([...hub.keys()].sort());
  });

  it('renders every kind of the contract, none as the unknown kind', () => {
    const kinds = contract.$defs.notification_kind!.enum!;
    for (const kind of kinds) {
      const message = notificationMessage(row(kind, null), NAMES, NAMES);
      expect(message.key, kind).not.toBe('notifications.text.unknown');
    }
    // the list of the slice names every kind the contract names
    expect([...NOTIFICATION_KINDS].sort()).toEqual([...kinds].sort());
  });

  it('offers a switch for every preference key of the contract, and only those', () => {
    const keys = Object.keys(contract.$defs.settings!.properties!.work_notifications!.properties!);
    expect(PREFERENCES.map((item) => item.key).sort()).toEqual([...keys].sort());
  });

  it('says each sentence from the detail exactly', () => {
    const named = { ...NAMES, by: 'Ada', sprint: 'Sprint 7' };
    const say = (kind: string, detail: Record<string, unknown> | null, names: Names = named) => {
      const message = notificationMessage(row(kind, detail), names, NAMES);
      return [message.key, message.params, message.fields ?? null];
    };
    expect(say('task.assigned', { by: BY })).toEqual([
      'notifications.text.work.assigned.by',
      { task: 'PAY-2 Checkout', by: 'Ada' },
      null,
    ]);
    // no person made the change: the sentence names nobody
    expect(say('task.assigned', { by: null })).toEqual([
      'notifications.text.work.assigned',
      { task: 'PAY-2 Checkout' },
      null,
    ]);
    // the person's name is not read yet: the neutral word, never the ID
    expect(say('task.status', { by: BY, fields: ['status'] }, NAMES)).toEqual([
      'notifications.text.work.status.by',
      { task: 'PAY-2 Checkout', by: 'Someone' },
      null,
    ]);
    expect(say('task.changed', { by: BY, fields: ['urgency', 'topic_id'] })).toEqual([
      'notifications.text.work.changed.fields.by',
      { task: 'PAY-2 Checkout', by: 'Ada' },
      ['notifications.field.urgency', 'notifications.field.topic_id'],
    ]);
    // a field this client cannot name: the plain sentence, never a code
    expect(say('task.changed', { by: null, fields: ['urgency', 'future_field'] })).toEqual([
      'notifications.text.work.changed',
      { task: 'PAY-2 Checkout' },
      null,
    ]);
    expect(say('task.mentioned', { by: BY, event: BY })).toEqual([
      'notifications.text.work.mentioned.by',
      { task: 'PAY-2 Checkout', by: 'Ada' },
      null,
    ]);
    expect(say('task.due', { day: '2026-12-19' })).toEqual([
      'notifications.text.work.due.day',
      { task: 'PAY-2 Checkout', day: '2026-12-19' },
      null,
    ]);
    expect(say('task.due', null)).toEqual(['notifications.text.work.due', { task: 'PAY-2 Checkout' }, null]);
    // without a day from the hub the sentence names none: never "today"
    for (const [locale, said] of [
      ['en', 'Task “PAY-2 Checkout” is due'],
      ['de', 'Task „PAY-2 Checkout“ ist fällig'],
    ] as const) {
      expect(createI18n(locale).t('notifications.text.work.due', { task: 'PAY-2 Checkout' })).toBe(said);
    }
    expect(say('sprint.state', { by: BY, state: 'started', sprint_id: BY })).toEqual([
      'notifications.text.work.sprint.started',
      { task: 'PAY-2 Checkout', sprint: 'Sprint 7' },
      null,
    ]);
    expect(say('sprint.state', { by: BY, state: 'completed', sprint_id: BY }, NAMES)).toEqual([
      'notifications.text.work.sprint.completed.unnamed',
      { task: 'PAY-2 Checkout' },
      null,
    ]);
    expect(say('sprint.state', { state: 'paused' })).toEqual([
      'notifications.text.work.sprint',
      { task: 'PAY-2 Checkout' },
      null,
    ]);
  });

  it('gives kinds that share a preference key one switch, in the order of the registry', () => {
    const entry = (preference: string) => ({
      preference,
      feature: null,
      offToo: false,
      message: WORK_KINDS['task.due']!.message,
    });
    expect(preferencesOf({ 'a.x': entry('x'), 'b.y': entry('y'), 'c.x': entry('x') })).toEqual([
      { key: 'x', kinds: ['a.x', 'c.x'], feature: null },
      { key: 'y', kinds: ['b.y'], feature: null },
    ]);
  });

  it('says the neutral words for a task and an organization whose names are not read', () => {
    const unread = { ...NAMES, task: null, org: null };
    const fallback = { ...NAMES, task: '…', org: '…' };
    expect(notificationMessage(row('task.assigned', { by: null }), unread, fallback).params).toEqual({ task: '…' });
    expect(notificationMessage(row('pr.conflict_unfixable', { reason: 'identity' }), unread, fallback)).toEqual({
      key: 'notifications.text.pr.conflict_unfixable.reason',
      params: { task: '…', org: '…' },
      reason: 'notifications.conflict-fix.identity',
    });
    expect(notificationMessage(row('pr.conflict_unfixable', { reason: 'other' }), NAMES, NAMES).key).toBe(
      'notifications.text.pr.conflict_unfixable',
    );
  });

  it('says which branch is red or green again and why, and the plain sentence for what it cannot name', () => {
    const detail = { red: BY, causes: ['code', 'rows'], repo: 'acme/app', branch: 'develop' };
    const words = ['notifications.cause.code', 'notifications.cause.rows'];
    const said = { params: { branch: 'develop', repo: 'acme/app' }, fields: words };
    for (const kind of ['branch.red', 'branch.green']) {
      const key = `notifications.text.${kind}`;
      // also while the hub has work management off, as in a store without the hub's configuration, where a kind new with
      // work management is an unknown one
      const off = (name: string) => notificationNames(createStore().getState(), row(name, detail));
      expect(off('task.assigned').off).toBe(true);
      for (const names of [NAMES, off(kind)]) {
        expect(notificationMessage(row(kind, detail), names, NAMES)).toEqual({ key: `${key}.causes`, ...said });
      }
      for (const change of [{ causes: ['code', 'future'] }, { causes: [] }, { causes: 'code' }, { repo: 3 }, null]) {
        const other = change === null ? null : { ...detail, ...change };
        expect(notificationMessage(row(kind, other), NAMES, NAMES)).toEqual({ key, params: { org: 'Acme' } });
      }
    }
    const texts = (locale: 'en' | 'de') => {
      const i18n = createI18n(locale);
      const text = (kind: string, cause: string) =>
        i18n.t(`notifications.text.${kind}.causes`, { ...said.params, fields: i18n.t(`notifications.cause.${cause}`) });
      return [text('branch.red', 'rows'), text('branch.green', 'code')];
    };
    expect(texts('en')).toEqual([
      'develop of acme/app is red – cause: Row of a list',
      'develop of acme/app is green again – cause was: Code',
    ]);
    expect(texts('de')).toEqual([
      'develop von acme/app ist rot – Ursache: Zeile einer Liste',
      'develop von acme/app ist wieder grün – Ursache war: Code',
    ]);
  });

  it('says how many rows of develop nobody renews, from when on and why, and the plain sentence otherwise', () => {
    const detail = { repo: 'acme/app', rows: 3, due_at: '2027-01-02T20:40:00.000Z', reasons: ['no_task', 'to_merge'] };
    const key = 'notifications.text.branch.expiring';
    const off = notificationNames(createStore().getState(), row('branch.expiring', detail));
    for (const names of [NAMES, off]) {
      expect(notificationMessage(row('branch.expiring', detail), names, NAMES)).toEqual({
        key: `${key}.reasons`,
        params: { repo: 'acme/app', rows: '3' },
        until: Date.parse('2027-01-02T20:40:00.000Z'),
        fields: ['notifications.expiring.no_task', 'notifications.expiring.to_merge'],
      });
    }
    const changes = [{ repo: 3 }, { rows: '3' }, { due_at: 'soon' }, { reasons: [] }, { reasons: ['future'] }, null];
    for (const change of changes) {
      const other = change === null ? null : { ...detail, ...change };
      expect(notificationMessage(row('branch.expiring', other), NAMES, NAMES)).toEqual({
        key,
        params: { org: 'Acme' },
      });
    }
    for (const locale of ['en', 'de'] as const) {
      const i18n = createI18n(locale);
      for (const reason of EXPIRING_REASONS) {
        expect(i18n.t(`notifications.expiring.${reason}`)).not.toContain('notifications.');
      }
      const said = i18n.t(`${key}.reasons`, { repo: 'acme/app', rows: '3', time: '21:40', fields: 'x' });
      expect(said).toBe(
        locale === 'en'
          ? 'Rows of develop of acme/app are not renewed in time: 3, the first one turns develop red from 21:40 on – cause: x'
          : 'Zeilen von develop in acme/app werden nicht rechtzeitig erneuert: 3, die erste macht develop ab 21:40 rot – Ursache: x',
      );
    }
  });

  it('names the fields of a change once each, and none it cannot name', () => {
    expect(fieldsOf({ detail: { fields: ['worklogs', 'remaining_seconds', 'worklogs'] } })).toEqual([
      'worklogs',
      'remaining_seconds',
    ]);
    expect(fieldsOf({ detail: { fields: [] } })).toBeNull();
    expect(fieldsOf({ detail: { fields: [3] } })).toBeNull();
    expect(fieldsOf({ detail: null })).toBeNull();
  });

  it('has the sentences and the switch labels in every language of the client', () => {
    const catalog = (area: string, language: string) =>
      JSON.parse(readFileSync(join(ROOT, `web/src/core/i18n/${area}.${language}.json`), 'utf8')) as Record<
        string,
        string
      >;
    for (const language of ['en', 'de']) {
      const notifications = catalog('lazy/notifications', language);
      const watching = catalog('lazy/watching', language);
      for (const item of PREFERENCES) expect(watching[`preference.${item.key}`], item.key).toBeTruthy();
      for (const key of Object.keys(catalog('lazy/notifications', 'en')).filter((key) =>
        key.startsWith('text.work.'),
      )) {
        expect(notifications[key], `${language} ${key}`).toBeTruthy();
      }
      // German without the sharp s, in the texts of this package (an older text of the catalog is not this package's)
      const own = Object.entries(notifications).filter(
        ([key]) => key.startsWith('text.work.') || key.startsWith('field.'),
      );
      if (language === 'de') expect(JSON.stringify([own, watching])).not.toContain('ß');
    }
  });
});
