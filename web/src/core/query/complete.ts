// The completion of the query field (ADR-906 section 6, "on the task overview beside the simple filters, with
// completion of fields, operators, values and functions"; work package WM-11). It reads the text before the caret
// leniently - a text being typed is rarely a query yet - and offers what may stand where the caret is: a field (with
// `NOT`, `(` and `ORDER BY`), an operator the field takes, a value of the field - a code of its closed list, a name of
// the organization's sealed profiles, a function of its kind -, or `AND`, `OR` and `ORDER BY` after a clause. It
// decides nothing: the parser and the resolver judge the text that is sent.
import {
  CLIENT,
  CODE,
  FIELDS,
  FUNCTIONS,
  ID,
  LABELS,
  type Names,
  operators,
  TASK,
  TIME,
  DAY_KIND,
  USER,
  folded,
} from './plan';

/** What may replace the text from `start` to `end` (code units of the text). */
export interface Completion {
  readonly start: number;
  readonly end: number;
  readonly options: readonly string[];
}

/** The most options offered at once (the list is narrowed by typing). */
export const OPTIONS_MAX = 20;

const TOKEN = /"(?:[^"\\]|\\.)*"?|[\p{L}\p{N}_.+#-]+|!=|!~|<=|>=|[=<>~(),[\]]/gu;
const WORD = /[\p{L}\p{N}_.+#-]+$/u;
const OPERATOR_TEXT: Readonly<Record<string, string>> = {
  in: 'IN',
  not_in: 'NOT IN',
  empty: 'IS EMPTY',
  not_empty: 'IS NOT EMPTY',
};
const COMPARES = new Set(['=', '!=', '<', '<=', '>', '>=', '~', '!~']);
const JOINS = new Set(['and', 'or', 'not', '(']);

/** A text as the value of a query: as it is when it is one bare word, else quoted. */
export function quoted(text: string): string {
  return /^[\p{L}\p{N}_][\p{L}\p{N}_.-]*$/u.test(text) && !/^[0-9+-]/u.test(text)
    ? text
    : `"${text.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}

function fieldNames(names: Names): string[] {
  const custom = Object.values(names.fields)
    .flat()
    .map((item) => `cf[${quoted(item.name)}]`);
  return [...FIELDS.keys(), ...custom];
}

function tableValues(names: Names, table: string | null): string[] {
  if (table === null) return [];
  return Object.values(names.tables[table] ?? {}).map(quoted);
}

function functionsOf(kind: string, list: boolean): string[] {
  return [...FUNCTIONS]
    .filter(([, entry]) => entry.result === kind && entry.isList === list)
    .map(([name]) => `${name}()`);
}

/** The values a field takes after its operator or in the list of an `IN`: codes, names, functions of its kind. */
function valuesOf(field: string, names: Names): string[] {
  const custom = /^cf\[/.test(field);
  if (custom) {
    const name = field.slice(3, -1).replace(/^"|"$/g, '');
    const def = Object.values(names.fields)
      .flat()
      .find((item) => folded(item.name) === folded(name));
    if (def === undefined) return [];
    if (def.type === 'bool') return ['yes', 'no'];
    return (def.options ?? []).map((option) => quoted(option.label));
  }
  // a field `fieldOf` named: one of the lists
  const entry = FIELDS.get(field)!;
  if (entry.kind === CODE) return [...entry.codes];
  if (entry.kind === TIME || entry.kind === DAY_KIND) return functionsOf(TIME, false);
  if (entry.kind === USER) return [...functionsOf(USER, false), ...tableValues(names, entry.names)];
  if (entry.kind === ID) return tableValues(names, entry.names);
  if (entry.kind === LABELS) return tableValues(names, 'labels');
  return [];
}

/** The functions that give a list a field's `IN` takes without a `(` (`IN childrenOf(…)`): of a task or an ID field. */
function listFunctionsOf(field: string): string[] {
  const kind = FIELDS.get(field)?.kind;
  return kind === TASK || kind === ID ? functionsOf(kind, true) : [];
}

/** The field a written name stands for (its name or an alias), or the custom field as written. */
function fieldOf(word: string): string | null {
  if (/^cf\[/.test(word)) return word;
  const wanted = word.toLowerCase();
  for (const [name, entry] of FIELDS) if (name === wanted || entry.aliases.includes(wanted)) return name;
  return null;
}

/** What may stand at `caret` in `text` (module comment). */
export function complete(text: string, caret: number, names: Names): Completion {
  const before = text.slice(0, caret);
  const partial = WORD.exec(before)?.[0] ?? '';
  const start = caret - partial.length;
  const tokens = [...before.slice(0, start).matchAll(TOKEN)].map((match) => match[0]);
  // a custom field `cf[...]` is one token for what follows it
  const merged: string[] = [];
  for (let index = 0; index < tokens.length; index += 1) {
    if (tokens[index]?.toLowerCase() === 'cf' && tokens[index + 1] === '[' && tokens[index + 3] === ']') {
      merged.push(`cf[${tokens[index + 2]}]`);
      index += 3;
    } else merged.push(tokens[index]!);
  }
  const last = merged.at(-1)?.toLowerCase();
  // a `(` or a `,` inside the list of an `IN` stands before a value, never before a clause
  const inList = (last === '(' || last === ',') && openList(merged);
  let options: string[];
  if (last === undefined || (JOINS.has(last) && !inList) || last === 'by' || (last === ',' && inOrder(merged))) {
    const fields = fieldNames(names);
    options =
      last === 'by' || last === ',' ? fields : [...fields, 'NOT', '(', ...(last === undefined ? ['ORDER BY'] : [])];
  } else if (fieldOf(merged.at(-1)!) !== null && !inOrder(merged)) {
    const field = fieldOf(merged.at(-1)!)!;
    const entry = FIELDS.get(field);
    const ops = entry === undefined ? ['=', '!=', 'IN', 'NOT IN', 'IS EMPTY', 'IS NOT EMPTY'] : [...operators(entry)];
    options = ops.map((op) => OPERATOR_TEXT[op] ?? op);
  } else if (last === 'in') {
    // after `IN`: the list's `(`, or a function that gives a list of the field's kind
    const field = clauseField(merged);
    options = field === null ? [] : ['(', ...listFunctionsOf(field)];
  } else if (COMPARES.has(last) || inList) {
    // a value: after an operator, or one of the list of an `IN`
    const field = clauseField(merged);
    options = field === null ? [] : valuesOf(field, names);
    if (field !== null && FIELDS.get(field)?.evaluator === CLIENT && (last === '~' || last === '!~')) options = [];
  } else {
    options = inOrder(merged) ? ['ASC', 'DESC', ','] : ['AND', 'OR', 'ORDER BY'];
  }
  const wanted = folded(partial);
  const found = [...new Set(options)].filter((option) => folded(option).startsWith(wanted)).slice(0, OPTIONS_MAX);
  return { start, end: caret, options: found };
}

/** Whether the tokens stand after `ORDER BY`. */
function inOrder(tokens: readonly string[]): boolean {
  return tokens.some((token, index) => token.toLowerCase() === 'order' && tokens[index + 1]?.toLowerCase() === 'by');
}

/** Whether the last `(` of the tokens is the open list of an `IN`. */
function openList(tokens: readonly string[]): boolean {
  let depth = 0;
  for (let index = tokens.length - 1; index >= 0; index -= 1) {
    if (tokens[index] === ')') depth += 1;
    else if (tokens[index] === '(') {
      if (depth === 0) return tokens[index - 1]?.toLowerCase() === 'in';
      depth -= 1;
    }
  }
  return false;
}

/** The field of the clause the tokens end in: the nearest word before its operator that names a field. */
function clauseField(tokens: readonly string[]): string | null {
  for (let index = tokens.length - 1; index >= 0; index -= 1) {
    const token = tokens[index]!;
    if (COMPARES.has(token) || ['in', 'not', '(', ','].includes(token.toLowerCase()) || /^"/.test(token)) continue;
    const field = fieldOf(token);
    if (field !== null) return field;
    if (index < tokens.length - 1 && !COMPARES.has(tokens[index + 1]!)) continue;
    return null;
  }
  return null;
}
