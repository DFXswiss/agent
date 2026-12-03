// @vitest-environment jsdom
// The LOCAL BUILD marker (local/badge/badge.js), which only the local server of `npm run local` delivers: it shows the
// marker on the page and reloads the page when the local server reports a new build. The production build never
// contains it (tests/scripts/local-build.test.ts checks the output, and this test the sources of the client).
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WEB_DIR } from '../helpers';

class FakeEventSource {
  static last: FakeEventSource | null = null;
  readonly listeners = new Map<string, () => void>();
  constructor(readonly url: string) {
    FakeEventSource.last = this;
  }
  addEventListener(type: string, listener: () => void) {
    this.listeners.set(type, listener);
  }
}

const sources = (dir: string): string[] =>
  readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? sources(path) : [path];
  });

describe('LOCAL BUILD badge', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
  });

  it('shows the marker and reloads the page after a rebuild', async () => {
    vi.stubGlobal('EventSource', FakeEventSource);
    const badge = await import('../../local/badge/badge.js');
    const shown = document.querySelector('.agent-local-build');
    expect(shown?.textContent).toBe(badge.BADGE_TEXT);
    expect(shown?.getAttribute('role')).toBe('status');
    expect(FakeEventSource.last?.url).toBe('/__local/events');
    // jsdom cannot navigate; the page's own listener is the one that calls location.reload()
    const virtualConsole = vi.spyOn(console, 'error').mockImplementation(() => {});
    FakeEventSource.last?.listeners.get('rebuilt')?.();
    virtualConsole.mockRestore();

    const reload = vi.fn();
    const source = new FakeEventSource('/x');
    badge.reloadOnRebuild(source, reload);
    expect(reload).not.toHaveBeenCalled();
    source.listeners.get('rebuilt')?.();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(badge.mountBadge(document).parentElement).toBe(document.body);
  });

  it('is part of no client source: index.html and src/ never name it', () => {
    for (const path of [join(WEB_DIR, 'index.html'), ...sources(join(WEB_DIR, 'src'))]) {
      const text = readFileSync(path, 'utf8');
      expect(text, path).not.toContain('__local');
      expect(text, path).not.toContain('agent-local-build');
    }
  });
});
