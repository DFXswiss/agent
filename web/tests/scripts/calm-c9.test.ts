// The sentences the calm-page guard lets show an ID (ADR-1892 section 6c, `C9_ACCEPTED` of `e2e/volume/calm.ts`): the
// catalogs' sentences for a subscription without an address, whole and with exactly one full UUID in the place of the
// ID, in both languages. Every other visible UUID stays a finding of C9.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { C9_ACCEPTED, CALM, problemsOf } from '../../e2e/volume/calm.ts';
import { WEB_DIR } from '../helpers';

const ID = '0193002d-0000-7000-8000-000000000042';
const OTHER = '0193002d-0000-7000-8000-000000000043';
const SHORT = '0193002d-…';
const PREFIX = 'address.missing.';
const LOCALES = ['en', 'de'] as const;

const catalog = (locale: string): Record<string, string> =>
  JSON.parse(readFileSync(join(WEB_DIR, 'src/core/i18n/lazy', `subscriptions.${locale}.json`), 'utf8')) as Record<
    string,
    string
  >;
const sentences = (locale: string): string[] =>
  Object.entries(catalog(locale))
    .filter(([key]) => key.startsWith(PREFIX))
    .map(([, text]) => text);
const filled = (text: string, id: string, label = 'pool-1'): string =>
  text.replaceAll('{id}', id).replaceAll('{label}', label);

/** The findings of a page whose only element with an ID shows `text`. */
const findings = (text: string, id = ID, fullList = true): string[] =>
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
      uuids: [{ id, text, where: 'subusage.row.link' }],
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
const FINDING = [`C9 UUID "${ID}" (subusage.row.link)`];

describe('calm guard: C9 accepted', () => {
  it('names the sentences of a subscription without an address alone, with their decision', () => {
    expect(Object.keys(C9_ACCEPTED)).toEqual([`subscriptions.${PREFIX}`]);
    for (const reason of Object.values(C9_ACCEPTED)) expect(reason).toMatch(/^ADR-1892 section 6c: /);
  });

  it.each(LOCALES)('accepts each of these sentences with its one full UUID (%s)', (locale) => {
    const texts = sentences(locale);
    expect(texts).toHaveLength(sentences('en').length);
    expect(texts.length).toBeGreaterThan(0);
    for (const text of texts) {
      expect(text.split('{id}'), text).toHaveLength(2);
      // on a full-list sub-page and on a landing page alike
      expect(findings(filled(text, ID)), text).toEqual([]);
      expect(findings(filled(text, ID), ID, false), text).toEqual([]);
    }
  });

  it('refuses a UUID alone, in full and shortened', () => {
    expect(findings(ID)).toEqual(FINDING);
    expect(findings(SHORT, SHORT)).toEqual([`C9 UUID "${SHORT}" (subusage.row.link)`]);
  });

  it.each(LOCALES)('refuses a shortened UUID in the place of the ID (%s)', (locale) => {
    for (const text of sentences(locale)) expect(findings(filled(text, SHORT), SHORT), text).toHaveLength(1);
  });

  it.each(LOCALES)('refuses a sentence with more or less text than the catalog has (%s)', (locale) => {
    for (const text of sentences(locale)) {
      const whole = filled(text, ID);
      for (const other of [`${whole} x`, `x ${whole}`, whole.slice(0, -1)])
        expect(findings(other), other).toEqual(FINDING);
    }
  });

  it('refuses a UUID in any other sentence, also in another one of the catalog', () => {
    for (const text of [`Subscription ${ID}`, `Address (subscription ${ID})`, `Abo ${ID} – 23 %`])
      expect(findings(text), text).toEqual(FINDING);
    const title = catalog('en')['title.detail']!.replace('{title}', ID).replace('{detail}', 'own sessions');
    expect(findings(title)).toEqual(FINDING);
  });

  it.each(LOCALES)('refuses a second UUID in the same text, in full or shortened (%s)', (locale) => {
    const labelled = sentences(locale).filter((text) => text.includes('{label}'));
    expect(labelled.length).toBeGreaterThan(0);
    for (const second of [ID, OTHER, SHORT]) {
      // the place of a name takes any text but an ID
      for (const text of labelled) expect(findings(filled(text, ID, second)), text).toEqual(FINDING);
      for (const text of sentences(locale)) expect(findings(`${filled(text, ID)} ${second}`), text).toEqual(FINDING);
    }
  });

  it('names at most five places and the number of the others', () => {
    const uuids = Array.from({ length: 7 }, () => ({ id: ID, text: ID, where: 'row' }));
    expect(problemsOf('phone', { ...CLEAN, uuids }, null)).toEqual([
      ...Array.from({ length: 5 }, () => `C9 UUID "${ID}" (row)`),
      'C9 UUID … 2 more',
    ]);
  });
});
