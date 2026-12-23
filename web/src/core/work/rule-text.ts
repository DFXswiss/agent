// The condition of an automation rule as text of the query language (ADR-906 sections 6 and 8; work package WM-15a):
// the hub keeps a rule's condition as the hub part of a query (`query_node`: `and`, `or`, `not` and clauses over hub
// fields, with IDs where a field names a person, a topic, a status or a resolution), and a page shows it as the words a
// person would type into the query field of WM-11 - the field, the operator in capitals, the value as one bare word or
// quoted (`quoted` of the completion). An ID is shown by its name where the reader knows it (`name`), else by the
// page's word for an unknown value: never an ID as the text (rule E-19). This is a reading of the stored condition, not
// an editor: a text built here is never sent back to the hub.
import { quoted } from '../query/complete';
import { isRecord } from '../registry';

/** The words of an operator, as the language writes it. */
const OPERATORS: Readonly<Record<string, string>> = {
  '=': '=',
  '!=': '!=',
  '<': '<',
  '<=': '<=',
  '>': '>',
  '>=': '>=',
  in: 'IN',
  not_in: 'NOT IN',
  empty: 'IS EMPTY',
  not_empty: 'IS NOT EMPTY',
};

/** How deep a condition is printed at most (the hub's bound is 8). */
const DEPTH_MAX = 10;

/** The name of an ID `value` of `field` as the reader knows it; null when it is not known here. */
export type ValueName = (field: string, value: string) => string | null;

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function valueText(field: string, value: unknown, name: ValueName, unknown: string, depth: number): string {
  if (typeof value === 'number') return String(value);
  if (typeof value === 'string') {
    if (!UUID_RE.test(value)) return quoted(value);
    const found = name(field, value);
    return found === null ? unknown : quoted(found);
  }
  if (isRecord(value) && typeof value.duration === 'string') return value.duration;
  if (isRecord(value) && typeof value.fn === 'string' && Array.isArray(value.args) && depth < DEPTH_MAX) {
    const args = value.args.map((arg) => valueText(field, arg, name, unknown, depth + 1));
    return `${value.fn}(${args.join(', ')})`;
  }
  return unknown;
}

function nodeText(node: unknown, name: ValueName, unknown: string, depth: number): string {
  if (!isRecord(node) || depth > DEPTH_MAX) return unknown;
  for (const join of ['and', 'or'] as const) {
    const parts = node[join];
    if (Array.isArray(parts)) {
      const texts = parts.map((part) => {
        const text = nodeText(part, name, unknown, depth + 1);
        // a group of the other join inside this one keeps its brackets
        return isRecord(part) && (Array.isArray(part.and) || Array.isArray(part.or)) ? `(${text})` : text;
      });
      return texts.join(join === 'and' ? ' AND ' : ' OR ');
    }
  }
  if ('not' in node) return `NOT (${nodeText(node.not, name, unknown, depth + 1)})`;
  const field = typeof node.field === 'string' ? node.field : null;
  const op = typeof node.op === 'string' ? OPERATORS[node.op] : undefined;
  if (field === null || op === undefined) return unknown;
  if (node.op === 'empty' || node.op === 'not_empty') return `${field} ${op}`;
  if (node.op === 'in' || node.op === 'not_in') {
    if (isRecord(node.list)) return `${field} ${op} ${valueText(field, node.list, name, unknown, depth + 1)}`;
    const values = Array.isArray(node.values) ? node.values : [];
    return `${field} ${op} (${values.map((value) => valueText(field, value, name, unknown, depth + 1)).join(', ')})`;
  }
  return `${field} ${op} ${valueText(field, node.value, name, unknown, depth + 1)}`;
}

/** The condition `where` as text of the query language (module comment); `unknown` for a value not known here. */
export function conditionText(where: unknown, name: ValueName, unknown: string): string {
  return nodeText(where, name, unknown, 0);
}
