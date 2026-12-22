// The parser of the query language in the web client (ADR-906 section 6; work package WM-11): the text of a query ->
// its tree. The twin of the agent tool's `agent_platform.taskquery`; both are tested against the shared vectors
// `contracts/vectors/query/parse.json` and `letters.json`, which fix which reading wins where a text fits several
// productions of the grammar.
//
// The tree:
//
//   {where: <node> | null, order: [{field, dir: 'asc' | 'desc'}, …]}
//   <node>  = {and: [<node>, …]} | {or: [<node>, …]} | {not: <node>}
//           | {field, op: '=' | '!=' | '<' | '<=' | '>' | '>=' | '~' | '!~', value}
//           | {field, op: 'in' | 'not_in', values: [<value>, …]} | {field, op: 'in' | 'not_in', list: <function>}
//           | {field, op: 'empty' | 'not_empty'}
//   <field> = {name: <identifier in lower case>} | {cf: <the custom field's name as written>}
//   <value> = {string} | {number} | {date} | {duration} | {key} | {handle: <integer>} | {fn, args: [<value>, …]}
//
// The characters ("The characters of a query" of the ADR): the text is brought into the normal form NFC before
// anything of it is read; a letter is a character of the Unicode category L (`\p{L}`), a digit `0`-`9`, `upper`
// `A`-`Z`; positions count code points of the normal form, never UTF-16 units. Keywords, field names and function
// names are compared in lower case (`toLowerCase`, the Unicode default mapping without a language). Only space, tab,
// carriage return and line feed separate tokens. No text makes the parser descend deeper than its bounds: brackets
// and functions are counted before a descent is taken.
import { DAY_RE, parseDay } from './days';

export const MAX_TEXT = 4000;
export const MAX_DEPTH = 8;
export const MAX_CLAUSES = 50;
export const MAX_VALUES = 100;
export const MAX_ARGS = 4;
/** How deep functions stand inside one another: a function as the argument of a function, no deeper. */
export const MAX_CALLS = 2;
export const MAX_ORDER = 3;
export const KEYWORDS: ReadonlySet<string> = new Set([
  'and',
  'or',
  'not',
  'in',
  'is',
  'empty',
  'order',
  'by',
  'asc',
  'desc',
]);
export const COMPARE = ['=', '!=', '<=', '>=', '<', '>', '~', '!~'] as const;
export const PARSE_CODES = [
  'too_long',
  'too_deep',
  'too_many',
  'character',
  'string_open',
  'string_escape',
  'end',
  'token',
  'field',
  'operator',
  'value',
  'keyword',
  'date',
] as const;
export type ParseCode = (typeof PARSE_CODES)[number];
export const SEPARATORS = ' \t\r\n';
const DURATION = /^[+-]?[0-9]+[dwhm]$/;
const NUMBER = /^-?[0-9]+(\.[0-9]+)?$/;
const KEY = /^[A-Z][A-Z0-9]*-[0-9]+$/;
const SYMBOLS = ['!=', '!~', '<=', '>=', '=', '<', '>', '~', '(', ')', ',', '[', ']'];
const DIGITS = '0123456789';
const LETTER = /^\p{L}$/u;

export type Field = { readonly name: string } | { readonly cf: string };
export type Value =
  | { readonly string: string }
  | { readonly number: string }
  | { readonly date: string }
  | { readonly duration: string }
  | { readonly key: string }
  | { readonly handle: number }
  | Call;
export interface Call {
  readonly fn: string;
  readonly args: readonly Value[];
}
export type Node =
  { readonly and: readonly Node[] } | { readonly or: readonly Node[] } | { readonly not: Node } | Clause;
export interface Clause {
  readonly field: Field;
  readonly op: string;
  readonly value?: Value;
  readonly values?: readonly Value[];
  readonly list?: Call;
}
export interface OrderItem {
  readonly field: Field;
  readonly dir: 'asc' | 'desc';
}
export interface Tree {
  readonly where: Node | null;
  readonly order: readonly OrderItem[];
}

/** A text that is no query: a code of `PARSE_CODES` and the position of the offending character (code points). */
export class QueryError extends Error {
  constructor(
    readonly code: ParseCode,
    readonly position: number,
  ) {
    super(code);
    this.name = 'QueryError';
  }
}

/** A letter of the grammar: one character of the Unicode category L. */
export function letter(char: string): boolean {
  return LETTER.test(char);
}

function wordChar(char: string | undefined): boolean {
  return char !== undefined && (letter(char) || DIGITS.includes(char) || char === '_');
}

/** Whether a character is half of a surrogate pair: no character of a text, nothing could seal or send it. */
function lone(char: string): boolean {
  const code = char.codePointAt(0) as number;
  return code >= 0xd800 && code <= 0xdfff;
}

/**
 * The characters of a query text in the form it is read in, one per code point: within the bound as written, of
 * characters only (also in a string), in the normal form and within the bound there as well.
 */
export function read(text: string): string[] {
  const written = [...text];
  if (written.length > MAX_TEXT) throw new QueryError('too_long', MAX_TEXT);
  const half = written.findIndex(lone);
  if (half >= 0) throw new QueryError('character', half);
  const normal = [...text.normalize('NFC')];
  if (normal.length > MAX_TEXT) throw new QueryError('too_long', MAX_TEXT);
  return normal;
}

type Kind = 'word' | 'string' | 'symbol' | 'handle' | 'end';
type Token = readonly [Kind, string, number];

function readString(chars: string[], start: number): [string, number] {
  const found: string[] = [];
  let index = start + 1;
  while (index < chars.length) {
    const char = chars[index] as string;
    if (char === '"') return [found.join(''), index + 1];
    if (char === '\\') {
      const next = chars[index + 1];
      if (next !== '"' && next !== '\\') throw new QueryError('string_escape', index);
      found.push(next);
      index += 2;
      continue;
    }
    found.push(char);
    index += 1;
  }
  throw new QueryError('string_open', start);
}

function startsWith(chars: string[], index: number, symbol: string): boolean {
  return [...symbol].every((char, offset) => chars[index + offset] === char);
}

/** The tokens of a query text in its normal form, ending with the end token. */
export function tokens(text: string): Token[] {
  const chars = read(text);
  const found: Token[] = [];
  let index = 0;
  const digit = (at: number) => chars[at] !== undefined && DIGITS.includes(chars[at] as string);
  while (index < chars.length) {
    const char = chars[index] as string;
    if (SEPARATORS.includes(char)) {
      index += 1;
    } else if (char === '"') {
      const [value, after] = readString(chars, index);
      found.push(['string', value, index]);
      index = after;
    } else if (char === '#' && digit(index + 1)) {
      let after = index + 1;
      while (digit(after)) after += 1;
      if (after < chars.length && (wordChar(chars[after]) || chars[after] === '.' || chars[after] === '-')) {
        throw new QueryError('character', after);
      }
      found.push(['handle', chars.slice(index + 1, after).join(''), index]);
      index = after;
    } else if (wordChar(char) || ((char === '+' || char === '-') && digit(index + 1))) {
      let after = index + 1;
      while (after < chars.length && (wordChar(chars[after]) || chars[after] === '.' || chars[after] === '-')) {
        after += 1;
      }
      found.push(['word', chars.slice(index, after).join(''), index]);
      index = after;
    } else {
      const symbol = SYMBOLS.find((item) => startsWith(chars, index, item));
      if (symbol === undefined) throw new QueryError('character', index);
      found.push(['symbol', symbol, index]);
      index += symbol.length;
    }
  }
  found.push(['end', '', chars.length]);
  return found;
}

const lower = (text: string): string => text.toLowerCase();

class Parser {
  readonly tokens: Token[];
  at = 0;
  clauses = 0;

  constructor(text: string) {
    this.tokens = tokens(text);
  }

  get token(): Token {
    return this.tokens[this.at] as Token;
  }

  keyword(word: string): boolean {
    const [kind, text] = this.token;
    return kind === 'word' && lower(text) === word;
  }

  symbol(text: string): boolean {
    return this.token[0] === 'symbol' && this.token[1] === text;
  }

  take(): Token {
    const token = this.token;
    this.at += 1;
    return token;
  }

  fail(code: ParseCode): QueryError {
    return new QueryError(this.token[0] === 'end' ? 'end' : code, this.token[2]);
  }

  expectSymbol(text: string): void {
    if (!this.symbol(text)) throw this.fail('token');
    this.at += 1;
  }

  expectKeyword(word: string): void {
    if (!this.keyword(word)) throw this.fail('token');
    this.at += 1;
  }

  query(): Tree {
    const where = this.token[0] === 'end' || this.keyword('order') ? null : this.orExpr(1);
    const order: OrderItem[] = [];
    if (this.keyword('order')) {
      this.at += 1;
      this.expectKeyword('by');
      order.push(this.orderField());
      while (this.symbol(',')) {
        this.at += 1;
        if (order.length === MAX_ORDER) throw this.fail('too_many');
        order.push(this.orderField());
      }
    }
    if (this.token[0] !== 'end') throw this.fail('token');
    return { where, order };
  }

  orderField(): OrderItem {
    const field = this.field();
    let dir: 'asc' | 'desc' = 'asc';
    if (this.keyword('asc') || this.keyword('desc')) dir = lower(this.take()[1]) as 'asc' | 'desc';
    return { field, dir };
  }

  orExpr(depth: number): Node {
    const found = [this.andExpr(depth)];
    while (this.keyword('or')) {
      this.at += 1;
      found.push(this.andExpr(depth));
    }
    return found.length === 1 ? (found[0] as Node) : { or: found };
  }

  andExpr(depth: number): Node {
    const found = [this.notExpr(depth)];
    while (this.keyword('and')) {
      this.at += 1;
      found.push(this.notExpr(depth));
    }
    return found.length === 1 ? (found[0] as Node) : { and: found };
  }

  notExpr(depth: number): Node {
    if (this.keyword('not')) {
      this.at += 1;
      return { not: this.primary(depth) };
    }
    return this.primary(depth);
  }

  primary(depth: number): Node {
    if (this.symbol('(')) {
      if (depth > MAX_DEPTH) throw this.fail('too_deep');
      this.at += 1;
      const found = this.orExpr(depth + 1);
      this.expectSymbol(')');
      return found;
    }
    return this.clause();
  }

  field(): Field {
    const [kind, text] = this.token;
    const chars = [...text];
    if (kind !== 'word' || KEYWORDS.has(lower(text)) || !letter(chars[0] as string) || !chars.every(wordChar)) {
      throw this.fail('field');
    }
    this.at += 1;
    if (lower(text) === 'cf' && this.symbol('[')) {
      this.at += 1;
      const name = this.string();
      this.expectSymbol(']');
      return { cf: name };
    }
    return { name: lower(text) };
  }

  /** The production `string` where the grammar takes nothing else: a quoted string or a bare word without a sign. */
  string(): string {
    const [kind, text, position] = this.token;
    if (kind === 'string') {
      this.at += 1;
      return text;
    }
    if (kind !== 'word' || text[0] === '+' || text[0] === '-') throw this.fail('value');
    if (KEYWORDS.has(lower(text))) throw new QueryError('keyword', position);
    this.at += 1;
    return text;
  }

  clause(): Clause {
    this.clauses += 1;
    if (this.clauses > MAX_CLAUSES) throw this.fail('too_many');
    const field = this.field();
    const [kind, text] = this.token;
    if (kind === 'symbol' && (text === '~' || text === '!~')) {
      const op = this.take()[1];
      return { field, op, value: { string: this.string() } };
    }
    if (kind === 'symbol' && (COMPARE as readonly string[]).includes(text)) {
      const op = this.take()[1];
      return { field, op, value: this.value(0) };
    }
    let negated = false;
    if (this.keyword('is')) {
      this.at += 1;
      if (this.keyword('not')) {
        this.at += 1;
        negated = true;
      }
      this.expectKeyword('empty');
      return { field, op: negated ? 'not_empty' : 'empty' };
    }
    if (this.keyword('not')) {
      this.at += 1;
      negated = true;
    }
    if (!this.keyword('in')) throw this.fail('operator');
    this.at += 1;
    const op = negated ? 'not_in' : 'in';
    if (this.symbol('(')) {
      this.at += 1;
      return { field, op, values: this.values(MAX_VALUES, 0) };
    }
    const [listKind, name] = this.token;
    if (listKind !== 'word' || !this.called()) throw this.fail('value');
    return { field, op, list: this.function(name, 1) };
  }

  called(): boolean {
    const following = this.tokens[this.at + 1] as Token;
    return following[0] === 'symbol' && following[1] === '(';
  }

  values(most: number, calls: number): Value[] {
    const found = [this.value(calls)];
    while (this.symbol(',')) {
      this.at += 1;
      if (found.length === most) throw this.fail('too_many');
      found.push(this.value(calls));
    }
    this.expectSymbol(')');
    return found;
  }

  function(name: string, calls: number): Call {
    const chars = [...name];
    if (!letter(chars[0] as string) || !chars.every(wordChar)) throw this.fail('value');
    this.at += 2;
    if (this.symbol(')')) {
      this.at += 1;
      return { fn: lower(name), args: [] };
    }
    return { fn: lower(name), args: this.values(MAX_ARGS, calls) };
  }

  value(calls: number): Value {
    const [kind, text, position] = this.token;
    if (kind === 'string') {
      this.at += 1;
      return { string: text };
    }
    if (kind === 'handle') {
      this.at += 1;
      return { handle: Number(text) };
    }
    if (kind !== 'word') throw this.fail('value');
    return this.word(text, position, calls);
  }

  word(text: string, position: number, calls: number): Value {
    if (DAY_RE.test(text)) {
      if (parseDay(text) === null) throw new QueryError('date', position);
      this.at += 1;
      return { date: text };
    }
    if (DURATION.test(text)) {
      this.at += 1;
      return { duration: text };
    }
    if (NUMBER.test(text)) {
      this.at += 1;
      return { number: text };
    }
    if (KEY.test(text)) {
      this.at += 1;
      return { key: text };
    }
    if (text[0] === '+' || text[0] === '-') throw new QueryError('value', position);
    if (KEYWORDS.has(lower(text))) throw new QueryError('keyword', position);
    if (this.called()) {
      if (calls === MAX_CALLS) throw new QueryError('too_deep', position);
      return this.function(text, calls + 1);
    }
    this.at += 1;
    return { string: text };
  }
}

/** How many nodes deep a tree is: a clause is 1, `and`, `or` and `not` one more than their deepest child. */
export function depth(node: Node | null): number {
  if (node === null) return 0;
  let children: readonly Node[] = [];
  if ('and' in node) children = node.and;
  else if ('or' in node) children = node.or;
  else if ('not' in node) children = [node.not];
  return 1 + children.reduce((most, child) => Math.max(most, depth(child)), 0);
}

/** The tree of a query text; `QueryError` for a text that is no query. */
export function parse(text: string): Tree {
  const found = new Parser(text).query();
  if (depth(found.where) > MAX_DEPTH) throw new QueryError('too_deep', 0);
  return found;
}
