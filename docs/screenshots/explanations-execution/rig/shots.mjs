// node shots.mjs [scene,...]: every scene at three sizes, light and dark: closed, and once open per symbol
import { chromium } from 'playwright-core';
const SIZES = [[390, 844], [820, 1180], [1470, 923]];
const click = (id) => (p) => p.getByTestId(id).first().click();
const size = async (p) => { await p.getByTestId('workgroups.item.menu.more').last().click(); await p.getByTestId('workgroups.placement.open').last().click(); await p.getByTestId('workgroups.placement.session-vm-cpus').waitFor(); };
const org = async (p) => { await p.getByTestId('org-switcher.current').click(); await p.getByTestId('org-switcher.create.open').click(); await p.getByTestId('org-switcher.create.session-vm-cpus').waitFor(); };
const done = async (p) => { await p.getByTestId('todos.actions.more').first().click(); await p.getByTestId('todos.done').first().click(); };
// scene: the symbols this change adds or fills (the first is opened in every size and theme, the others once at phone
// and desktop size in light); `before` reaches a dialog; `also` are symbols behind a further step
const SCENES = {
  tasks: { infos: ['analysis.info'], before: click('tasks.analysis.toggle') },
  query: { infos: ['query.info'] },
  'new-task': { infos: ['composer.modes.info', 'composer.handling.info', 'composer.model.info'] },
  task: { infos: ['task.urgency-hold.info', 'task.model.info', 'task.handling.info', 'task.identity.info'], also: { 'todos.done.info': done } },
  'task-company': { infos: ['task.identity.info'] },
  'analysis-task': { infos: ['task.identity.info'] },
  session: { infos: ['workvm.panel.info'] },
  browser: { infos: [] },
  pull: { infos: ['merge.info', 'records.decision.info', 'ci.start.info', 'ci.start.names.info'] },
  release: { infos: ['release.info'], also: { 'release.keys.info': click('release.keys.open') } },
  deploy: { infos: ['deploy.count.info'] },
  'deploy-keys': { infos: ['release.keys.info'] },
  'deploy-all-keys': { infos: ['deploy.count.info'] },
  workgroups: { infos: ['workgroups.placement.session-vm-cpus.info'], before: size },
  'new-organization': { infos: ['org-switcher.create.session-vm-cpus.info'], before: org },
  'wg-settings': { infos: [] },
  'task-handling': { infos: ['task-handling.orchestratorModel.info', 'task-handling.executorModel.info', 'task-handling.sessionModel.info', 'task-handling.defaultHandling.info'] },
  'settings-model': { infos: ['model.access.info', 'model.subagents.info', 'model.fallback.info'] },
  'settings-confirmations': { infos: ['confirmations.info'] },
  offers: { infos: ['offers.calc.info'] },
  conversation: { infos: ['direct.composer.info'] },
  community: { infos: ['community.composer.info'] },
};
const only = process.argv[2]?.split(',');
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
async function open(scene, w, h, theme, before) {
  const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme, locale: 'de-CH' });
  p.on('pageerror', (e) => console.log(scene, w, 'ERR', e.message.slice(0, 200)));
  await p.goto(`http://127.0.0.1:5199/?scene=${scene}&theme=${theme}`);
  await p.waitForFunction(() => document.documentElement.dataset.ready, null, { timeout: 60000 });
  await p.waitForTimeout(700);
  await before?.(p);
  await p.waitForTimeout(200);
  return p;
}
const wide = (p) => p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
async function symbol(p, name, id, path) {
  const info = p.getByTestId(id).first();
  await info.click();
  await p.getByTestId(`${id}.text`).waitFor();
  await p.waitForTimeout(250);
  const side = await wide(p);
  await p.screenshot({ path });
  await p.keyboard.press('Escape');
  await p.waitForTimeout(100);
  const left = await p.getByTestId(`${id}.sheet`).count();
  const still = await info.isVisible();
  console.log(name, id, left === 0 && still ? 'escape closes it alone' : `ESCAPE: sheet ${left}, symbol visible ${still}`, side ? 'SCROLLS SIDEWAYS' : '');
}
for (const [scene, s] of Object.entries(SCENES)) {
  if (only && !only.includes(scene)) continue;
  for (const [w, h] of SIZES) for (const theme of ['light', 'dark']) {
    const name = `${scene}-${w}-${theme}`;
    try {
      const p = await open(scene, w, h, theme, s.before);
      await p.screenshot({ path: `out/${name}-closed.png`, fullPage: !s.before || scene === 'tasks' });
      console.log(name, 'closed', (await wide(p)) ? 'SCROLLS SIDEWAYS' : 'ok');
      const extra = theme === 'light' && w !== 820;
      for (const [i, id] of s.infos.entries()) if (i === 0 || extra) await symbol(p, name, id, `out/${name}-open${i === 0 ? '' : `-${id}`}.png`);
      if (extra) for (const [id, step] of Object.entries(s.also ?? {})) { await step(p); await symbol(p, name, id, `out/${name}-open-${id}.png`); }
      await p.close();
    } catch (e) { console.log(name, 'FAIL', e.message.slice(0, 300)); }
  }
}
await b.close();
console.log('DONE');
