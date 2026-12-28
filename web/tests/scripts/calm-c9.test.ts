// The places the calm-page guard lets show an ID (ADR-1892 section 6c, `C9_ACCEPTED` of `e2e/volume/calm.ts`): the title
// of a subscription whose address does not open in this browser, with one full UUID as its whole text. Every other
// visible UUID stays a finding of C9.
import { describe, expect, it } from 'vitest';
import { C9_ACCEPTED, CALM, problemsOf } from '../../e2e/volume/calm.ts';

const ID = '0193002d-0000-7000-8000-000000000042';
const OTHER = '0193002d-0000-7000-8000-000000000043';
const SHORT = '0193002d-…';
const PLACES = Object.keys(C9_ACCEPTED);

/** The findings of a page whose only element with an ID, the one named `where`, shows `text`. */
const findings = (text: string, where: string, id = ID, fullList = true): string[] =>
  problemsOf(
    'desktop',
    {
      fullList,
      height: CALM.desktop.max,
      rows: 0,
      list: null,
      long: [],
      dialogLong: [],
      buttons: [],
      boxes: [],
      milliseconds: [],
      states: [],
      uuids: [{ id, text, where }],
    },
    null,
  );
/** A page with nothing to find. */
const CLEAN = {
  fullList: true,
  height: 0,
  rows: 0,
  list: null,
  long: [],
  dialogLong: [],
  buttons: [],
  boxes: [],
  milliseconds: [],
  states: [],
};

describe('calm guard: C9 accepted', () => {
  it('names the titles of a subscription alone, with their decision', () => {
    expect(PLACES.length).toBeGreaterThan(0);
    for (const place of PLACES) expect(place).toMatch(/\.(title|name|link|text)$/);
    for (const reason of Object.values(C9_ACCEPTED)) expect(reason).toMatch(/^ADR-1892 section 6c: /);
  });

  it.each(PLACES)('accepts one full UUID as the whole text of %s', (place) => {
    // on a full-list sub-page and on a landing page alike
    expect(findings(ID, place)).toEqual([]);
    expect(findings(ID, place, ID, false)).toEqual([]);
  });

  it.each(PLACES)('refuses a shortened UUID, a second one and one within another text in %s', (place) => {
    expect(findings(SHORT, place, SHORT)).toEqual([`C9 UUID "${SHORT}" (${place})`]);
    for (const text of [`${ID} ${OTHER}`, `${ID} (own sessions)`, `Subscription ${ID}`, `x${ID}`])
      expect(findings(text, place), text).toEqual([`C9 UUID "${ID}" (${place})`]);
  });

  it('refuses a UUID anywhere else, also as the whole text', () => {
    for (const place of ['subusage.row', 'span in subcard.title', 'toString', 'home.card'])
      expect(findings(ID, place), place).toEqual([`C9 UUID "${ID}" (${place})`]);
  });

  it('names at most five places and the number of the others', () => {
    const uuids = Array.from({ length: 7 }, () => ({ id: ID, text: ID, where: 'row' }));
    expect(problemsOf('phone', { ...CLEAN, uuids }, null)).toEqual([
      ...Array.from({ length: 5 }, () => `C9 UUID "${ID}" (row)`),
      'C9 UUID … 2 more',
    ]);
  });
});
