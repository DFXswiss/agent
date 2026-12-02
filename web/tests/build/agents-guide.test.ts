// The guide for AI agents (ADR-056 section 8, ADR-492): the build writes the bytes of its one source,
// src/agent_platform/guide.md, as `agents.md` into the output directory, where the hub serves it as `/agents.md`.
// Vite copies public/ (the installable web app) first; the guide is written after that copy and before the build
// manifest, so the former copy in public/ never reaches the output.
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import type { Plugin, UserConfig } from 'vite';
import { describe, expect, it } from 'vitest';
import { agentGuide, GUIDE_FILE, GUIDE_SOURCE } from '../../build/guide.ts';
import { WEB_DIR } from '../helpers';

type WriteBundle = { sequential: boolean; order?: string; handler: (options: { dir?: string }) => void };

/** Runs the plugin's writeBundle hook on `dir` and returns the bytes it left as agents.md. */
function written(plugin: Plugin, dir: string): Buffer {
  (plugin.writeBundle as unknown as WriteBundle).handler({ dir });
  return readFileSync(join(dir, GUIDE_FILE));
}

const flat = (items: readonly unknown[]): unknown[] =>
  items.flatMap((item) => (Array.isArray(item) ? flat(item) : [item]));

describe('agents.md', () => {
  it('has its one source in the tool package', () => {
    expect(GUIDE_SOURCE).toBe(resolve(WEB_DIR, '..', 'src', 'agent_platform', 'guide.md'));
    expect(GUIDE_FILE).toBe('agents.md');
  });

  it('is written as the exact bytes of src/agent_platform/guide.md, over a former copy, read at build time', () => {
    const plugin = agentGuide();
    expect(plugin.name).toBe('agent-platform-guide');
    expect(plugin.apply).toBe('build');
    // sequential and without `order: 'post'`: after Vite's copy of public/, before the manifest's post hook
    const hook = plugin.writeBundle as unknown as WriteBundle;
    expect(hook.sequential).toBe(true);
    expect(hook.order).toBeUndefined();

    const out = mkdtempSync(join(tmpdir(), 'guide-out-'));
    writeFileSync(join(out, GUIDE_FILE), 'a former copy, one line behind\n');
    expect(written(plugin, out).equals(readFileSync(GUIDE_SOURCE))).toBe(true);

    // a changed source is what the next build writes: nothing is cached or committed in between
    const source = join(mkdtempSync(join(tmpdir(), 'guide-')), 'guide.md');
    writeFileSync(source, '# Guide\n\nfirst\n');
    const fromTemp = agentGuide(source);
    expect(written(fromTemp, out).toString('utf8')).toBe('# Guide\n\nfirst\n');
    writeFileSync(source, '# Guide\n\nsecond ä\n');
    expect(written(fromTemp, out).toString('utf8')).toBe('# Guide\n\nsecond ä\n');
    const fresh = join(out, 'fresh');
    mkdirSync(fresh);
    expect(written(fromTemp, fresh).toString('utf8')).toBe('# Guide\n\nsecond ä\n');
  });

  it('comes from the plugin of the build configuration, before the build manifest', async () => {
    const { default: config } = await import('../../vite.config.ts');
    const resolved = (config as (env: object) => UserConfig)({ command: 'build', mode: 'production' });
    const names = (flat(resolved.plugins ?? []) as Plugin[]).map((plugin) => plugin.name);
    expect(names.filter((name) => name === 'agent-platform-guide')).toHaveLength(1);
    expect(names.indexOf('agent-platform-guide')).toBeLessThan(names.indexOf('agent-platform-build-manifest'));
    expect(resolved.publicDir).toBe('public');
  });

  it('is not one of the files of public/, which holds the web app files (and a former copy until removed)', () => {
    const files = readdirSync(join(WEB_DIR, 'public')).filter((name) => name !== GUIDE_FILE);
    expect(files.sort()).toEqual(['icons', 'manifest.webmanifest', 'sw.js']);
  });
});
