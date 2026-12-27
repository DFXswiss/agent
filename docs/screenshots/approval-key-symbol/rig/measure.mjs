// node measure.mjs [out]: the button and the i symbol of a separate approval key, and which of both a tap on the button hits
import { chromium } from 'playwright-core';
const out = process.argv[2];
const click = (id) => (p) => p.getByTestId(id).first().click();
const SCENES = {
  'deploy-no-key': null,
  'release-keys': click('release.keys.open'),
  'release-keys-further': async (p) => { await click('release.keys.open')(p); await click('release.keys.further')(p); },
};
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
for (const [scene, before] of Object.entries(SCENES)) for (const [w, h] of [[360, 780], [390, 844], [820, 1180], [1440, 900]]) for (const theme of ['light', 'dark']) {
  const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme, locale: 'de-CH', timezoneId: 'Europe/Zurich' });
  p.on('pageerror', (e) => console.log('ERR', e.message.slice(0, 200)));
  await p.goto(`http://127.0.0.1:5199/?scene=${scene}&theme=${theme}`);
  await p.waitForFunction(() => document.documentElement.dataset.ready, null, { timeout: 90000 });
  await before?.(p);
  const button = p.getByTestId('release.keys.create');
  await button.waitFor(); await button.scrollIntoViewIfNeeded(); await p.waitForTimeout(500);
  const m = await button.evaluate((el) => {
    const r = el.getBoundingClientRect(), i = document.querySelector('[data-testid="release.keys.create.info"]').getBoundingClientRect();
    let other = 0, all = 0;
    for (let x = r.left + 2; x < r.right - 1; x += 2) for (let y = r.top + 2; y < r.bottom - 1; y += 2) { all++; if (!el.contains(document.elementFromPoint(x, y))) other++; }
    const f = (q) => [q.left, q.top, q.width, q.height].map((v) => Math.round(v * 10) / 10).join(' ');
    return { button: f(r), symbol: f(i), overlapY: Math.round(Math.min(r.bottom, i.bottom) - Math.max(r.top, i.top)), overlapX: Math.round(Math.min(r.right, i.right) - Math.max(r.left, i.left)), lost: `${other}/${all}`, sideways: document.documentElement.scrollWidth > innerWidth };
  });
  console.log(scene, w, theme, JSON.stringify(m));
  if (out && w !== 360) await p.screenshot({ path: `${out}/${scene}-${w}-${theme}.png` });
  await p.close();
}
await b.close(); console.log('DONE');
