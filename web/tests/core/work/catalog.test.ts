// U-WEB-work-catalog (ADR-906 section 14, D-906-1; WM-06): the strings of the shared parts call a topic a topic. Whether
// a topic is shown as a "project" is the owner's open decision; until it is made no string of the parts says so.
import { describe, expect, it } from 'vitest';
import workDe from '../../../src/core/i18n/lazy/work.de.json';
import workEn from '../../../src/core/i18n/lazy/work.en.json';

describe('the strings of the shared parts', () => {
  it('name a topic a topic, never a project', () => {
    expect(Object.values(workEn).filter((text) => /project/i.test(text))).toEqual([]);
    expect(Object.values(workDe).filter((text) => /projekt/i.test(text))).toEqual([]);
    expect(workEn['key.ambiguous']).toBe('{key} names a task in two topics; open it from its topic.');
    expect(workDe['key.ambiguous']).toBe('{key} bezeichnet einen Task in zwei Themen; öffne ihn über sein Thema.');
  });
});
