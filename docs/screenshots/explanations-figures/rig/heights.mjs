// node heights.mjs: the height of a page with a new line and without it (criterion C2)
import { chromium } from 'playwright-core';
import { url } from './scenes.mjs';
const P = [
  ['costs', { file: 'costs/overview', test: 'shows real and computed costs as two labeled' }, 'costs.egress-through'],
  ['costs, more people than shown', { file: 'costs/overview', test: 'shows the first three people', wait: 0 }, 'costs.egress-through'],
  ['devices, one retired', { file: 'devices', test: 'names each retired org device' }, 'devices.retired.remove-each'],
];
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
for (const [name, s, line] of P) {
  const p = await b.newPage({ viewport: { width: 390, height: 844 } });
  await p.goto(url(s)); await p.waitForFunction(() => window.state, null, { timeout: 120000 });
  for (const [w, h, max] of [[390, 844, 2532], [1470, 923, 1385]]) {
    // a low window: the page is then as high as its content
    await p.setViewportSize({ width: w, height: 200 }); await p.waitForTimeout(400);
    const r = await p.evaluate((id) => {
      const height = () => document.documentElement.scrollHeight;
      const n = document.querySelector(`[data-testid="${id}"]`);
      const now = height(); if (!n) return { now, before: 'no line' };
      n.style.display = 'none'; const before = height(); n.style.display = '';
      return { now, before, line: n.getBoundingClientRect().height };
    }, line);
    console.log(name, w, JSON.stringify(r), 'max', max);
  }
  await p.close();
}
await b.close();
