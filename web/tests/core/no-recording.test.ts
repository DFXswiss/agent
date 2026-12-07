// KONZEPT E-46: the platform stores and transmits text only – the web client never again subscribes to, stores or
// renders a terminal recording. This test fails when any of it comes back: the `terminal=` parameter of the stream or
// its `terminal` frame, the event kind `session.terminal` in the kind matrix, a size limit of its own, the view type of
// the former session tab, the recorded terminal's view, its store slice and texts, or a recording format. The live
// terminal of "Open in browser" (KONZEPT E-56 change of 2026-12-04, ADR-647) is no recording - E-46 as clarified
// 2026-12-04 allows the live transmission of terminal text that is stored nowhere -, so this test also holds that its
// parts keep nothing: no store slice, no storage, and xterm.js only for its screen.
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import { CHAT_KINDS, HIDDEN_KINDS } from '../../src/core/chat/timeline';
import * as eventFormat from '../../src/core/crypto/event';
import { KIND_RULES, matrix, SIZE_LIMITS } from '../../src/core/log/events';
import { VIEW_NAMES } from '../../src/core/monitoring/views';
import { Cursors } from '../../src/core/net/cursors';
import { LiveChannel, type StoredEvent } from '../../src/core/net/sse';
import { BULK_KINDS, OTHER_KINDS } from '../../src/core/store/focus';
import { createStore } from '../../src/core/store';
import { WEB_DIR } from '../helpers';
import { FakeLiveClient, ManualTimers, settle } from './net/stream';

const ORG = '01930000-0000-7000-8000-0000000000aa';
const SCOPE = '01930000-0000-7000-8000-0000000000b1';

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [relative(WEB_DIR, path)];
  });
}

describe('no terminal recording in the web client (KONZEPT E-46)', () => {
  it('never asks the stream for a terminal and never reads a terminal frame as an event', async () => {
    const client = new FakeLiveClient();
    const timers = new ManualTimers();
    const delivered: StoredEvent[] = [];
    const frames: string[] = [];
    // even a caller that still passes the former option gets no `terminal=` parameter
    const channel = new LiveChannel({
      client,
      org: ORG,
      cursors: new Cursors({ [SCOPE]: 1 }),
      timers,
      now: () => timers.now,
      browsers: ['b'],
      monitoring: true,
      ...({ terminals: ['s1'] } as object),
      handlers: {
        events: (_scope, items) => {
          delivered.push(...items);
        },
        frame: (type) => {
          frames.push(type);
        },
        state: () => undefined,
      },
    });
    expect('setTerminals' in channel).toBe(false);
    expect('terminals' in channel).toBe(false);
    channel.start();
    await settle();
    const url = new URL(client.last.target, 'https://hub.example');
    expect([...url.searchParams.keys()]).not.toContain('terminal');
    expect(client.last.target).not.toMatch(/terminal/);
    client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    client.last.frame('terminal', { scope_id: SCOPE, scope_seq: 2, event: { header: {} } });
    await settle();
    expect(delivered).toEqual([]);
    expect(frames).toEqual(['hello', 'terminal']);
  });

  it('knows no event kind session.terminal and one size limit for every kind', () => {
    expect(KIND_RULES.map((rule) => rule.kind)).not.toContain('session.terminal');
    expect(JSON.stringify(matrix())).not.toContain('terminal');
    expect(SIZE_LIMITS).toEqual({ default_ct_bytes: eventFormat.MAX_CT_BYTES });
    expect(Object.keys(eventFormat).filter((name) => /TERMINAL/i.test(name))).toEqual([]);
    expect([...BULK_KINDS, ...OTHER_KINDS, ...CHAT_KINDS, ...HIDDEN_KINDS]).not.toContain('session.terminal');
  });

  it('has no view, view type, store slice or texts of a terminal recording', () => {
    expect(VIEW_NAMES).not.toContain('session.terminal');
    expect(Object.keys(createStore().getState())).not.toContain('terminal');
    const recording = [
      'src/core/store/slices/terminal.ts',
      'src/core/terminal/chunks.ts',
      'src/core/terminal/entries.ts',
      'src/core/terminal/replay.ts',
      'src/core/terminal/screen.ts',
      'src/core/terminal/watch.ts',
      'src/ui/terminal/TerminalView.tsx',
    ];
    for (const gone of recording) expect(existsSync(join(WEB_DIR, gone)), gone).toBe(false);
    // the texts of the live terminal (below) name no recording, history or playback
    const texts = files(join(WEB_DIR, 'src')).filter((path) => /lazy\/terminal\.(de|en)\.json$/.test(path));
    expect(texts).toHaveLength(2);
    for (const path of texts) {
      expect(readFileSync(join(WEB_DIR, path), 'utf8'), path).not.toMatch(
        /record|replay|playback|history|aufzeichn|verlauf/i,
      );
    }
  });

  it('keeps nothing of the live terminal of "Open in browser" (ADR-647): its parts touch no store and no storage', () => {
    // the live transmission of terminal text that is stored nowhere is allowed (E-46 as clarified 2026-12-04); what the
    // session's terminal sends exists in the tunnel's records and in the screen's memory only
    const live = ['src/core/terminal', 'src/core/ssh', 'src/ui/terminal'].flatMap((dir) => files(join(WEB_DIR, dir)));
    expect(live.sort()).toEqual([
      'src/core/ssh/client.ts',
      'src/core/ssh/key.ts',
      'src/core/ssh/packets.ts',
      'src/core/ssh/wire.ts',
      'src/core/terminal/attach.ts',
      'src/core/terminal/tunnel.ts',
      'src/ui/terminal/BrowserTerminal.tsx',
      'src/ui/terminal/session.ts',
      'src/ui/terminal/xterm.ts',
    ]);
    const keeping =
      /indexedDB|localStorage|sessionStorage|\/persist\/|store\/slices|putEvents|caches\.|asciicast|new Blob/;
    for (const path of live) expect(readFileSync(join(WEB_DIR, path), 'utf8'), path).not.toMatch(keeping);
  });

  it('depends on xterm.js for that screen only, and on no recording format', () => {
    const pkg = JSON.parse(readFileSync(join(WEB_DIR, 'package.json'), 'utf8')) as Record<string, unknown>;
    const deps = Object.keys({
      ...(pkg.dependencies as object),
      ...(pkg.devDependencies as object),
    });
    expect(deps.filter((name) => /xterm|asciinema|asciicast/i.test(name))).toEqual([
      '@xterm/addon-canvas',
      '@xterm/addon-fit',
      '@xterm/addon-webgl',
      '@xterm/xterm',
    ]);
    const lock = readFileSync(join(WEB_DIR, 'package-lock.json'), 'utf8');
    expect(lock).not.toMatch(/asciinema|asciicast/i);
    const sources = files(join(WEB_DIR, 'src')).filter((path) => /\.(ts|tsx|css)$/.test(path));
    const read = (path: string): string => readFileSync(join(WEB_DIR, path), 'utf8');
    expect(sources.filter((path) => /from '@xterm\/|import '@xterm\//.test(read(path)))).toEqual([
      'src/ui/terminal/xterm.ts',
    ]);
    expect(sources.filter((path) => /asciicast|asciinema/i.test(read(path)))).toEqual([]);
  });
});
