// node shots2.mjs [scene,...]: the pages of the second round at 390, 820 and 1440, light and dark, closed and open
import { chromium } from 'playwright-core';
const SIZES = [[390, 844], [820, 1180], [1440, 900]];
const click = (id) => (p) => p.getByTestId(id).first().click();
const SCENES = {
  'pull-list': { info: 'glance.pulls.page.info' },
  'task-ci': {},
  capture: { info: 'tickets.capture.handling.info' },
  home: { info: 'analysis.info' },
  'release-keys': { info: 'release.keys.create.info', before: click('release.keys.open') },
  'release-keys-ready': { info: 'release.keys.details.info', before: async (p) => { await click('release.keys.open')(p); await click('release.keys.details.toggle')(p); } },
  'release-keys-further': { info: 'release.keys.create.info', before: async (p) => { await click('release.keys.open')(p); await click('release.keys.further')(p); } },
  'deploy-no-key': { info: 'release.keys.create.info' },
  deploy: { info: 'deploy.count.info' },
  // its list draws only the rows of the window, so the page is pictured as large as the window, at the symbol
  'deploy-all-keys': { info: 'deploy.count.info', before: (p) => p.getByTestId('deploy.count.info').first().evaluate((e) => e.scrollIntoView({ block: 'start' })) },
  'session-measured': { info: 'workvm.panel.info' },
  'session-none': { info: 'workvm.panel.info' },
};
const only = process.argv[2] && process.argv[2] !== 'all' ? process.argv[2].split(',') : null;
const sizes = process.argv[3] ? SIZES.filter(([w]) => process.argv[3].split(',').includes(String(w))) : SIZES;
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
const wide = (p) => p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
for (const [scene, s] of Object.entries(SCENES)) {
  if (only && !only.includes(scene)) continue;
  for (const [w, h] of sizes) for (const theme of ['light', 'dark']) {
    const name = `${scene}-${w}-${theme}`;
    const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme, locale: 'de-CH', timezoneId: 'Europe/Zurich' });
    p.on('pageerror', (e) => console.log(name, 'ERR', e.message.slice(0, 200)));
    try {
      await p.goto(`http://127.0.0.1:5199/?scene=${scene}&theme=${theme}`);
      await p.waitForFunction(() => document.documentElement.dataset.ready, null, { timeout: 60000 });
      await p.waitForTimeout(900);
      await s.before?.(p);
      if (s.info) await p.getByTestId(s.info).first().waitFor({ timeout: 10000 });
      await p.waitForTimeout(300);
      await p.screenshot({ path: `out/${name}-closed.png`, fullPage: !s.before });
      let line = (await wide(p)) ? 'closed SCROLLS SIDEWAYS' : 'closed ok';
      if (s.info) {
        const info = p.getByTestId(s.info).first();
        await info.scrollIntoViewIfNeeded();
        await info.click();
        await p.getByTestId(`${s.info}.text`).waitFor();
        await p.waitForTimeout(300);
        line += (await wide(p)) ? ', open SCROLLS SIDEWAYS' : ', open ok';
        await p.screenshot({ path: `out/${name}-open.png` });
        await p.keyboard.press('Escape');
        await p.waitForTimeout(100);
        line += (await p.getByTestId(`${s.info}.text`).count()) === 0 && (await info.isVisible()) ? ', escape closes it alone' : ', ESCAPE WRONG';
      }
      console.log(name, line);
    } catch (e) { console.log(name, 'FAIL', e.message.slice(0, 400)); await p.screenshot({ path: `out/${name}-fail.png` }).catch(() => 0); }
    await p.close();
  }
}
await b.close();
console.log('DONE');
