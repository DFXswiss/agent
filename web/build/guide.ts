// The guide for AI agents (ADR-056 section 8, ADR-492): its one source is the tool's package data
// `src/agent_platform/guide.md`. The build emits its exact bytes as `agents.md` into the output directory, where the
// hub serves them as `/agents.md`; no copy of the guide is committed under web/ or docs/.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

export const GUIDE_SOURCE = fileURLToPath(new URL('../../src/agent_platform/guide.md', import.meta.url));
export const GUIDE_FILE = 'agents.md';

/** Vite plugin: emits the guide's bytes, read at build time, as `agents.md`. */
export function agentGuide(source: string = GUIDE_SOURCE): Plugin {
  return {
    name: 'agent-platform-guide',
    apply: 'build',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: GUIDE_FILE, source: readFileSync(source) });
    },
  };
}
