// The guide for AI agents (ADR-056 section 8, ADR-492): the build emits the bytes of its one source,
// src/agent_platform/guide.md, as `agents.md` into the output directory, where the hub serves it as `/agents.md`.
// Nothing under web/ is a copy of the guide: Vite copies no public/ directory.
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import type { Plugin, UserConfig } from 'vite';
import { describe, expect, it, vi } from 'vitest';
import { agentGuide, GUIDE_FILE, GUIDE_SOURCE } from '../../build/guide.ts';
import { WEB_DIR } from '../helpers';

type Emit = (file: { type: string; fileName: string; source: Uint8Array }) => string;

/** The files the plugin's generateBundle hook emits. */
function emitted(plugin: Plugin): { fileName: string; source: Uint8Array }[] {
  const emitFile = vi.fn<Emit>(() => 'ref');
  (plugin.generateBundle as (this: { emitFile: Emit }) => void).call({ emitFile });
  return emitFile.mock.calls.map(([file]) => ({ fileName: file.fileName, source: file.source }));
}

describe('agents.md', () => {
  it('has its one source in the tool package', () => {
    expect(GUIDE_SOURCE).toBe(resolve(WEB_DIR, '..', 'src', 'agent_platform', 'guide.md'));
    expect(GUIDE_FILE).toBe('agents.md');
  });

  it('is emitted as the exact bytes of src/agent_platform/guide.md, read at build time', () => {
    const plugin = agentGuide();
    expect(plugin.name).toBe('agent-platform-guide');
    expect(plugin.apply).toBe('build');
    const [file, ...rest] = emitted(plugin);
    expect(rest).toEqual([]);
    expect(file!.fileName).toBe('agents.md');
    expect(Buffer.from(file!.source).equals(readFileSync(GUIDE_SOURCE))).toBe(true);

    // a changed source is what the next build emits: nothing is cached or committed in between
    const source = join(mkdtempSync(join(tmpdir(), 'guide-')), 'guide.md');
    writeFileSync(source, '# Guide\n\nfirst\n');
    const fromTemp = agentGuide(source);
    expect(Buffer.from(emitted(fromTemp)[0]!.source).toString('utf8')).toBe('# Guide\n\nfirst\n');
    writeFileSync(source, '# Guide\n\nsecond ä\n');
    expect(Buffer.from(emitted(fromTemp)[0]!.source).toString('utf8')).toBe('# Guide\n\nsecond ä\n');
  });

  it('comes from the plugin of the build configuration, and Vite copies no public/ directory', async () => {
    const { default: config } = await import('../../vite.config.ts');
    const resolved = (config as (env: object) => UserConfig)({ command: 'build', mode: 'production' });
    expect(resolved.publicDir).toBe(false);
    const flat = (items: readonly unknown[]): unknown[] =>
      items.flatMap((item) => (Array.isArray(item) ? flat(item) : [item]));
    const names = (flat(resolved.plugins ?? []) as Plugin[]).map((plugin) => plugin.name);
    expect(names.filter((name) => name === 'agent-platform-guide')).toHaveLength(1);
  });
});
