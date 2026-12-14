// U-WEB-work-catalog (ADR-906 section 14, D-906-1; WM-06): the strings of the shared parts call a topic a topic. Whether
// a topic is shown as a "project" is the owner's open decision; until it is made no string of the parts says so. The
// German strings of the parts write "ss", never "ß" (C10); the repository has no guard of its own for that, and
// develop's other catalogs still hold "ß" (not this package's strings).
import { describe, expect, it } from 'vitest';
import workDe from '../../../src/core/i18n/lazy/work.de.json';
import workEn from '../../../src/core/i18n/lazy/work.en.json';
import modesDe from '../../../src/core/i18n/lazy/modes.de.json';
import modesEn from '../../../src/core/i18n/lazy/modes.en.json';

describe('the strings of the shared parts', () => {
  it('name a topic a topic, never a project', () => {
    expect(Object.values(workEn).filter((text) => /project/i.test(text))).toEqual([]);
    expect(Object.values(workDe).filter((text) => /projekt/i.test(text))).toEqual([]);
    expect(workEn['key.ambiguous']).toBe('{key} names a task in two topics; open it from its topic.');
    expect(workDe['key.ambiguous']).toBe('{key} bezeichnet einen Task in zwei Themen; öffne ihn über sein Thema.');
  });

  it('write "ss" in German, never "ß" (REVIEW.md, calm pages C10), and have an English string for each', () => {
    // every German string of the parts: their own lazy catalog and the one key they add to the modes' catalog
    const german = [...Object.values(workDe), modesDe['way.inherited.key']];
    expect(german.filter((text) => text.includes('ß'))).toEqual([]);
    expect(workDe['dnd.dismiss']).toBe('Schliessen');
    expect(workDe['dnd.refused.hierarchy']).toContain('liesse');
    expect(Object.keys(workDe).sort()).toEqual(Object.keys(workEn).sort());
    expect(modesEn['way.inherited.key']).toBeTypeOf('string');
  });
});
