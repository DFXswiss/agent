// The event kinds of a feature in the web client (ADR-906 section 11): the table equals the hub's through the shared
// vectors, the list of a read leaves out the kinds of a feature the hub has switched off, and no other module of the
// client names such a kind (the closed list of audit actions names actions, some with the name of a kind).
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { OTHER_KINDS } from '../../../src/core/store/focus';
import { AUTO_FIX_CONFLICTS, MILESTONES, TASK_TODOS, WORK_MANAGEMENT } from '../../../src/core/work/features';
import {
  KIND_FEATURES,
  kindServed,
  MILESTONE_ITEM,
  MILESTONE_PROFILE,
  servedKinds,
} from '../../../src/core/work/kinds';
import auditContract from '../../../../contracts/enums/audit-actions.json';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import off from '../../../../contracts/fixtures/api/config.response/valid/features-off.json';
import on from '../../../../contracts/fixtures/api/config.response/valid/features-on.json';
import vectors from '../../../../contracts/vectors/features/kinds.json';

const SRC = join(__dirname, '../../../src');

function sources(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

/** The module of the closed list of audit actions (`contracts/enums/audit-actions.json`). */
const AUDIT = 'core/monitoring/audit.ts';

/** The source text of the array `AUDIT_ACTIONS` in the audit module, from its declaration to its closing `];`. */
function auditActionList(text: string): string {
  const start = text.indexOf('export const AUDIT_ACTIONS');
  const end = start < 0 ? -1 : text.indexOf('\n];', start);
  if (end < 0) throw new Error('no list AUDIT_ACTIONS in the audit module');
  return text.slice(start, end + 3);
}

/** The text of a module without the closed list of audit actions, which names actions, not kinds. */
function withoutAuditActions(path: string, text: string): string {
  return path === AUDIT ? text.replace(auditActionList(text), '') : text;
}

describe('the event kinds of a feature (ADR-906 section 11)', () => {
  it('holds the table of the shared vectors, which the hub holds too', () => {
    expect(KIND_FEATURES).toEqual(vectors.kind_features);
    expect(new Set(Object.values(KIND_FEATURES))).toEqual(
      new Set([WORK_MANAGEMENT, MILESTONES, AUTO_FIX_CONFLICTS, TASK_TODOS]),
    );
    // the kinds of milestones (ADR-1049 section 2), named by the code of milestones through these constants
    expect([KIND_FEATURES[MILESTONE_PROFILE], KIND_FEATURES[MILESTONE_ITEM]]).toEqual([MILESTONES, MILESTONES]);
    const milestones = { ...older, features: { milestones: true } } as PlatformConfig;
    expect([kindServed(milestones, MILESTONE_PROFILE), kindServed(milestones, MILESTONE_ITEM)]).toEqual([true, true]);
    expect([kindServed(milestones, 'filter.profile'), kindServed(off, MILESTONE_ITEM)]).toEqual([false, false]);
    // every kind of the table is a kind the resync pull would name
    for (const kind of Object.keys(KIND_FEATURES)) expect(OTHER_KINDS).toContain(kind);
  });

  it('names every kind to a hub that has the feature on: the list of the shared vectors', () => {
    expect(servedKinds(on, OTHER_KINDS)).toEqual(vectors.resync.on);
    expect(vectors.resync.on).toEqual([...OTHER_KINDS]);
    expect(kindServed(on, 'filter.profile')).toBe(true);
  });

  it('leaves the kinds of the feature out for a hub that has it off, publishes none or is not read yet', () => {
    const noFeatures = older as PlatformConfig;
    for (const config of [off, noFeatures, null]) {
      expect(servedKinds(config, OTHER_KINDS)).toEqual(vectors.resync.off);
      expect(kindServed(config, 'filter.profile')).toBe(false);
      // a kind of no feature is named to every hub
      expect(kindServed(config, 'task.meta')).toBe(true);
    }
    expect(vectors.resync.off).toEqual(OTHER_KINDS.filter((kind) => !Object.hasOwn(KIND_FEATURES, kind)));
    expect(vectors.resync.off).not.toContain('filter.profile');
    expect(vectors.resync.off.length).toBe(vectors.resync.on.length - Object.keys(KIND_FEATURES).length);
    // only the hub's own `true` counts, and a name every object has is no kind of a feature
    const textTrue = { ...noFeatures, features: { work_management: 'true' } } as unknown as PlatformConfig;
    expect(servedKinds(textTrue, OTHER_KINDS)).toEqual(vectors.resync.off);
    // a configuration of any other shape (a hub of another version, a broken answer) is a hub with the feature off
    const malformed: unknown[] = [
      {},
      [],
      'config',
      5,
      true,
      { features: null },
      { features: [] },
      { features: 'work_management' },
      { features: 5 },
      { features: [{ work_management: true }] },
      { features: { work_management: null } },
      { features: { work_management: 1 } },
      { features: { work_management: [true] } },
      { features: { work_management: { on: true } } },
      { features: { WORK_MANAGEMENT: true } },
      { features: Object.create({ work_management: true }) },
    ];
    for (const config of malformed) {
      expect(servedKinds(config as PlatformConfig, OTHER_KINDS)).toEqual(vectors.resync.off);
      expect(kindServed(config as PlatformConfig, 'filter.profile')).toBe(false);
    }
    expect(kindServed(null, 'constructor')).toBe(true);
    expect(servedKinds(null, [])).toEqual([]);
  });

  it('is the only module beside the two lists of all kinds that names a kind of a feature', () => {
    // a read of such a kind outside the code of its feature would be refused by a hub that has the feature off;
    // `core/work/names.ts` is code of the feature (WM-06): its reads run only while the hub has it on
    const allowed = new Set([
      'core/work/kinds.ts',
      'core/store/focus.ts',
      'core/log/events.ts',
      'core/work/names.ts',
      // the saved filters (WM-11): code of the feature, read only while the hub has it on
      'core/query/filters.ts',
      // the automation rules (WM-15a): code of the feature, read only by its pages, which exist only while it is on
      'core/work/automation.ts',
      // the status board (WM-20): code of the feature, read only by its pages, which exist only while it is on
      'core/work/board.ts',
    ]);
    // the closed list of audit actions names actions, no event kinds; the action `task.worklog` (ADR-906 section 9) is
    // only spelled like the kind of a work log's note, so the list is no reader of a kind
    const AUDIT = 'core/monitoring/audit.ts';
    const files = sources(SRC);
    expect(files.length).toBeGreaterThan(200);
    expect(files.map((path) => relative(SRC, path).split('\\').join('/'))).toContain(AUDIT);
    const naming = files
      .filter((path) => relative(SRC, path).split('\\').join('/') !== AUDIT)
      .filter((path) => {
        const text = withoutAuditActions(relative(SRC, path).split('\\').join('/'), readFileSync(path, 'utf8'));
        return Object.keys(KIND_FEATURES).some((kind) => text.includes(`'${kind}'`) || text.includes(`"${kind}"`));
      })
      .map((path) => relative(SRC, path).split('\\').join('/'));
    expect(new Set(naming)).toEqual(allowed);
  });

  it('reads the list of audit actions as actions, not as kinds: each name of a kind there is an audit action', () => {
    // The audit routes filter by action, not by kind (ADR-906 section 11), and the hub answers an action of a
    // switched-off feature like any other: rows written while the feature was on stay in the audit log. An audit action
    // may share its name with a kind (`task.worklog`); that name in the closed list of actions is no read of the kind.
    const text = readFileSync(join(SRC, AUDIT), 'utf8');
    const list = auditActionList(text);
    const contract = new Set(auditContract.actions.map((item) => item.action));
    const shared = Object.keys(KIND_FEATURES).filter((kind) => list.includes(`'${kind}'`));
    expect(shared).toEqual(['task.worklog']);
    for (const kind of shared) expect(contract.has(kind)).toBe(true);
    // the rest of the module names no kind of a feature, and only that one list is left out
    const rest = withoutAuditActions(AUDIT, text);
    expect(rest.length).toBe(text.length - list.length);
    for (const kind of Object.keys(KIND_FEATURES)) {
      expect(rest).not.toContain(`'${kind}'`);
      expect(rest).not.toContain(`"${kind}"`);
    }
    // a module of another path keeps its whole text, and a module without the list is refused rather than read as one
    expect(withoutAuditActions('core/work/kinds.ts', text)).toBe(text);
    expect(() => auditActionList("export const OTHER = ['task.worklog'];")).toThrow(/AUDIT_ACTIONS/);
  });
});
