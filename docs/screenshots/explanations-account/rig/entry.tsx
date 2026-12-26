// The scenes of the pictures: each mounts screens of the client on the world of their UI tests (README.md).
import '@web/index.css';
import { act } from '@testing-library/react';
import { preloadScreens } from '@web/ui/lazy/screen';
import { LOCALES, loadErrorTexts } from '@web/core/i18n';
import { setConfig } from '@web/core/store/slices/config';
import { setProfile } from '@web/core/store/slices/me';
import { putEvents } from '@web/core/store/slices/events';
import { setActiveOrg } from '@web/core/store/slices/session';
import { Composer } from '@web/ui/composer/Composer';
import { routes as companyRoutes } from '@web/ui/screens/github-accounts/routes';
import { routes as wgSettingsRoutes } from '@web/ui/screens/wg-settings/routes';
import { BillingSection } from '@web/ui/settings/sections/billing';
import { CredentialsSection } from '@web/ui/settings/sections/credentials';
import { HumanCheck } from '@web/ui/settings/sections/credentials/HumanCheck';
import { ModelSection } from '@web/ui/settings/sections/model';
import { AccountCode } from '@web/ui/settings/sections/passkeys/AccountCode';
import { OrgSwitcher } from '@web/ui/shell/header/org-switcher';
import { MODELS } from '@tests/core/tasks/models-fixtures';
import { taskWorld } from '@tests/core/tasks/world';
import { BILLING } from '@tests/core/billing/world';
import { credWorld, seed } from '@tests/core/credentials/world';
import { kasWorld, seedOrgKas } from '@tests/core/credentials/org-kas-hub';
import { account, botBody } from '@tests/core/credentials/telegram-hub';
import { A, providerBody } from '@tests/core/credentials/mail-hub';
import { company, COMPANY, own, OWN, sealed } from '@tests/core/github/identity-hub';
import { ITEM, ITEM2, TASK as VAULT_TASK } from '@tests/core/vault/vault-hub';
import { admitWorld } from '@tests/core/org/admit-world';
import { mount } from '@tests/ui/chat-world';
import { mount as orgMount, names } from '@tests/ui/org-world';

const query = new URLSearchParams(location.search);
const scene = query.get('scene')!;
if (query.get('theme') === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
const fx = async (load: () => Promise<any>) => (await load()).fixtures;
const on = (t: any, features: Record<string, boolean>, more: object = {}) => setConfig(t.store, { features, ...more } as never);

/** Names of the organization, the workgroup and the person. */
function named(t: any) {
  let seq = 9000;
  const put = (header: object, body: object) =>
    putEvents(t.store, t.org, [{ org: t.org, scopeId: t.org, scopeSeq: seq++, receivedAt: null, event: {}, status: 'verified', code: null, header: { id: `n${seq}`, author: t.me.id, ts: '2026-11-21T12:00:00.000Z', wg: '', ref: '', ...header }, body } as never]);
  put({ kind: 'org.profile' }, { name: 'Beispiel AG' });
  put({ kind: 'wg.profile', wg: t.wg }, { name: 'Entwicklung' });
  put({ kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' });
  for (const scope of [t.org, t.wg]) t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, next_before: null, head: 0 }));
}
const settings = (t: any, element: any) => mount(t, [{ path: '/settings', element }], '/settings', 'de');
const composer = (t: any) => mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/', 'de');

/** A world with the user's own GitHub account and, in a company, two accounts of the organization. */
async function github(isPrivate: boolean) {
  const f = await fx(() => import('@tests/ui/github-identities.test'));
  const { t, hub } = await f.setup({ private: isPrivate });
  own(hub, OWN, await sealed(t), { primary: true });
  if (!isPrivate) {
    company(hub, COMPANY);
    hub.enablement = [{ identity_id: COMPANY, wg_id: t.wg }];
  }
  named(t);
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  return { t, hub, f };
}

/** The page of a program's login that a device answered with an address and a code. */
async function credentials() {
  const f = await fx(() => import('@tests/ui/credentials.test'));
  const t = await f.programWorld();
  const d = f.device(t);
  named(t);
  (window as any).answer = () => d.respond(0, { step: 'authorize', url: 'https://auth.example.com/device', user_code: 'TEST-0000' });
  settings(t, <CredentialsSection />);
  return t;
}

/** A made-up picture of a check, no real one. */
function check() {
  const c = document.createElement('canvas');
  [c.width, c.height] = [640, 360];
  const g = c.getContext('2d')!;
  g.fillStyle = '#e5e7eb'; g.fillRect(0, 0, 640, 360);
  g.fillStyle = '#ffffff'; g.fillRect(150, 140, 340, 80);
  g.strokeStyle = '#6b7280'; g.strokeRect(150, 140, 340, 80); g.strokeRect(172, 164, 32, 32);
  g.fillStyle = '#374151'; g.font = '20px sans-serif'; g.fillText('Testbild der Prüfung', 224, 187);
  return { width: 640, height: 360, data: c.toDataURL('image/jpeg').split(',')[1]! };
}

const SCENES: Record<string, () => Promise<any>> = {
  async login() { await (await fx(() => import('@tests/ui/login.test'))).loginPage(); },
  async 'login-no-prf'() { await (await fx(() => import('@tests/ui/login.test'))).loginPage({ prf: false }); },
  async recover() { await (await import('@tests/ui/harness')).renderApp('/recover'); },
  async invite() { await (await fx(() => import('@tests/ui/invite.test'))).openInvite(undefined, undefined, ['de']); },
  async 'invite-org'() { await (await fx(() => import('@tests/ui/invite-org.test'))).openOrgInvite(); },
  async 'new-task-private'() { const { t } = await github(true); composer(t); return t; },
  async 'new-task-company'() { const { t } = await github(false); composer(t); return t; },
  async 'company-accounts'() { const { t } = await github(true); mount(t as never, companyRoutes as never, `/o/${t.org}/github`, 'de'); return t; },
  async members() {
    const f = await fx(() => import('@tests/ui/members-access.test'));
    const w = await f.accessWorld();
    const { ada, bob, cy } = w.others;
    names(w, { [ada.id]: 'Ada', [bob.id]: 'Bob', [cy.id]: 'Cy' });
    w.client.on(f.ROUTE(w), () => f.answer(w));
    orgMount(w, f.at, `/o/${w.org}/members`, {}, 'de');
    return w;
  },
  async 'wg-settings'() {
    const { t } = await github(false);
    on(t, { multi_agent: true });
    const p = await fx(() => import('@tests/ui/profiles.test'));
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    t.client.on(`GET /v1/orgs/${t.org}/support`, () => ({ releases: [] }));
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => p.PROFILES);
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => ({ enabled: true, identity_id: null, set_by: null, set_at: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({ released: false, set_by: null, set_at: null, configured: true, queries: [], next_before: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => ({ targets: [], more: false }));
    mount(t as never, wgSettingsRoutes as never, `/o/${t.org}/w/${t.wg}/settings`, 'de', undefined, undefined, { userId: t.me.id });
    return t;
  },
  async 'wg-settings-support'() {
    const f = await fx(() => import('@tests/ui/support.test'));
    const { w, one } = await f.settingsWorld();
    const p = await fx(() => import('@tests/ui/profiles.test'));
    w.client.on(`GET /v1/workgroups/${one}/agent-profiles`, () => p.PROFILES);
    w.client.on(`GET /v1/workgroups/${one}/logs`, () => ({ released: false, set_by: null, set_at: null, configured: true, queries: [], next_before: null }));
    w.client.on(`GET /v1/workgroups/${one}/deploy-targets`, () => ({ targets: [], more: false }));
    w.client.on(`GET /v1/workgroups/${one}/auto-merge`, () => ({ enabled: true, identity_id: null, set_by: null, set_at: null }));
    w.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [], choices: [] }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [{}] }));
    f.openSettings(w, one);
    return w;
  },
  async github() {
    const f = await fx(() => import('@tests/ui/github.test'));
    const t = await f.world();
    named(t);
    t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [], choices: [] }));
    f.connected(t, await f.record(t));
    f.page(t);
    return t;
  },
  async 'github-token'() {
    const f = await fx(() => import('@tests/ui/github.test'));
    const t = await f.world();
    named(t);
    t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [], choices: [] }));
    f.page(t);
    return t;
  },
  async 'github-accounts'() { const { t, f } = await github(false); f.settings(t); return t; },
  async billing() {
    const t = await credWorld();
    named(t);
    const entry = { price_id: 1, resource: 'vcpu', unit: 'vcpu_hour', price_usd: '0.02290217', source: { provider: 'Example Cloud', product: 'Example machine, on-demand', region: 'Example region', url: 'https://cloud.example.com/pricing' }, read_on: '2026-12-02', valid_from: '2026-12-02T00:00:00.000Z', created_at: '2026-12-02T00:00:00.000Z' };
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => BILLING);
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => ({ currency: 'USD', prices: [entry], in_force: { vcpu: 1, memory: null, disk: null, egress: null, mac: null } }));
    setActiveOrg(t.store, t.org);
    settings(t, <BillingSection />);
    return t;
  },
  async 'model-access'() {
    const t = await taskWorld();
    on(t, {}, { models: { platform: ['deepseek/deepseek-v4.1-flash-1017'], api_key: ['claude-sonnet-5-5'], subscription: ['claude-opus-5-5'] }, defaults: { platform: 'deepseek/deepseek-v4.1-flash-1017' } });
    settings(t, <ModelSection />);
    return t;
  },
  credentials,
  'program-login': credentials,
  async 'org-kas'() {
    const w = await kasWorld();
    named(w.t);
    await seedOrgKas(w);
    await seed(w.t, 'kas', { login: 'w0000000', password: 'made-up' });
    settings(w.t, <CredentialsSection />);
    return w.t;
  },
  async 'human-check'() {
    const t = await credWorld();
    settings(t, <HumanCheck {...({ frame: 1, image: check(), clicked: false, onClick: () => undefined, onRelay: () => undefined } as any)} />);
    return t;
  },
  async mailboxes() {
    const f = await fx(() => import('@tests/ui/mailboxes.test'));
    const { MailboxesSection } = await import('@web/ui/settings/sections/mailboxes/MailboxesView');
    const { world } = await import('@tests/core/credentials/mail-hub');
    void f;
    const { t, hub } = await world();
    named(t);
    await (hub as any).add(A, providerBody({ name: 'postfach', email: 'ada@example.com', purpose: 'Rechnungen' }), { primary: true });
    settings(t, <MailboxesSection />);
    return t;
  },
  async skills() {
    const f = await fx(() => import('@tests/ui/org-skills.test'));
    const t = await f.world();
    named(t);
    setProfile(t.store, { user_id: t.me.id, orgs: [{ org_id: t.org, role: 'admin', private: false, default_wg: t.wg }] } as never);
    putEvents(t.store, t.org, [f.entry(t, 30, t.org, { source: f.SOURCE })]);
    f.page(t);
    return t;
  },
  async 'account-code'() {
    const { w } = await admitWorld();
    orgMount(w as never, [{ path: '/', element: <AccountCode /> }], '/', {}, 'de');
    return w;
  },
  async telegram() {
    const f = await fx(() => import('@tests/ui/telegram.test'));
    const { t } = await f.page({
      locale: 'de',
      seed: async (hub: any, t: any) => {
        named(t);
        await hub.seed(botBody({ accounts: [account(100000001)] }), { author: t.device });
        t.client.on('GET /v1/me/telegram', () => f.OK);
      },
    });
    return t;
  },
  async vault() {
    const f = await fx(() => import('@tests/ui/vault.test'));
    const { t } = await f.page({
      locale: 'de',
      seed: async (hub: any, t: any) => {
        named(t);
        await hub.add(ITEM, { body: { name: 'Beispiel-Tracker', purpose: 'Anmeldung am Beispiel-Tracker', tags: ['tracker'], fields: { username: 'agent', password: 'not-a-real-password', url: 'https://tracker.example.com' } } });
        await hub.add(ITEM2, { kind: 'ssh_key', body: { name: 'Deploy key', fields: { private_key: 'not-a-real-ssh-key' } }, row: { vm: { task_id: VAULT_TASK, set_by: t.me.id, until: new Date(Date.now() + 3600_000).toISOString(), confirm: true, sessions: [] } } });
      },
    });
    return t;
  },
  async 'new-organization'() {
    const f = await fx(() => import('@tests/ui/workgroups.test'));
    const w = await f.switcherWorld();
    names(w, { [w.me.id]: 'Ada' });
    orgMount(w, [{ path: '*', element: <OrgSwitcher /> }], '/', {}, 'de');
    return w;
  },
};

await Promise.all([preloadScreens(), ...LOCALES.map((locale) => loadErrorTexts(locale))]);
const WHOLE = ['login', 'login-no-prf', 'recover', 'invite', 'invite-org'];
const world = await SCENES[scene]!();
if (!WHOLE.includes(scene)) for (const div of document.querySelectorAll('body > div')) div.className = 'mx-auto max-w-screen-xl p-4 md:p-6';
(window as any).calls = world?.client?.calls;
void act;
document.documentElement.dataset.ready = 'true';
