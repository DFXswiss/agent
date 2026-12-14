// U-WEB-ui-landing: the public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42): visible without sign-in and
// without the app shell, "Sign in" top right to `/login`, "Open app" on an unlocked browser to where `/app` leads, the
// sections in both languages, the VM sizes of `contracts/vm/packages.json` (KONZEPT E-83), the footer with the
// existing DFX pages in the page's language and the security page.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { footerLinks } from '../../src/ui/screens/landing/LandingFooter';
import { startTarget } from '../../src/ui/screens/login/StartRedirect';
import { ORIGIN } from '../core/account/hub';
import { WEB_DIR } from '../helpers';
import { type makeApp, renderApp } from './harness';

type Made = Awaited<ReturnType<typeof makeApp>>;

/** Registration and sign-in through the real flows, optionally with a private org; the app ends unlocked. */
async function signedIn(made: Made, withOrg: boolean): Promise<string | null> {
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
  await made.app.unlock(registration.identity);
  if (!withOrg) return null;
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await made.hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await made.app.installOrg(prepared);
  return prepared.org;
}

const ENTRIES = ['landing.header', 'landing.hero', 'landing.cta'];

/** The sizes of a VM as the contract defines them (KONZEPT E-83). */
const SIZES = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/vm/packages.json'), 'utf8')) as {
  readonly cores_min: number;
  readonly cores_max: number;
  readonly memory_mib_per_core: number;
  readonly disk_gib_per_core: number;
};

describe('landing page', () => {
  it('shows the platform to an anonymous visitor, without the app shell, and signs in from the header', async () => {
    const harness = await renderApp('/');
    expect(await screen.findByTestId('landing.page')).toBeInTheDocument();
    expect(screen.queryByTestId('shell.layout')).toBeNull();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Your AI agents at work – encrypted and always in view',
    );
    for (const section of ['how', 'features', 'security', 'teams', 'pricing', 'agents', 'sizes', 'cta']) {
      expect(screen.getByTestId(`landing.${section}`)).toBeInTheDocument();
    }
    for (const entry of ENTRIES) {
      expect(screen.getByTestId(`${entry}.signin`)).toHaveAttribute('href', '/login');
      expect(screen.queryByTestId(`${entry}.open-app`)).toBeNull();
    }
    expect(screen.getByTestId('landing.header.signin')).toHaveTextContent('Sign in');
    expect(screen.getByTestId('landing.brand')).toHaveAttribute('href', '/');
    expect(screen.getByTestId('landing.security.link')).toHaveAttribute('href', '/security');
    expect(screen.getByTestId('landing.cta.contact')).toHaveAttribute('href', 'https://app.dfx.swiss/support?lang=en');
    fireEvent.click(screen.getByTestId('landing.header.signin'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/login'));
    expect(await screen.findByTestId('login.page')).toBeInTheDocument();
  });

  it('offers "Open app" on an unlocked browser, to the landing org or to the settings', async () => {
    let org: string | null = null;
    const harness = await renderApp('/', {}, async (made) => {
      org = await signedIn(made, true);
    });
    for (const entry of ENTRIES) {
      expect(await screen.findByTestId(`${entry}.open-app`)).toHaveAttribute('href', `/o/${org}`);
      expect(screen.queryByTestId(`${entry}.signin`)).toBeNull();
    }
    expect(screen.getByTestId('landing.header.open-app')).toHaveTextContent('Open app');
    // the landing page stays where it is: an unlocked browser is not sent away
    expect(harness.router.state.location.pathname).toBe('/');
    fireEvent.click(screen.getByTestId('landing.header.open-app'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe(`/o/${org}`));
    harness.view.unmount();
    await renderApp('/', {}, async (made) => {
      await signedIn(made, false);
    });
    expect(await screen.findByTestId('landing.header.open-app')).toHaveAttribute('href', '/settings');
  });

  it('speaks German with the German DFX pages in the footer', async () => {
    await renderApp('/', { languages: ['de-CH'] });
    expect(await screen.findByTestId('landing.header.signin')).toHaveTextContent('Anmelden');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Ihre KI-Agenten bei der Arbeit – verschlüsselt und stets im Blick',
    );
    const footer = screen.getByTestId('landing.footer');
    expect(within(footer).getByTestId('landing.footer.imprint')).toHaveTextContent('Impressum');
    expect(within(footer).getByTestId('landing.footer.imprint')).toHaveAttribute(
      'href',
      'https://docs.dfx.swiss/de/imprint.html',
    );
    expect(within(footer).getByTestId('landing.footer.services')).toHaveAttribute(
      'href',
      'https://dfx.swiss/de/dfx-services-ag.html',
    );
    expect(within(footer).getByTestId('landing.footer.security')).toHaveAttribute('href', '/security');
    expect(within(footer).getByTestId('landing.footer.address')).toHaveTextContent('6300 Zug, Schweiz');
  });

  it('links every footer entry of dfx.swiss to the existing DFX page of the language', () => {
    for (const locale of ['de', 'en'] as const) {
      const links = footerLinks(locale);
      expect(links.resources.map((entry) => entry.key)).toEqual(['brand-kit', 'github', 'support', 'status']);
      expect(links.company.map((entry) => entry.key)).toEqual([
        'imprint',
        'privacy',
        'disclaimer',
        'terms',
        'services',
      ]);
      for (const entry of [...links.resources, ...links.company]) expect(entry.href).toMatch(/^https:\/\//);
      expect(links.company.slice(0, 4).map((entry) => entry.href)).toEqual(
        ['imprint', 'privacy', 'disclaimer', 'tnc'].map((page) => `https://docs.dfx.swiss/${locale}/${page}.html`),
      );
    }
    expect(footerLinks('en').company[4]!.href).toBe('https://dfx.swiss/dfx-services-ag.html');
  });

  it.each([
    {
      languages: ['en-US'],
      title: 'VM sizes',
      lead: 'Every core comes with 2 GiB of RAM and 15 GiB of disk space.',
      labels: ['CPU cores', 'RAM', 'Disk space'],
    },
    {
      languages: ['de-CH'],
      title: 'VM-Grössen',
      lead: 'Zu jedem Kern gehören 2 GiB Arbeitsspeicher und 15 GiB Speicherplatz.',
      labels: ['CPU-Kerne', 'Arbeitsspeicher', 'Speicherplatz'],
    },
  ])('shows every VM size of the contract, without a price, in $languages', async ({ languages, title, lead, labels }) => {
    await renderApp('/', { languages });
    const section = await screen.findByTestId('landing.sizes');
    expect(within(section).getByRole('heading', { level: 2 })).toHaveTextContent(title);
    expect(section).toHaveTextContent(lead);
    expect(screen.getByTestId('landing.nav.sizes')).toHaveAttribute('href', '#sizes');
    const list = within(section).getByRole('list', { name: title });
    const sizes = within(list).getAllByTestId('landing.size');
    expect(sizes).toHaveLength(SIZES.cores_max - SIZES.cores_min + 1);
    sizes.forEach((size, index) => {
      const cores = SIZES.cores_min + index;
      expect(size).toHaveAttribute('data-cores', String(cores));
      expect(within(size).getByTestId('landing.size.cores')).toHaveTextContent(new RegExp(`^${cores}$`));
      expect(within(size).getByTestId('landing.size.memory')).toHaveTextContent(
        `${(cores * SIZES.memory_mib_per_core) / 1024} GiB`,
      );
      expect(within(size).getByTestId('landing.size.disk')).toHaveTextContent(`${cores * SIZES.disk_gib_per_core} GiB`);
      expect([...size.querySelectorAll('dt')].map((term) => term.textContent)).toEqual(labels);
    });
    // the smallest and the largest size, as the contract makes them
    expect(sizes[0]).toHaveTextContent(`${labels[0]}1${labels[1]}2 GiB${labels[2]}15 GiB`);
    expect(sizes[11]).toHaveTextContent(`${labels[0]}12${labels[1]}24 GiB${labels[2]}180 GiB`);
    // no price: billing is not switched on
    expect(section.textContent).not.toMatch(/\$|USD|CHF|EUR|€/);
  });

  it('enters the app where /app does', () => {
    expect(startTarget('o1')).toBe('/o/o1');
    expect(startTarget(null)).toBe('/settings');
  });
});
