// The maximum response times the volume gate judges by, read from their one place each (owner's rule of 2026-12-30): the
// default from `scripts/list_entries.py` (`DEFAULT_MAX_MS`), and the maximum of an endpoint from its row in
// `docs/platform/measurements/response-times.csv` (`max_ms`). No number of them stands in the web tests.
import { readFileSync } from 'node:fs';

const ROOT = new URL('../../../', import.meta.url);
const read = (path: string): string => readFileSync(new URL(path, ROOT), 'utf8');

/** The maximum in ms the text of `scripts/list_entries.py` names. */
export function defaultMaxMs(source: string = read('scripts/list_entries.py')): number {
  const found = /^DEFAULT_MAX_MS = ([0-9.]+)$/m.exec(source);
  if (found === null) throw new Error('scripts/list_entries.py names no DEFAULT_MAX_MS');
  return Number(found[1]);
}

const HEADER = 'endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason';
const ROW = /^([A-Z]+) ([^,"]+),[^,]*,[^,]*,[^,]*,([0-9.]+),/;
const escaped = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** The addresses of a route template: `{name}` is one segment, `{name:path}` any rest. */
const addresses = (template: string): RegExp =>
  new RegExp(
    `^${template
      .split(/(\{[^}]*\})/)
      .map((part) => (!part.startsWith('{') ? escaped(part) : part.endsWith(':path}') ? '.+' : '[^/]+'))
      .join('')}$`,
  );

/** The maximum in ms of the endpoint a request `method pathname` calls, by the list of the response times: of several
 *  templates that match, the one with the fewest parameters (`/v1/tasks/rank` before `/v1/tasks/{task}`). An address of
 *  no row throws: every endpoint has one. */
export function maximaOf(
  list: string = read('docs/platform/measurements/response-times.csv'),
): (method: string, pathname: string) => number {
  const [header, ...lines] = list.split('\n');
  if (header !== HEADER) throw new Error('response-times.csv has another header');
  const rows = lines.flatMap((line) => {
    const found = ROW.exec(line);
    if (found === null) return [];
    const [, method = '', template = '', ms = ''] = found;
    return [{ method, matches: addresses(template), free: template.split('{').length, ms: Number(ms) }];
  });
  rows.sort((one, other) => one.free - other.free);
  return (method, pathname) => {
    const row = rows.find((item) => item.method === method && item.matches.test(pathname));
    if (row === undefined) throw new Error(`no row of ${method} ${pathname} in response-times.csv`);
    return row.ms;
  };
}
