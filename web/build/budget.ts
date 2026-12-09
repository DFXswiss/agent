// Performance budget (06-web.md section 12.2): the JavaScript a first visit loads before any lazy chunk – the entry
// scripts of index.html (`<script src>`, `<link rel="modulepreload">`) and every module they import statically,
// followed transitively – after gzip (level 6, what servers and proxies use by default). Lazily loaded chunks
// (`import("…")`: screens, charts, Markdown) do not count.
import { readFileSync } from 'node:fs';
import { dirname, join, posix } from 'node:path';
import { gzipSync } from 'node:zlib';
import { parseAttributes } from './sri.ts';

/**
 * The guard of the build: the measured first load (199.3 KiB gzip, HOT-16) plus 10 %, raised to 220 KiB by KOR-57 (the
 * agent rules every client verifies at sign-in) and to 221 KiB by KOR-48 (the error texts and the navigation entry of the
 * pull-request view) and to 224 KiB by KOR-56 (the support rules every client verifies and the support parts of the
 * background jobs) and to 225 KiB by KOR-74 (the settings entry "Mailboxes" and the mailbox fields of the credential
 * reader; the section's view, core module and texts load on demand) and by 180 bytes to 230 580 bytes by E-69 (ADR-819:
 * the error texts of the waiting reason `load_unknown` in both languages, which stay in the first load with the catalogs,
 * HOT-16 point 8; measured 230 433 bytes before and 230 613 bytes with them; the device card's load figure and its other
 * texts load with the device screen); the texts of the orchestrator dialog (KOR-57) stay within it, well below the 300 KiB ceiling of
 * section 12.2, so every package sees growth of the first load in its own gates. Raise it only with a reason there.
 */
export const INITIAL_JS_BUDGET = 225 * 1024 + 180;

const TAG_RE = /<(script|link)\b([^>]*)>/gi;
// `import … from "x"`, `import "x"` and `export … from "x"` (also right after a comment) – never `import("x")`
const STATIC_IMPORT_RE = /(?:^|[;\n}/])\s*(?:import|export)\s*(?:[\w${},*\s]+?\s*from\s*)?["']([^"']+)["']/g;

/** URLs of the scripts index.html loads at start (entry scripts and module preloads). */
export function entryScripts(html: string): string[] {
  const urls: string[] = [];
  for (const match of html.matchAll(TAG_RE)) {
    const tag = match[1]!.toLowerCase();
    const attributes = parseAttributes(match[2]!);
    if (tag === 'script' && attributes.has('src')) urls.push(attributes.get('src')!);
    if (tag === 'link' && attributes.get('rel') === 'modulepreload') urls.push(attributes.get('href')!);
  }
  return urls;
}

/** Relative static imports of a module's code (absolute or bare specifiers are not files of the build). */
export function staticImports(code: string): string[] {
  return [...code.matchAll(STATIC_IMPORT_RE)].map((match) => match[1]!).filter((spec) => spec.startsWith('.'));
}

export interface InitialScript {
  readonly path: string;
  readonly bytes: number;
  readonly gzip: number;
}

/** Every script of the first load of the build in `dir`, with its size and gzip size. */
export function initialScripts(dir: string): InitialScript[] {
  const seen = new Map<string, InitialScript>();
  const pending = entryScripts(readFileSync(join(dir, 'index.html'), 'utf8')).map((url) => url.replace(/^\//, ''));
  while (pending.length > 0) {
    const path = posix.normalize(pending.pop()!);
    if (seen.has(path)) continue;
    const code = readFileSync(join(dir, path));
    seen.set(path, { path, bytes: code.length, gzip: gzipSync(code, { level: 6 }).length });
    for (const spec of staticImports(code.toString('utf8'))) pending.push(posix.join(dirname(path), spec));
  }
  return [...seen.values()].sort((a, b) => (a.path < b.path ? -1 : 1));
}

const kib = (bytes: number): string => (bytes / 1024).toFixed(1);

/** Problems of the build in `dir` with the budget (none if the initial JS fits). The budget is no whole number of KiB,
 *  so the problem also names by how many bytes the first load is over it. */
export function budgetProblems(dir: string, budget = INITIAL_JS_BUDGET): string[] {
  const scripts = initialScripts(dir);
  const total = scripts.reduce((sum, script) => sum + script.gzip, 0);
  if (total <= budget) return [];
  const list = scripts.map((script) => `${script.path} ${kib(script.gzip)} KiB`).join(', ');
  return [`initial JS ${kib(total)} KiB gzip exceeds ${kib(budget)} KiB by ${total - budget} B (${list})`];
}
