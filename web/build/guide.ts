// The guide for AI agents (ADR-056 section 8, ADR-492): its one source is the tool's package data
// `src/agent_platform/guide.md`. The build writes its exact bytes as `agents.md` into the output directory, where the
// hub serves them as `/agents.md`. Vite copies public/ (the files of the installable web app) before the bundle is
// written; this plugin writes the guide after that, so the former copy in public/ never reaches the output, and
// before the build manifest (an `order: 'post'` hook), which therefore lists the guide's bytes.
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

export const GUIDE_SOURCE = fileURLToPath(new URL('../../src/agent_platform/guide.md', import.meta.url));
export const GUIDE_FILE = 'agents.md';

/** Vite plugin: writes the guide's bytes, read at build time, as `agents.md` into the output directory. */
export function agentGuide(source: string = GUIDE_SOURCE): Plugin {
  return {
    name: 'agent-platform-guide',
    apply: 'build',
    writeBundle: {
      sequential: true,
      handler(options) {
        writeFileSync(join(options.dir!, GUIDE_FILE), readFileSync(source));
      },
    },
  };
}
