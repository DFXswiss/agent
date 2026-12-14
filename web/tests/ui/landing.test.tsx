// U-WEB-ui-landing: the public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42): visible without sign-in and
// without the app shell, "Sign in" top right to `/login`, "Open app" on an unlocked browser to where `/app` leads, the
// sections in both languages with parallelism first (KONZEPT E-84 point 8), the offers and the calculator from the
// public hub route (simulated here with the answer shape of ADR-1085 D14), the footer with the existing DFX pages in
// the page's language and the security page.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { footerLinks } from '../../src/ui/screens/landing/LandingFooter';
import { startTarget } from '../../src/ui/screens/login/StartRedirect';
import { formatMoney } from '../../src/core/i18n/format';
import { HubFailure, ORIGIN } from '../core/account/hub';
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
/** The sections in the order of the page: parallelism first, then the environments, then the prices. */
const SECTIONS = ['parallel', 'environments', 'offers', 'how', 'features', 'security', 'teams', 'cta'];
const OFFERS_PATH = '/v1/public/vm-offers';
const OFFERS = `GET ${OFFERS_PATH}`;
/** The price of one package and hour in the answers of the simulated route (the price list of 2026-12-14, the hub's
 *  `PER_PACKAGE_HOUR`; a test value, not the page's). */
const PER_PACKAGE = 0.072;

/** An amount as the page shows it, with the spaces the text matcher compares (`Intl` writes a no-break space). */
const money = (usd: number, locale: 'de' | 'en'): string => formatMoney(usd, locale).replace(/\s/g, ' ');

/** The Mac mini of the simulated route: the hour of 12 packages and the 24-hour minimum of a booking (0.864, 20.736). */
const MAC = { hour: 12 * PER_PACKAGE, hours: 24, charge: 24 * 12 * PER_PACKAGE };

/** The start of a price list in force, as the hub formats it (a test value). */
const VALID_FROM = '2027-01-01T00:00:00.000Z';

/** The sizes the route offers, in cores (`agent_hub.vm_size.catalogue` of class M6: the owner's five sizes). */
const SIZES = [1, 2, 4, 8, 12];

/**
 * An answer of `GET /v1/public/vm-offers` in the shape of `contracts/api/public-vm-offers.response.json` and
 * `src/agent_hub/offers/routes.py` on develop: the five sizes with 2 GiB RAM and 15 GiB disk per core (12 cores: 24 GiB,
 * 180 GiB), the estimate for `ram` GiB and `agents` agents rounded up to the next size offered, the whole Mac mini, and
 * billing off (`charged` false, no `price_list_valid_from`). `overrides` replaces top-level fields.
 */
function offersAnswer(ram: number, agents: number, overrides: Record<string, unknown> = {}) {
  const need = Math.max(1, Math.ceil(ram / 2));
  const perAgent = SIZES.find((cores) => cores >= need) ?? SIZES.at(-1)!;
  const perHour = perAgent * agents * PER_PACKAGE;
  const answer = {
    vm_class: 'M6',
    currency: 'USD',
    per_package_hour_usd: PER_PACKAGE,
    vm_billing_granularity: 'millisecond',
    charged: false,
    price_list_valid_from: null,
    mac_per_hour_usd: MAC.hour,
    mac_minimum_hours: MAC.hours,
    mac_minimum_charge_usd: MAC.charge,
    offers: SIZES.map((cores) => ({
      cores,
      memory_gib: 2 * cores,
      disk_gib: 15 * cores,
      price_per_hour_usd: cores * PER_PACKAGE,
    })),
    estimate: {
      requested_packages: need,
      rounded_up: perAgent !== need,
      packages_per_agent: perAgent,
      cores: perAgent,
      memory_gib: 2 * perAgent,
      disk_gib: 15 * perAgent,
      packages_total: perAgent * agents,
      cost_per_hour_usd: perHour,
      cost_per_day_usd: perHour * 24,
      cost_per_month_usd: perHour * 730,
      hours_per_month: 730,
    },
  };
  return Object.assign(answer, overrides);
}

/** The simulated route: answers for the values of the request it is asked with. */
function serveOffers(made: Made, overrides: Record<string, unknown> = {}): void {
  made.hub.override.set(OFFERS, () => {
    const target = made.hub.log.filter((entry) => entry.target.startsWith(OFFERS_PATH)).at(-1)!.target;
    const query = new URL(target, ORIGIN).searchParams;
    return offersAnswer(Number(query.get('agent_ram_gib')), Number(query.get('agents')), overrides);
  });
}

/** The requests the page sent to the route, as `[agent_ram_gib, agents]`. */
function offerRequests(made: Made): [string | null, string | null][] {
  return made.hub.log
    .filter((entry) => entry.method === 'GET' && entry.target.startsWith(`${OFFERS_PATH}?`))
    .map((entry) => {
      const query = new URL(entry.target, ORIGIN).searchParams;
      expect(entry.signed).toBe(false);
      return [query.get('agent_ram_gib'), query.get('agents')];
    });
}

describe('landing page', () => {
  it('shows the platform to an anonymous visitor, without the app shell, and signs in from the header', async () => {
    const harness = await renderApp('/');
    expect(await screen.findByTestId('landing.page')).toBeInTheDocument();
    expect(screen.queryByTestId('shell.layout')).toBeNull();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'Many AI agents at once – around the clock instead of a handful on your laptop',
    );
    for (const section of SECTIONS) expect(screen.getByTestId(`landing.${section}`)).toBeInTheDocument();
    for (const section of ['pricing', 'agents']) {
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
      'Viele KI-Agenten gleichzeitig – rund um die Uhr statt einer Handvoll auf dem Laptop',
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

  it('puts parallelism first, then the environments of an agent, then the prices', async () => {
    await renderApp('/');
    const main = await screen.findByRole('main');
    const order = [...main.querySelectorAll(':scope > section[data-testid]')].map((section) =>
      section.getAttribute('data-testid'),
    );
    expect(order).toEqual(SECTIONS.map((section) => `landing.${section}`));
    // the hero (the only section without a test id) comes before all of them and names the main advantage
    expect(main.firstElementChild).toContainElement(screen.getByRole('heading', { level: 1 }));
    expect(screen.getByTestId('landing.hero.offers')).toHaveAttribute('href', '#offers');
    expect(
      within(screen.getByRole('navigation', { name: 'Sections' }))
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual(['#parallel', '#environments', '#offers', '#how', '#security']);
    const parallel = screen.getByTestId('landing.parallel');
    for (const card of ['many', 'clock', 'phone', 'team']) {
      expect(within(parallel).getByTestId(`landing.parallel.${card}`)).toBeInTheDocument();
    }
    const environments = screen.getByTestId('landing.environments');
    expect(within(environments).getByTestId('landing.environments.ubuntu')).toHaveTextContent(
      'An Ubuntu VM on request',
    );
    expect(within(environments).getByTestId('landing.environments.mac')).toHaveTextContent('A whole Mac mini');
    // the whole Mac mini carries no price there
    expect(environments.textContent).not.toMatch(/\$|USD/);
  });

  it.each([
    {
      languages: ['en-US'],
      locale: 'en' as const,
      from: 'Usable from',
      billing: 'Ubuntu VMs are billed to the second. Only the time a VM is held is charged.',
      group: 'Ubuntu VMs',
      mac: 'as much as an Ubuntu VM with 12 CPU cores',
      minimum: 'Because of the macOS licence, a Mac mini is booked for at least 24 hours at a time',
      notCharged: 'Billing has not started yet. The prices shown are those of the current price list.',
    },
    {
      languages: ['de-CH'],
      locale: 'de' as const,
      from: 'Nutzbar ab',
      billing: 'Ubuntu-VMs werden sekundengenau abgerechnet. Berechnet wird nur die Zeit, in der eine VM belegt ist.',
      group: 'Ubuntu-VMs',
      mac: 'so viel wie eine Ubuntu-VM mit 12 CPU-Kernen',
      minimum: 'Wegen der macOS-Lizenz wird ein Mac mini für mindestens 24 Stunden am Stück gebucht',
      notCharged: 'Die Abrechnung hat noch nicht begonnen. Die gezeigten Preise sind die der aktuellen Preisliste.',
    },
  ])(
    'shows exactly the offers, the price message and the Mac mini of the route in $locale',
    async ({ languages, locale, from, billing, group, mac, minimum, notCharged }) => {
      let made: Made | null = null;
      await renderApp('/', { languages }, async (app) => {
        made = app;
        serveOffers(app);
        await app.app.restore();
      });
      const section = screen.getByTestId('landing.offers');
      const offers = await within(section).findAllByTestId('landing.offer');
      expect(offers.map((offer) => offer.getAttribute('data-cores'))).toEqual(['1', '2', '4', '8', '12']);
      offers.forEach((offer, index) => {
        const cores = SIZES[index]!;
        expect(within(offer).getByTestId('landing.offer.cores')).toHaveTextContent(new RegExp(`^${cores}$`));
        // 2 GiB per core, the 12 cores included (24 GiB): what the route states today
        expect(within(offer).getByTestId('landing.offer.memory')).toHaveTextContent(new RegExp(`^${2 * cores} GiB$`));
        expect(within(offer).getByTestId('landing.offer.disk')).toHaveTextContent(`${15 * cores} GiB`);
        expect(within(offer).getByTestId('landing.offer.price')).toHaveTextContent(money(cores * PER_PACKAGE, locale));
      });
      expect(within(section).getByTestId('landing.offers.from')).toHaveTextContent(
        `${from} ${money(PER_PACKAGE, locale)}`,
      );
      expect(within(section).getByTestId('landing.offers.from')).toHaveTextContent('2 GiB');
      expect(within(section).getByTestId('landing.offers.from')).toHaveTextContent('15 GiB');
      // the route bills by the millisecond: "to the second" holds for it as well
      expect(within(section).getByTestId('landing.offers.billing')).toHaveTextContent(billing);
      // billing is off on the route (charged false): the page says so instead of implying a charge
      expect(within(section).getByTestId('landing.offers.not-charged')).toHaveTextContent(notCharged);
      // calm pages C3: the five sizes stand in the one calm table of the app, no list of the page has more than ten rows
      const tables = within(section).getAllByTestId('landing.offers.table');
      expect(tables).toHaveLength(1);
      expect(tables[0]!.tagName).toBe('TABLE');
      expect(tables[0]!).toHaveAttribute('aria-label', group);
      expect(within(section).getByTestId('landing.offers.sizes')).toContainElement(
        within(section).getByRole('heading', { level: 3, name: group }),
      );
      expect(tables[0]!.querySelectorAll('tbody > tr')).toHaveLength(5);
      expect(within(tables[0]!).getAllByRole('columnheader')).toHaveLength(4);
      for (const list of screen.getByRole('main').querySelectorAll('ul, ol, tbody, [role="list"]')) {
        expect(list.children.length).toBeLessThanOrEqual(10);
      }
      // the texts name no count of sizes and no range of cores
      expect(screen.getByTestId('landing.page').textContent).not.toMatch(/12 (sizes|Grössen)|1 (to|bis) 12/);
      // no claim of the whole device memory for the largest size: the route states 24 GiB until that is built
      expect(screen.getByTestId('landing.page').textContent).not.toMatch(/whole memory|ganzen Arbeitsspeicher/);
      // the whole Mac mini: its hour, the 24-hour minimum and its charge, never "to the second"
      const macOffer = within(section).getByTestId('landing.offers.mac');
      expect(within(macOffer).getByTestId('landing.offers.mac.price')).toHaveTextContent(money(MAC.hour, locale));
      expect(within(macOffer).getByTestId('landing.offers.mac.price')).toHaveTextContent(mac);
      expect(within(macOffer).getByTestId('landing.offers.mac.minimum')).toHaveTextContent(minimum);
      expect(within(macOffer).getByTestId('landing.offers.mac.minimum')).toHaveTextContent(money(MAC.charge, locale));
      expect(macOffer.textContent).not.toMatch(/second|sekunden/i);
      // one anonymous request with the calculator's start values: 8 GiB, 10 agents
      expect(offerRequests(made!)).toEqual([['8', '10']]);
    },
  );

  it.each([
    {
      languages: ['en-US'],
      locale: 'en' as const,
      month: '730 hours of continuous running',
      rounded: 'Rounded up to the next size offered.',
    },
    {
      languages: ['de-CH'],
      locale: 'de' as const,
      month: '730 Stunden Dauerbetrieb',
      rounded: 'Aufgerundet auf die nächste angebotene Grösse.',
    },
  ])(
    'calculates with the route for the chosen RAM and agents in $locale',
    async ({ languages, locale, month, rounded }) => {
      let made: Made | null = null;
      await renderApp('/', { languages }, async (app) => {
        made = app;
        // a price list in force (charged), with a Mac hour other than the largest VM's
        serveOffers(app, { charged: true, price_list_valid_from: VALID_FROM, mac_per_hour_usd: 1 });
        await app.app.restore();
      });
      const calc = await screen.findByTestId('landing.calc');
      expect(within(calc).getByTestId('landing.calc.total')).toHaveTextContent(/^40$/);
      // 8 GiB is a size offered: nothing is rounded
      expect(within(calc).queryByTestId('landing.calc.rounded')).toBeNull();
      // 12 GiB needs 6 cores: the route rounds up to the next size offered, 8 cores, and the page says so
      fireEvent.change(within(calc).getByTestId('landing.calc.ram'), { target: { value: '12' } });
      fireEvent.change(within(calc).getByTestId('landing.calc.agents'), { target: { value: '25' } });
      fireEvent.click(within(calc).getByTestId('landing.calc.submit'));
      await waitFor(() => expect(offerRequests(made!).at(-1)).toEqual(['12', '25']));
      const answer = offersAnswer(12, 25).estimate;
      expect([answer.requested_packages, answer.rounded_up]).toEqual([6, true]);
      await waitFor(() => expect(within(calc).getByTestId('landing.calc.total')).toHaveTextContent(/^200$/));
      // the rounding is said at once; the breakdown is closed until it is asked for (calm pages C2)
      expect(within(calc).getByTestId('landing.calc.rounded')).toHaveTextContent(rounded);
      expect(within(calc).getByTestId('landing.calc.details.toggle')).toHaveAttribute('aria-expanded', 'false');
      expect(within(calc).queryByTestId('landing.calc.per-agent')).toBeNull();
      expect(within(calc).queryByTestId('landing.calc.hour')).toBeNull();
      fireEvent.click(within(calc).getByTestId('landing.calc.details.toggle'));
      expect(within(calc).getByTestId('landing.calc.per-agent')).toHaveTextContent(/^8$/);
      expect(within(calc).getByTestId('landing.calc.size')).toHaveTextContent('16 GiB');
      expect(within(calc).getByTestId('landing.calc.size')).toHaveTextContent('120 GiB');
      expect(within(calc).getByTestId('landing.calc.rounded')).toHaveTextContent(rounded);
      expect(within(calc).getByTestId('landing.calc.hour')).toHaveTextContent(money(answer.cost_per_hour_usd, locale));
      expect(within(calc).getByTestId('landing.calc.day')).toHaveTextContent(money(answer.cost_per_day_usd, locale));
      expect(within(calc).getByTestId('landing.calc.month')).toHaveTextContent(
        money(answer.cost_per_month_usd, locale),
      );
      expect(within(calc).getByTestId('landing.calc.month')).toHaveTextContent(month);
      // charged: no note that billing has not started
      expect(screen.queryByTestId('landing.offers.not-charged')).toBeNull();
      // a Mac hour other than that of the largest VM: its price alone, no comparison with a VM
      const macPrice = screen.getByTestId('landing.offers.mac.price');
      expect(macPrice).toHaveTextContent(money(1, locale));
      expect(macPrice.textContent).not.toMatch(/Ubuntu/);
      // a number outside the field's bounds, an empty field and a fraction are not sent
      for (const value of ['0', '', '1.5']) {
        fireEvent.change(within(calc).getByTestId('landing.calc.agents'), { target: { value } });
        expect(within(calc).getByTestId('landing.calc.submit')).toBeDisabled();
        expect(within(calc).getByTestId('landing.calc.agents')).toHaveAttribute('aria-invalid', 'true');
        expect(within(calc).getByTestId('landing.calc.invalid')).toBeInTheDocument();
      }
      expect(offerRequests(made!)).toHaveLength(2);
    },
  );

  it.each([
    ['second', true],
    ['millisecond', true],
    ['minute', false],
  ])('says "billed to the second" for the granularity %s: %s', async (granularity, toTheSecond) => {
    await renderApp('/', {}, async (app) => {
      serveOffers(app, { vm_billing_granularity: granularity });
      await app.app.restore();
    });
    const billing = await screen.findByTestId('landing.offers.billing');
    expect(billing).toHaveTextContent('Only the time a VM is held is charged.');
    expect(billing.textContent!.includes('Ubuntu VMs are billed to the second.')).toBe(toTheSecond);
  });

  it.each([
    ['the route does not answer', null],
    ['the route answers another shape', { offers: [] }],
    ['the route offers no size', offersAnswer(8, 10, { offers: [] })],
    ['an offer is no object', offersAnswer(8, 10, { offers: [null] })],
    ['the estimate is no object', offersAnswer(8, 10, { estimate: 'x' })],
    ['the route names another class', offersAnswer(8, 10, { vm_class: 'M5' })],
    ['the route names no Mac price', offersAnswer(8, 10, { mac_per_hour_usd: null })],
    [
      'the route names a Mac price without its minimum',
      offersAnswer(8, 10, { mac_minimum_hours: null, mac_minimum_charge_usd: null }),
    ],
    // the shape before #1085: charged as a word, memory unknown
    ['charged is no boolean', offersAnswer(8, 10, { charged: 'held_time' })],
    [
      'an offer names no memory',
      offersAnswer(8, 10, {
        offers: offersAnswer(8, 10).offers.map((offer) => ({ ...offer, memory_gib: null })),
      }),
    ],
    [
      'the estimate names no requested packages',
      (({ estimate, ...rest }) => ({ ...rest, estimate: { ...estimate, requested_packages: undefined } }))(
        offersAnswer(8, 10),
      ),
    ],
    ['a price list date while not charged', offersAnswer(8, 10, { price_list_valid_from: VALID_FROM })],
    [
      'the estimate does not say whether it was rounded up',
      (({ estimate, ...rest }) => ({ ...rest, estimate: { ...estimate, rounded_up: undefined } }))(offersAnswer(8, 10)),
    ],
    // the former name of the VM granularity is no answer of the route any more
    [
      'the route still names the granularity billing_granularity',
      (({ vm_billing_granularity, ...rest }) => ({ ...rest, billing_granularity: vm_billing_granularity }))(
        offersAnswer(8, 10),
      ),
    ],
  ])('shows a neutral notice and no figure when %s', async (_name, answer) => {
    await renderApp('/', {}, async (app) => {
      if (answer === null) app.hub.override.set(OFFERS, new HubFailure(503, 'unavailable'));
      else app.hub.override.set(OFFERS, () => answer);
      await app.app.restore();
    });
    const notice = await screen.findByTestId('landing.offers.unavailable');
    expect(notice).toHaveTextContent('The prices cannot be shown right now.');
    const section = screen.getByTestId('landing.offers');
    expect(within(section).queryAllByTestId('landing.offer')).toHaveLength(0);
    expect(within(section).queryByTestId('landing.calc')).toBeNull();
    expect(section.textContent).not.toMatch(/\$|USD/);
  });

  it('enters the app where /app does', () => {
    expect(startTarget('o1')).toBe('/o/o1');
    expect(startTarget(null)).toBe('/settings');
  });
});
