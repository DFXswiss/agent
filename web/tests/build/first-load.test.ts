// The first load (06-web.md section 12.2) carries nothing that only a signed-in page shows: the sidebar, the bottom
// bar, the category navigation, the remote-agent banner, the header items with the bell and the account menu, and the
// texts of the notifications, the start page and the step confirmations load with the first signed-in screen, in the
// chunk of the screens. The `start` chunk is every module of `src/` the entry reaches by static imports (re-exports
// and eager `import.meta.glob` included, `build/chunks.ts`); this test walks that graph on the sources, so a static
// import that pulls one of these parts back into the first load fails here, not only in the release suites' time to
// interactive (`e2e/performance.spec.ts`).
import { existsSync, globSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, matchesGlob, relative, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { WEB_DIR } from '../helpers';

const SRC = join(WEB_DIR, 'src');
const EXTENSIONS = ['', '.ts', '.tsx', '/index.ts', '/index.tsx'];

// `import … from 'x'`, `import 'x'`, `export … from 'x'`; `import type` and `export type` are left out (an import of
// inline `type` names only is counted: the safe side, a superset of what the bundler keeps)
const STATIC_RE = /^\s*(?:import|export)\s+(?:(type\s)?[^'";]*?\s+from\s+)?['"]([^'"]+)['"]/gm;
const GLOB_RE = /import\.meta\.glob(?:<[^>]*>)?\(\s*(\[[^\]]*\]|'[^']*'|"[^"]*")\s*(?:,\s*\{([^}]*)\})?\s*\)/g;
const STRING_RE = /['"]([^'"]+)['"]/g;

/** The module file of `spec` imported by `from`; null for an asset (styles, images, fonts). */
function resolveModule(from: string, spec: string): string | null {
  const base = resolve(dirname(from), spec.split('?')[0]!);
  for (const extension of EXTENSIONS) {
    const path = base + extension;
    if (existsSync(path) && statSync(path).isFile()) return /\.(tsx?|json)$/.test(path) ? path : null;
  }
  throw new Error(`${relative(WEB_DIR, from)}: cannot resolve ${spec}`);
}

/** The modules of an eager `import.meta.glob` of `file` (patterns relative to it, `!` excludes). */
function globModules(file: string, patterns: readonly string[]): string[] {
  const dir = dirname(file);
  const include = patterns.filter((pattern) => !pattern.startsWith('!'));
  const exclude = patterns.filter((pattern) => pattern.startsWith('!')).map((pattern) => pattern.slice(1));
  return include
    .flatMap((pattern) => globSync(pattern, { cwd: dir }))
    .filter((path) => !exclude.some((pattern) => matchesGlob(path, pattern)))
    .map((path) => resolve(dir, path));
}

/** Every module of `src/` the entry `src/main.tsx` reaches statically, relative to web/. */
function firstLoadModules(): Set<string> {
  const seen = new Set<string>();
  const pending = [join(SRC, 'main.tsx')];
  while (pending.length > 0) {
    const file = pending.pop()!;
    if (seen.has(file)) continue;
    seen.add(file);
    if (!/\.tsx?$/.test(file)) continue;
    // comments stay: an import is matched at the start of a line, and a glob such as `./screens/*/routes.tsx` holds `/*`
    const code = readFileSync(file, 'utf8');
    for (const match of code.matchAll(STATIC_RE)) {
      const [, typeOnly, spec] = match;
      if (typeOnly !== undefined || !spec!.startsWith('.')) continue;
      const target = resolveModule(file, spec!);
      if (target !== null) pending.push(target);
    }
    for (const match of code.matchAll(GLOB_RE)) {
      if (!/\beager\s*:\s*true\b/.test(match[2] ?? '')) continue;
      const patterns = [...match[1]!.matchAll(STRING_RE)].map((pattern) => pattern[1]!);
      pending.push(...globModules(file, patterns));
    }
  }
  return new Set([...seen].filter((file) => file.startsWith(SRC)).map((file) => relative(WEB_DIR, file)));
}

/** The parts only a signed-in page shows, each loaded with the first signed-in screen. */
const SIGNED_IN_ONLY = [
  'src/ui/shell/Nav.tsx',
  'src/ui/responsive/BottomNav.tsx',
  'src/ui/shell/CategoryNav.tsx',
  'src/ui/shell/RemoteAgentBanner.tsx',
  'src/ui/shell/FollowUps.tsx',
  'src/core/i18n/lazy/followups.en.json',
  'src/ui/shell/HeaderSignedIn.tsx',
  'src/ui/shell/AccountMenu.tsx',
  'src/ui/registries/header-items.ts',
  'src/ui/shell/header/bell.tsx',
  'src/ui/shell/header/billing.tsx',
  'src/ui/shell/header/credentials.tsx',
  'src/ui/shell/header/org-switcher.tsx',
  'src/ui/shell/header/work.tsx',
  'src/ui/shell/bell/Bell.tsx',
  'src/core/i18n/lazy/notifications.ts',
  'src/core/i18n/lazy/notifications.en.json',
  'src/core/i18n/lazy/home.ts',
  'src/core/i18n/lazy/home.en.json',
  'src/core/i18n/lazy/confirmations.ts',
  'src/core/i18n/lazy/confirmations.en.json',
];

describe('the first load', () => {
  const modules = firstLoadModules();

  it('is the graph the bundler puts into the start chunk', () => {
    // the walk reaches the shell, the eagerly globbed registries and the eager catalogs
    expect(modules).toContain('src/ui/shell/Header.tsx');
    expect(modules).toContain('src/ui/shell/layout.tsx');
    expect(modules).toContain('src/core/i18n/index.ts');
    expect(modules).toContain('src/core/i18n/catalog/shell.en.json');
    expect(modules).toContain('src/core/store/slices/notifications.ts');
    // and leaves out what is loaded with `import()` (the screens) and imports of types only
    expect(modules).not.toContain('src/ui/screens/notifications/NotificationsScreen.tsx');
  });

  it.each(SIGNED_IN_ONLY)('leaves out %s, which loads with the first signed-in screen', (path) => {
    expect(existsSync(join(WEB_DIR, path))).toBe(true);
    expect(modules).not.toContain(path);
  });

  it('carries no eager catalog of the notifications, the start page or the step confirmations', () => {
    for (const area of ['notifications', 'home', 'confirmations']) {
      expect([...modules].filter((path) => path.startsWith(`src/core/i18n/catalog/${area}.`))).toEqual([]);
    }
  });
});
