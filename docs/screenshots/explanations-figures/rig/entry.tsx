// ?file=<tests/ui file>&test=<start of its name>&n=<which opened symbol stops it>|wait=<which waiting step stops it>
// &path=<other address>&theme=dark
import '@web/index.css';
import { configure } from '@testing-library/react';
import { LOCALES, loadErrorTexts } from '@web/core/i18n';
import { preloadScreens } from '@web/ui/lazy/screen';
import { steps } from 'vitest';

const q = new URLSearchParams(location.search);
const w = window as unknown as Record<string, unknown>;
w.__path = q.get('path') ?? undefined;
if (q.get('theme') === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
// the tests put a double of jsdom's missing `matchMedia` here; the pictures keep the browser's own
const media = window.matchMedia.bind(window);
Object.defineProperty(window, 'matchMedia', { get: () => media, set: () => undefined, configurable: true });
new MutationObserver(() => {
  const root = document.querySelector<HTMLElement>('body > div');
  if (root && !root.className) root.className = 'mx-auto max-w-screen-xl';
}).observe(document.body, { childList: true });

let waits = 0;
const last = q.has('wait') ? Number(q.get('wait')) : -1;
configure({
  asyncUtilTimeout: 8000,
  asyncWrapper: async (step) => {
    const result = await step();
    await new Promise((done) => setTimeout(done, 200));
    if (waits++ === last) throw new Error('STOP');
    return result;
  },
});
const files = import.meta.glob('@tests/ui/**/*.test.tsx');
const stop = (state: string) => {
  (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = false;
  w.state = state;
};
(async () => {
  await Promise.all([preloadScreens(), ...LOCALES.map((locale) => loadErrorTexts(locale))]);
  const key = Object.keys(files).find((name) => name.endsWith(`/tests/ui/${q.get('file')}.test.tsx`))!;
  await files[key]!();
  const step = steps.all.find((one: { name: string }) => one.name.startsWith(q.get('test')!))!;
  for (const before of [...steps.before, ...steps.each]) await before();
  await step.run();
  stop('end');
})().catch((error: Error) => stop(error.message === 'STOP' ? 'stopped' : `failed: ${error.message.slice(0, 300)} ${(error.stack ?? '').split('\n').filter((l) => l.includes('.test.tsx')).slice(0, 2).join(' ')}`));
