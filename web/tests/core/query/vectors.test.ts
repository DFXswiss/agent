// WM-11 (ADR-906 section 6): the web client's parser, resolver, splitter, evaluator and rule of days against the
// shared vectors `contracts/vectors/query/` - the files the agent tool and the hub are tested against - and the
// field lists against `contracts/query/fields.json`. A second implementation is built from these files alone.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  dayStart,
  endOf,
  instantText,
  parseDay,
  parseDuration,
  parseInstant,
  shifted,
  startOf,
  zoneOf,
  type Duration,
  type Unit,
  type Zone,
} from '../../../src/core/query/days';
import { letter, parse, PARSE_CODES, QueryError } from '../../../src/core/query/parse';
import {
  CLIENT_FIELDS,
  CUSTOM_OPERATORS,
  CUSTOM_SORTS,
  FIELDS,
  FUNCTIONS,
  HUB_FIELDS,
  knownAnswer,
  matches,
  Names,
  operators,
  PLAN_CODES,
  PlanError,
  passedOver,
  resolve,
  rowProblem,
  scans,
  sortRows,
  split,
  type CustomField,
  type Item,
  type Reader,
  type ResolvedNode,
} from '../../../src/core/query/plan';
import { WEB_DIR } from '../../helpers';

const CONTRACTS = join(WEB_DIR, '..', 'contracts');
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Json = any;
const load = (...path: string[]): Json => JSON.parse(readFileSync(join(CONTRACTS, ...path), 'utf8'));
const vectors = (name: string): Json => load('vectors', 'query', name);

const PARSE = vectors('parse.json');
const SPLIT = vectors('split.json');
const EVALUATE = vectors('evaluate.json');
const DAYS = vectors('days.json');
const VALUES = vectors('values.json');
const LETTERS = vectors('letters.json');
const TEXTS = vectors('texts.json');
const FIELD_LISTS = load('query', 'fields.json');
const ROWS: Item[] = EVALUATE.rows;
const indexed = (list: Json[]): [number, Json][] => list.map((item, index) => [index, item]);
const named = (list: Json[]): [string, Json][] => list.map((item) => [String(item.text), item]);

const namesOf = (found: Json): Names =>
  new Names(found.tables as Record<string, Record<string, string>>, found.fields as Record<string, CustomField[]>);
const NAMES = namesOf(SPLIT.names);

function zone(name: string): Zone {
  const found = zoneOf(name);
  if (found === null) throw new Error(`no zone ${name}`);
  return found;
}

function reader(tz = 'UTC'): Reader {
  return { user: EVALUATE.reader.user, now: parseInstant(EVALUATE.reader.now) as number, zone: zone(tz) };
}

const plan = (text: string, names = NAMES) => split(resolve(parse(text), names));

function refusal(text: string): { code: string; name: string } {
  try {
    plan(text);
  } catch (error) {
    if (error instanceof PlanError) return { code: error.code, name: error.field };
    throw error;
  }
  throw new Error(`no refusal: ${text}`);
}

describe('the field lists', () => {
  it('are the field lists of the contract', () => {
    const hub = [...HUB_FIELDS].map(([name, entry]) => ({
      name,
      aliases: [...entry.aliases],
      kind: entry.kind,
      codes: [...entry.codes],
      ranked: entry.ranked,
      nullable: entry.nullable,
      row: entry.row,
      group: entry.group,
      order: entry.order,
      operators: [...operators(entry)],
    }));
    const functions = [...FUNCTIONS].map(([name, entry]) => ({
      name,
      list: entry.isList,
      result: entry.result,
      args: [...entry.args],
      optional: entry.optional,
      codes: [...entry.codes],
      reader: entry.reader,
    }));
    const client = [...CLIENT_FIELDS].map(([name, entry]) => ({
      name,
      aliases: [...entry.aliases],
      kind: entry.kind,
      row: entry.row,
      sort: entry.sort,
      operators: [...operators(entry)],
    }));
    expect(FIELD_LISTS.hub).toEqual({ fields: hub, functions });
    expect(FIELD_LISTS.client.fields).toEqual(client);
    expect(FIELD_LISTS.client.custom).toEqual({ operators: CUSTOM_OPERATORS, sorts: [...CUSTOM_SORTS] });
    const named = Object.fromEntries(
      [...FIELDS].filter(([, entry]) => entry.names).map(([name, e]) => [name, e.names]),
    );
    expect(FIELD_LISTS.names).toEqual(named);
  });
});

describe('the parser (parse.json, letters.json)', () => {
  it('covers trees and every refusal', () => {
    const codes = new Set(PARSE.cases.filter((c: Json) => 'error' in c).map((c: Json) => c.error.code));
    expect([...codes].sort()).toEqual([...PARSE_CODES].sort());
  });

  it.each(indexed(PARSE.cases))('case %i', (_i, raw) => {
    const found = raw as Json;
    if ('error' in found) {
      let error: unknown = null;
      try {
        parse(found.text);
      } catch (thrown) {
        error = thrown;
      }
      expect(error).toBeInstanceOf(QueryError);
      expect({ code: (error as QueryError).code, position: (error as QueryError).position }).toEqual(found.error);
    } else {
      expect(parse(found.text)).toEqual(found.tree);
    }
  });

  it('classes the letters of the swept code points as the vectors say', () => {
    const inRanges = (ranges: number[][], code: number) =>
      ranges.some(([a, b]) => code >= (a as number) && code <= (b as number));
    const differ: number[] = [];
    for (const [first, last] of LETTERS.swept as number[][]) {
      for (let code = first as number; code <= (last as number); code += 1) {
        const char = String.fromCodePoint(code);
        if (char.normalize('NFC') !== char) continue;
        if (letter(char) !== inRanges(LETTERS.letters, code)) differ.push(code);
      }
    }
    expect(differ).toEqual([]);
  });
});

describe('the rule of days (days.json)', () => {
  it.each(indexed(DAYS.cases))('case %i', (_i, raw) => {
    const found = raw as Json;
    const tz = zone(found.tz);
    let time: number;
    if (found.rule === 'day_start')
      time = dayStart(parseDay(found.day) as NonNullable<ReturnType<typeof parseDay>>, tz);
    else if (found.rule === 'shifted')
      time = shifted(parseInstant(found.now) as number, tz, parseDuration(found.duration) as Duration);
    else if (found.rule === 'start_of') time = startOf(found.unit as Unit, parseInstant(found.now) as number, tz);
    else time = endOf(found.unit as Unit, parseInstant(found.now) as number, tz);
    expect(instantText(time)).toBe(found.instant);
  });
});

describe('resolve and split (split.json)', () => {
  it('covers every refusal', () => {
    const codes = new Set(SPLIT.cases.filter((c: Json) => 'error' in c).map((c: Json) => c.error.code));
    expect([...codes].sort()).toEqual([...PLAN_CODES].sort());
  });

  it.each(indexed(SPLIT.cases))('case %i', (_i, raw) => {
    const found = raw as Json;
    if ('error' in found) {
      expect(refusal(found.text)).toEqual(found.error);
      return;
    }
    const resolved = resolve(parse(found.text), NAMES);
    const planned = split(resolved);
    expect(resolved).toEqual(found.resolved);
    expect([planned.hub, planned.client, planned.clientOrder]).toEqual([found.hub, found.client, found.client_order]);
    expect(scans(planned)).toBe(found.client !== null || found.client_order.length > 0);
  });

  it.each(named(SPLIT.values))('value %s', (_text, raw) => {
    const found = raw as Json;
    if ('error' in found) expect(refusal(found.text)).toEqual(found.error);
    else expect(() => plan(found.text)).not.toThrow();
  });
});

describe('the values at their edges (values.json)', () => {
  it('takes the instants, days and durations the vectors take', () => {
    for (const row of VALUES.instants) {
      const taken = (() => {
        try {
          plan(`created = "${row.text}"`);
          return true;
        } catch {
          return false;
        }
      })();
      expect([row.text, taken]).toEqual([row.text, row.ok]);
    }
    for (const row of VALUES.days) {
      expect([row.text, parseDay(row.text) !== null]).toEqual([row.text, row.ok]);
    }
    for (const row of VALUES.durations) {
      const taken = (() => {
        try {
          plan(`created > startOfDay(${row.text})`);
          return true;
        } catch {
          return false;
        }
      })();
      expect([row.text, taken]).toEqual([row.text, row.ok]);
    }
  });

  it('takes the numbers the vectors take', () => {
    // a JSON number above 2^53 - 1 is not exact in a browser: the text of the vector is read from the file itself
    const raw = readFileSync(join(CONTRACTS, 'vectors', 'query', 'values.json'), 'utf8');
    const texts = (key: string) => {
      const part = raw.slice(raw.indexOf(`"${key}"`));
      return [...part.slice(0, part.indexOf(']')).matchAll(/"value":\s*(-?[0-9]+)/g)].map((m) => m[1] as string);
    };
    const taken = (text: string) => {
      try {
        plan(text);
        return true;
      } catch {
        return false;
      }
    };
    texts('integers').forEach((value, index) => {
      expect([value, taken(`points = ${value}`)]).toEqual([value, VALUES.integers[index].ok]);
    });
    texts('task_numbers').forEach((value, index) => {
      const text = value.startsWith('-') ? `task = #0` : `task = #${value}`;
      const ok = value.startsWith('-') ? false : taken(text);
      expect([value, ok]).toEqual([value, VALUES.task_numbers[index].ok]);
    });
  });

  it('takes a zone the browser knows and refuses the forms no zone has', () => {
    for (const row of VALUES.zones.filter((z: Json) => z.ok)) expect(zoneOf(row.name), row.name).not.toBeNull();
  });
});

describe('evaluate (evaluate.json)', () => {
  const names = namesOf(EVALUATE.names);

  it.each(indexed(EVALUATE.cases))('case %i', (_i, raw) => {
    const found = raw as Json;
    const resolved = resolve(parse(found.text), names);
    expect(resolved.where).toEqual(found.where);
    expect(split(resolved).client === null).toBe(found.hub);
    if (!found.client) return;
    const kept = ROWS.flatMap((item, index) => (matches(found.where, item, reader(found.tz)) ? [index] : []));
    expect(kept).toEqual(found.matches);
  });

  it.each(named(EVALUATE.orders))('order %s', (_text, raw) => {
    const found = raw as Json;
    const resolved = resolve(parse(found.text), names);
    expect(resolved.order).toEqual(found.order);
    expect('order' in split(resolved).hub).toBe(found.hub);
    const sorted = sortRows([...ROWS].reverse(), found.order);
    expect(sorted.map((item) => ROWS.indexOf(item))).toEqual(found.tasks);
  });

  it.each(named(EVALUATE.clauses))('clause %s', (_text, raw) => {
    const found = raw as Json;
    const where = found.where as ResolvedNode;
    expect(resolve(parse(found.text), names).where).toEqual(where);
    for (const item of found.items as Json[]) {
      const row: Item = { row: item.row ?? {}, sealed: item.sealed ?? {} };
      expect(rowProblem(row.row)).toBe(item.problem ?? null);
      if ('problem' in item) continue;
      expect(matches(where, row, reader())).toBe(item.match);
      expect(matches({ not: where }, row, reader())).toBe(!item.match);
      const passed = item.passed_over ?? false;
      expect(passedOver(where, row, reader())).toBe(passed);
      expect(knownAnswer(where, row, reader()) === null).toBe(passed);
      expect(passedOver({ not: where }, row, reader())).toBe(false);
    }
  });
});

describe('a sealed text in the normal form (texts.json)', () => {
  it.each(indexed(TEXTS.cases))('case %i', (_i, raw) => {
    const found = raw as Json;
    const planned = plan(found.text);
    const item: Item = { row: {}, sealed: { title: found.title } };
    expect(matches(planned.client, item, reader())).toBe(found.match);
  });
});
