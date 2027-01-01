// The maximum response times the volume gate judges by, read from their one place each (owner's rule of 2026-12-30): the
// default from `scripts/list_entries.py` (`DEFAULT_MAX_MS`), the maximum of an endpoint from its row in
// `docs/platform/measurements/response-times.csv` and the maximum of a page from its row in `page-times.csv` beside it
// (`max_ms`). No number of them stands in the web tests. Only the gate reads these files (`gateMaxima`): the light checks
// of the web client run for no change of them (ADR-2546), so a light test hands its own text to the functions here, and
// `tests/platform/test_page_times.py` checks the files themselves against what this one expects.
import { readFileSync } from 'node:fs';

/** The maximum in ms the text of `scripts/list_entries.py` names. */
export function defaultMaxMs(source: string): number {
  const found = /^DEFAULT_MAX_MS = ([0-9.]+)$/m.exec(source);
  if (found === null) throw new Error('scripts/list_entries.py names no DEFAULT_MAX_MS');
  return Number(found[1]);
}

const HEADER = 'endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason';
const ROW = /^([^,"]+),[^,]*,[^,]*,[^,]*,([0-9.]+),/;

/** The maximum in ms of each row of the list `file` with the text `list`, by the row's name. */
function maximaIn(list: string, file: string): Map<string, number> {
  const [header, ...lines] = list.split('\n');
  if (header !== HEADER) throw new Error(`${file} has another header`);
  const maxima = new Map<string, number>();
  for (const line of lines) {
    const [, name, ms] = ROW.exec(line) ?? [];
    if (name !== undefined) maxima.set(name, Number(ms));
  }
  return maxima;
}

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
export function maximaOf(list: string): (method: string, pathname: string) => number {
  const rows = [...maximaIn(list, 'response-times.csv')].map(([name, ms]) => {
    const [method = '', template = ''] = name.split(' ');
    return { method, matches: addresses(template), free: template.split('{').length, ms };
  });
  rows.sort((one, other) => one.free - other.free);
  return (method, pathname) => {
    const row = rows.find((item) => item.method === method && item.matches.test(pathname));
    if (row === undefined) throw new Error(`no row of ${method} ${pathname} in response-times.csv`);
    return row.ms;
  };
}

/** The maximum in ms of the in-app visit of a page in a project of the volume gate, by its row `<project> <page> visit`
 *  in the list of the page times; `otherwise` for a page that has no row yet (`scripts/page_times.py --pages` gives it
 *  one). */
export function pageMaximaOf(list: string, otherwise: number): (project: string, page: string) => number {
  const maxima = maximaIn(list, 'page-times.csv');
  return (project, page) => maxima.get(`${project} ${page} visit`) ?? otherwise;
}

/** The maxima of the repository, read from their files: for the volume gate alone, never for a light test. */
export function gateMaxima(): { page: ReturnType<typeof pageMaximaOf>; endpoint: ReturnType<typeof maximaOf> } {
  const read = (path: string): string => readFileSync(new URL(path, import.meta.url), 'utf8');
  return {
    page: pageMaximaOf(
      read('../../../docs/platform/measurements/page-times.csv'),
      defaultMaxMs(read('../../../scripts/list_entries.py')),
    ),
    endpoint: maximaOf(read('../../../docs/platform/measurements/response-times.csv')),
  };
}
