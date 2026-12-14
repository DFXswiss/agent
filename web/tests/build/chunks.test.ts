// Chunk groups of the production build (06-web.md sections 10.3 and 12.2, decision HOT-18): a module is assigned by
// its path relative to web/, so the same commit gives the same chunks in any checkout directory – also one below a
// directory named `src`, where a rule on the absolute id put the libraries into the app chunks.
import { describe, expect, it } from 'vitest';
import type { UserConfig } from 'vite';
import { type ChunkGroup, chunkGroups, groupOf } from '../../build/chunks.ts';

const WEBS = ['/home/u/agent/web', '/src/agent/web', '/usr/src/app/web', '/x/node_modules/y/web'];

const at = (web: string, path: string): string => `${web}/${path}`;

describe('chunk groups', () => {
  it.each(WEBS)('assigns modules by their path relative to web/ (checkout %s)', (web) => {
    const group = (path: string) => groupOf(chunkGroups(web), at(web, path));
    expect(group('node_modules/react-dom/client.js')).toBe('framework');
    expect(group('node_modules/react-router-dom/dist/index.js')).toBe('framework');
    expect(group('node_modules/@remix-run/router/dist/router.js')).toBe('framework');
    expect(group('node_modules/x/node_modules/scheduler/index.js')).toBe('framework');
    expect(group('src/main.tsx')).toBe('start');
    expect(group('src/ui/screens/Settings.tsx')).toBe('start');
    expect(group('node_modules/micromark/dev/lib/src/x.js')).toBeUndefined();
    expect(group('node_modules/react-markdown/lib/index.js')).toBeUndefined();
  });

  it('keeps the heavy lazy parts out of the screens chunk', () => {
    const web = '/src/agent/web';
    const screens = chunkGroups(web).find((group) => group.name === 'screens')!;
    expect(screens.test(`${web}/src/ui/screens/Settings.tsx`)).toBe(true);
    expect(screens.test(`${web}/src/ui/task-tabs/chat/Markdown.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/charts/UPlotChart.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/browser/StateCard.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/browser/BrowserTab.tsx`)).toBe(false);
    // the memory and CPU timeline of a job is loaded lazily from its button, which stays a screen part (JOB-TIMELINE)
    expect(screens.test(`${web}/src/ui/screens/monitoring/JobMemoryPanel.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/screens/monitoring/JobMemory.tsx`)).toBe(true);
    // the view of the settings section "Mailboxes" (KOR-74) is loaded lazily from its entry, which stays a screen part
    expect(screens.test(`${web}/src/ui/settings/sections/mailboxes/MailboxesView.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/settings/sections/mailboxes/index.tsx`)).toBe(true);
    // the same for the section "Telegram"
    expect(screens.test(`${web}/src/ui/settings/sections/telegram/TelegramView.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/settings/sections/telegram/index.tsx`)).toBe(true);
    expect(screens.test(`${web}/src/ui/settings/sections/vault/VaultView.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/settings/sections/vault/index.tsx`)).toBe(true);
    // the same for the section "Push notifications"; the push code is loaded lazily by the first load as well
    expect(screens.test(`${web}/src/ui/settings/sections/push/PushView.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/settings/sections/push/index.tsx`)).toBe(true);
    expect(screens.test(`${web}/src/core/push/device.ts`)).toBe(false);
    expect(screens.test(`${web}/src/core/push/open.ts`)).toBe(false);
    expect(screens.test(`${web}/src/core/pushy.ts`)).toBe(true);
    expect(screens.test(`${web}/node_modules/uplot/dist/uPlot.esm.js`)).toBe(false);
    // the public landing page and its texts are a chunk of their own; its route entry stays in the first load
    expect(screens.test(`${web}/src/ui/screens/landing/LandingScreen.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/screens/landing/art.tsx`)).toBe(false);
    expect(screens.test(`${web}/src/ui/screens/landing/routes.tsx`)).toBe(true);
    expect(screens.test(`${web}/src/core/i18n/lazy/landing.ts`)).toBe(false);
    expect(screens.test(`${web}/src/core/i18n/lazy/landing.de.json`)).toBe(false);
    expect(screens.test(`${web}/src/core/i18n/lazy/pulls.ts`)).toBe(true);
  });

  it('gives the VM sizes a chunk of their own, so the landing page that lists them loads no screens', () => {
    const web = '/src/agent/web';
    const groups = chunkGroups(web);
    const sizes = groups.find((group) => group.name === 'sizes')!;
    const screens = groups.find((group) => group.name === 'screens')!;
    expect(sizes.test(`${web}/src/core/vmsize.ts`)).toBe(true);
    expect(sizes.test(`${web}/src/core/vmsizes.ts`)).toBe(false);
    expect(sizes.test(`${web}/src/core/chat/workvm.ts`)).toBe(false);
    // the screens group matches the module as well: the higher priority gives it to the sizes
    expect(sizes.priority).toBeGreaterThan(screens.priority);
  });

  it('only the start group is limited to the first load', () => {
    expect(chunkGroups('/w').map(({ name, tags, priority }) => ({ name, tags, priority }))).toEqual([
      { name: 'framework', tags: undefined, priority: 30 },
      { name: 'start', tags: ['$initial'], priority: 20 },
      { name: 'sizes', tags: undefined, priority: 15 },
      { name: 'screens', tags: undefined, priority: 10 },
    ]);
  });

  it('matches no virtual module of the bundler', () => {
    const groups = chunkGroups('/src/agent/web');
    expect(groupOf(groups, '\0vite/preload-helper.js')).toBeUndefined();
    expect(groupOf(groups, 'src/main.tsx')).toBeUndefined();
  });
});

describe('build configuration', () => {
  it('takes its chunk groups from chunkGroups of web/', async () => {
    const { default: config, WEB_DIR: web } = await import('../../vite.config.ts');
    const resolved = (config as (env: object) => UserConfig)({ command: 'build', mode: 'production' });
    const output = resolved.build?.rolldownOptions?.output as { codeSplitting: { groups: ChunkGroup[] } };
    const groups = output.codeSplitting.groups;
    expect(groups.map((group) => group.name)).toEqual(['framework', 'start', 'sizes', 'screens']);
    expect(groupOf(groups, `${web}node_modules/react/index.js`)).toBe('framework');
    expect(groupOf(groups, '/src/elsewhere/node_modules/react/index.js')).toBeUndefined();
  });
});
