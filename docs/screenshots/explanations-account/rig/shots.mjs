// node shots.mjs [scene,...]: every scene at three sizes, light and dark: closed, and once open per symbol
import { chromium } from 'playwright-core';
const SIZES = [[390, 844], [820, 1180], [1470, 923]];
const ITEM = '0190f000-0000-7000-8000-0000000000c1', KEY = '0190f000-0000-7000-8000-0000000000c2';
const click = (...ids) => async (p) => { for (const id of ids) await p.getByTestId(id).first().click(); };
const wait = (id) => (p) => p.getByTestId(id).first().waitFor();
const item = (id, action) => async (p) => {
  await p.getByTestId(`vault.actions.${id}.more`).click();
  await p.getByTestId(`vault.actions.${id}.menu`).getByTestId(`vault.item.${action}`).click();
};
const login = async (p) => { await click('openai-login.connect', 'openai-login.start')(p); await p.getByTestId('openai-login.waiting').waitFor(); await p.evaluate(() => window.answer()); await p.getByTestId('openai-login.code').waitFor(); };
const company = async (p) => { await p.waitForFunction(() => document.querySelector('[data-testid="composer.identity"]')?.options.length > 2); await p.getByTestId('composer.identity').selectOption('0190f000-0000-7000-8000-0000000000e3'); };
// the code of the account comes from the keys of the test: the picture shows a placeholder
const code = (p) => p.evaluate(() => { document.querySelector('[data-testid="passkeys.account-code.value"]').textContent = 'TEST-TEST-TEST'; });
// scene: the symbols this change adds or fills (the first is opened in every size and theme, the others once at phone
// and desktop size in light); `before` reaches the state; `url` names another scene of `entry.tsx`; `view` pictures the
// window only (a dialog)
const SCENES = {
  login: { infos: [] },
  'login-no-prf': { infos: [], before: async (p) => { await click('login.submit')(p); await wait('prf-missing.explain')(p); } },
  recover: { infos: [] },
  invite: { infos: ['invite.display-name.info'] },
  'invite-org': { infos: ['invite.display-name.info'] },
  'new-task-private': { infos: ['composer.identity.info'] },
  'new-task-company': { infos: ['composer.identity.info'], before: company },
  'company-accounts': { infos: ['company-github.private.info'] },
  members: { infos: ['members.accounts.info'] },
  'wg-settings': { infos: ['wg-settings.github.info', 'wg-settings.auto-merge.account.info'] },
  'wg-settings-support': { infos: ['support.section.info'] },
  github: { infos: ['github.release.info'] },
  'github-token': { infos: ['github.token.info'], before: click('github.token') },
  'github-accounts': { infos: ['github.accounts.add-panel.signing.info'], before: click('github.accounts.add') },
  billing: { infos: ['billing.market.info'] },
  'model-access': { infos: [] },
  'program-login': { infos: ['openai-login.info'], before: login },
  'org-kas': { infos: ['orgkas.info'] },
  'human-check': { infos: ['claude.verify.info'] },
  mailboxes: { infos: ['mbcard.provider.info'] },
  skills: { infos: ['skills.info'] },
  'account-code': { infos: ['passkeys.account-code.info'], before: code },
  telegram: { infos: ['telegram.accounts.info'] },
  vault: { infos: ['vault.collection.info'] },
  'vault-policy': { url: 'vault', view: true, infos: ['vault.policy.personal'], before: item(ITEM, 'policy') },
  'vault-reveal': { url: 'vault', view: true, infos: ['vault.reveal.info'], before: item(ITEM, 'reveal') },
  'vault-vm': { url: 'vault', view: true, infos: ['vault.vm.info'], before: item(KEY, 'vm') },
  'vault-confirm': { url: 'vault', view: true, infos: ['vault.confirm.info'], before: item(KEY, 'confirm') },
  'new-organization': { view: true, infos: ['org-switcher.create.platform-note'], before: click('org-switcher.current', 'org-switcher.create.open') },
};
const only = process.argv[2]?.split(',');
const quick = process.argv[3] === 'quick';
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
async function open(scene, w, h, theme, s) {
  const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme, locale: 'de-CH' });
  p.setDefaultTimeout(15000);
  p.on('pageerror', (e) => console.log(scene, w, 'ERR', e.message.slice(0, 300)));
  await p.goto(`http://127.0.0.1:5199/?scene=${s.url ?? scene}&theme=${theme}`);
  await p.waitForFunction(() => document.documentElement.dataset.ready, null, { timeout: 60000 });
  await p.waitForTimeout(700);
  await s.before?.(p);
  await p.waitForTimeout(200);
  return p;
}
const wide = (p) => p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
async function symbol(p, name, id, path) {
  const info = p.getByTestId(id).first();
  const count = await p.getByTestId(id).count();
  const label = (await info.getAttribute('aria-label')) ?? (await info.innerText());
  await info.click();
  await p.getByTestId(`${id}.text`).waitFor();
  await p.waitForTimeout(250);
  const side = await wide(p);
  await p.screenshot({ path });
  await p.keyboard.press('Escape');
  await p.waitForTimeout(100);
  const left = await p.getByTestId(`${id}.sheet`).count();
  const still = await info.isVisible();
  console.log(name, id, `"${label}"`, count, left === 0 && still ? 'escape closes it alone' : `ESCAPE: sheet ${left}, symbol visible ${still}`, side ? 'SCROLLS SIDEWAYS' : '');
}
for (const [scene, s] of Object.entries(SCENES)) {
  if (only && only[0] !== 'all' && !only.includes(scene)) continue;
  for (const [w, h] of quick ? SIZES.slice(0, 1) : SIZES) for (const theme of quick ? ['light'] : ['light', 'dark']) {
    const name = `${scene}-${w}-${theme}`;
    let p;
    try {
      p = await open(scene, w, h, theme, s);
      await p.screenshot({ path: `out/${name}-closed.png`, fullPage: !s.view });
      console.log(name, 'closed', (await wide(p)) ? 'SCROLLS SIDEWAYS' : 'ok');
      const extra = theme === 'light' && w !== 820;
      for (const [i, id] of s.infos.entries()) if (i === 0 || extra) await symbol(p, name, id, `out/${name}-open${i === 0 ? '' : `-${id}`}.png`);
    } catch (e) {
      console.log(name, 'FAIL', e.message.slice(0, 300));
      await p?.screenshot({ path: `/tmp/fail-${name}.png` }).catch(() => undefined);
    }
    await p?.close().catch(() => undefined);
  }
}
await b.close();
console.log('DONE');
