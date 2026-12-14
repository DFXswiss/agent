// U-WEB-work-codes (ADR-906 sections 1, 2 and 10; WM-06): the closed lists the shared parts draw are those of the
// contracts, which the hub holds as well - a code the hub adds without the client fails here.
import { describe, expect, it } from 'vitest';
import {
  BUILT_IN_LEVEL,
  CATEGORIES,
  COLORS,
  ICONS,
  isCategory,
  isColorName,
  isIconCode,
  isIssueType,
  isLevel,
  isUrgencyCode,
  ISSUE_TYPES,
  LEVEL_TYPE,
  LEVELS,
  URGENCIES,
} from '../../../src/core/work/codes';
import common from '../../../../contracts/common.json';

const enumOf = (name: string): unknown => (common.$defs as Record<string, { enum?: unknown }>)[name]!.enum;

describe('the codes of work management', () => {
  it('are the closed lists of the contracts', () => {
    expect([...ICONS]).toEqual(enumOf('issue_icon'));
    expect([...ISSUE_TYPES]).toEqual(enumOf('issue_type'));
    expect([...LEVELS]).toEqual(enumOf('issue_level'));
    expect([...COLORS]).toEqual(enumOf('label_color'));
    expect([...URGENCIES]).toEqual(enumOf('task_urgency'));
    expect([...CATEGORIES]).toEqual(enumOf('task_status'));
  });

  it('gives every built-in type its level and every level a built-in type of it', () => {
    expect(Object.keys(BUILT_IN_LEVEL)).toEqual(ISSUE_TYPES.filter((type) => type !== 'custom'));
    for (const [level, type] of Object.entries(LEVEL_TYPE)) expect(BUILT_IN_LEVEL[type]).toBe(level);
    // every built-in type is an icon code of its own
    for (const type of Object.keys(BUILT_IN_LEVEL)) expect(isIconCode(type)).toBe(true);
  });

  it('tells a code of each list from anything else', () => {
    expect([isCategory('todo'), isCategory('done'), isCategory(1)]).toEqual([true, false, false]);
    expect([isIssueType('custom'), isIssueType('Task')]).toEqual([true, false]);
    expect([isLevel('subtask'), isLevel(null)]).toEqual([true, false]);
    expect([isIconCode('design'), isIconCode('zap')]).toEqual([true, false]);
    expect([isColorName('pink'), isColorName('teal')]).toEqual([true, false]);
    expect([isUrgencyCode('urgent'), isUrgencyCode('critical')]).toEqual([true, false]);
  });
});
