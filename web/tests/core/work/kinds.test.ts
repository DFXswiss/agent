// The event kinds of a feature in the web client (ADR-906 section 11): the table equals the hub's through the shared
// vectors, the list of a read leaves out the kinds of a feature the hub has switched off, and no other module of the
// client names such a kind.
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { AUDIT_ACTIONS } from '../../../src/core/monitoring/audit';
import { OTHER_KINDS } from '../../../src/core/store/focus';
import { MILESTONES, WORK_MANAGEMENT } from '../../../src/core/work/features';
import {
  KIND_FEATURES,
  kindServed,
  MILESTONE_ITEM,
  MILESTONE_PROFILE,
  servedKinds,
} from '../../../src/core/work/kinds';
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

/**
 * `text` without the closed list of audit actions (`AUDIT_ACTIONS` of `core/monitoring/audit.ts`): an action is no
 * event kind, even where the hub gives both the same name (`task.worklog`, WM-16b); the rest of the module is read.
 */
function withoutAuditActions(text: string): string {
  return text.replace(/export const AUDIT_ACTIONS: readonly string\[\] = \[[^\]]*\];/, '');
}

describe('the event kinds of a feature (ADR-906 section 11)', () => {
  it('holds the table of the shared vectors, which the hub holds too', () => {
    expect(KIND_FEATURES).toEqual(vectors.kind_features);
    expect(new Set(Object.values(KIND_FEATURES))).toEqual(new Set([WORK_MANAGEMENT, MILESTONES]));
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
    const allowed = new Set(['core/work/kinds.ts', 'core/store/focus.ts', 'core/log/events.ts', 'core/work/names.ts']);
    const files = sources(SRC);
    expect(files.length).toBeGreaterThan(200);
    const naming = files
      .filter((path) => {
        const text = withoutAuditActions(readFileSync(path, 'utf8'));
        return Object.keys(KIND_FEATURES).some((kind) => text.includes(`'${kind}'`) || text.includes(`"${kind}"`));
      })
      .map((path) => relative(SRC, path).split('\\').join('/'));
    expect(new Set(naming)).toEqual(allowed);
  });

  it('reads an audit action named like a kind as the action it is, and nothing else of its module', () => {
    // `task.worklog` (WM-16b) is a sealed event kind and also the hub's audit action of a work log: the closed list of
    // audit actions (`AUDIT_ACTIONS`, a copy of `contracts/enums/audit-actions.json`) names it as an action, never in a
    // read of kinds; a kind named anywhere else in that module still counts
    const audit = readFileSync(join(SRC, 'core/monitoring/audit.ts'), 'utf8');
    const homonyms = Object.keys(KIND_FEATURES).filter((kind) => AUDIT_ACTIONS.includes(kind));
    expect(homonyms).toEqual(['task.worklog']);
    expect(audit.includes(`'task.worklog'`)).toBe(true);
    expect(withoutAuditActions(audit).includes(`'task.worklog'`)).toBe(false);
    expect(withoutAuditActions(`${audit}\nconst read = ['task.worklog'];`).includes(`'task.worklog'`)).toBe(true);
  });
});
