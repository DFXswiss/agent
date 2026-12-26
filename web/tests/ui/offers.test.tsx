// U-WEB-ui-offers: the public page of the offers and prices at `/offers` (06-web.md section 2.4b, KONZEPT E-84 points 8
// and 10, E-86): visible without sign-in, what an agent gets, the offers, the Mac and the calculator from the public
// hub route (simulated here with the answer shape of ADR-1085 D14 and the switch `mac_booking`), in both languages.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { formatMoney } from '../../src/core/i18n/format';
import { HubFailure, ORIGIN } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';
import { infoText } from './calm/info-text';

type Made = Awaited<ReturnType<typeof makeApp>>;

const OFFERS_PATH = '/v1/public/vm-offers';
const OFFERS = `GET ${OFFERS_PATH}`;
/** The price of one package and hour in the answers of the simulated route (the price list of 2026-12-14, the hub's
 *  `PER_PACKAGE_HOUR`; a test value, not the page's). */
const PER_PACKAGE = 0.072;

/** An amount as the page shows it, with the spaces the text matcher compares (`Intl` writes a no-break space). */
const money = (usd: number, locale: 'de' | 'en'): string => formatMoney(usd, locale).replace(/\s/g, ' ');

/**
 * The Mac mini of the simulated route: the hour of 12 packages and the 24-hour minimum of a booking (0.864, 20.736).
 */
const MAC = { hour: 12 * PER_PACKAGE, hours: 24, charge: 24 * 12 * PER_PACKAGE };

/** The start of a price list in force, as the hub formats it (a test value). */
const VALID_FROM = '2027-01-01T00:00:00.000Z';

/** The sizes the route offers, in cores (`agent_hub.vm_size.catalogue` of class M6: the owner's five sizes). */
const SIZES = [1, 2, 4, 8, 12];

/**
 * An answer of `GET /v1/public/vm-offers` in the shape of `contracts/api/public-vm-offers.response.json` and
 * `src/agent_hub/offers/routes.py`: the five sizes with 2 GiB RAM and 15 GiB disk per core (12 cores: 24 GiB,
 * 180 GiB), the estimate for `ram` GiB and `agents` agents rounded up to the next size offered, the whole Mac mini with
 * the switch `mac_booking` on, and billing off (`charged` false, no `price_list_valid_from`). `overrides` replaces
 * top-level fields.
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
    mac_booking: true,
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

/** The page `/offers` with the simulated route; the app made for it. */
async function openOffers(languages: readonly string[], overrides: Record<string, unknown> = {}): Promise<Made> {
  let made: Made | null = null;
  await renderApp('/offers', { languages: [...languages] }, async (app) => {
    made = app;
    serveOffers(app, overrides);
    await app.app.restore();
  });
  await screen.findByTestId('offers.screen');
  return made!;
}

/**
 * The calculator, opened: its heading stands open and its fields and figures are closed until they are asked for
 * (calm pages C2); the toggle opens them.
 */
async function openCalculator(): Promise<HTMLElement> {
  const calc = await screen.findByTestId('offers.calc');
  const toggle = within(calc).getByTestId('offers.calc.disclosure.toggle');
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(infoText('offers.calc.info')).toMatch(/packages and the cost|Pakete und die Kosten/);
  expect(within(calc).queryByTestId('offers.calc.agents')).toBeNull();
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  return calc;
}

describe('the page of the offers and prices', () => {
  it.each([
    {
      languages: ['en-US'],
      locale: 'en' as const,
      title: 'Offers and prices',
      from: 'Usable from',
      billing: 'Ubuntu VMs are billed to the second. Only the time a VM is held is charged.',
      sizes: 'Ubuntu VMs',
      mac: 'as much as an Ubuntu VM with 12 CPU cores',
      booking: 'Your workgroup books it, and any of its agents can use it',
      minimum: 'Because of the macOS licence, a Mac mini is booked for at least 24 hours at a time',
      notCharged: 'Billing has not started yet. The prices shown are those of the current price list.',
    },
    {
      languages: ['de-CH'],
      locale: 'de' as const,
      title: 'Angebote und Preise',
      from: 'Nutzbar ab',
      billing: 'Ubuntu-VMs werden sekundengenau abgerechnet. Berechnet wird nur die Zeit, in der eine VM belegt ist.',
      sizes: 'Ubuntu-VMs',
      mac: 'so viel wie eine Ubuntu-VM mit 12 CPU-Kernen',
      booking: 'Ihre Workgroup bucht ihn, und jeder ihrer Agenten kann ihn nutzen',
      minimum: 'Wegen der macOS-Lizenz wird ein Mac mini für mindestens 24 Stunden am Stück gebucht',
      notCharged: 'Die Abrechnung hat noch nicht begonnen. Die gezeigten Preise sind die der aktuellen Preisliste.',
    },
  ])(
    'shows what an agent gets and exactly the offers, the price message and the Mac mini of the route in $locale',
    async ({ languages, locale, title, from, billing, sizes, mac, booking, minimum, notCharged }) => {
      const made = await openOffers(languages);
      expect(within(screen.getByTestId('offers.screen')).getByRole('heading', { level: 1 })).toHaveTextContent(title);
      // what an agent gets comes first, without a price
      const environments = screen.getByTestId('offers.environments');
      for (const id of ['ubuntu', 'mac', 'scale']) {
        expect(within(environments).getByTestId(`offers.environments.${id}`)).toBeInTheDocument();
      }
      expect(environments.textContent).not.toMatch(/\$|USD/);
      const section = screen.getByTestId('offers.prices');
      const offers = await within(section).findAllByTestId('offers.offer');
      expect(offers.map((offer) => offer.getAttribute('data-cores'))).toEqual(['1', '2', '4', '8', '12']);
      offers.forEach((offer, index) => {
        const cores = SIZES[index]!;
        expect(within(offer).getByTestId('offers.offer.cores')).toHaveTextContent(new RegExp(`^${cores}$`));
        // 2 GiB per core, the 12 cores included (24 GiB): what the route states today
        expect(within(offer).getByTestId('offers.offer.memory')).toHaveTextContent(new RegExp(`^${2 * cores} GiB$`));
        expect(within(offer).getByTestId('offers.offer.disk')).toHaveTextContent(`${15 * cores} GiB`);
        expect(within(offer).getByTestId('offers.offer.price')).toHaveTextContent(money(cores * PER_PACKAGE, locale));
      });
      expect(within(section).getByTestId('offers.from')).toHaveTextContent(`${from} ${money(PER_PACKAGE, locale)}`);
      expect(within(section).getByTestId('offers.from')).toHaveTextContent('2 GiB');
      expect(within(section).getByTestId('offers.from')).toHaveTextContent('15 GiB');
      // the route bills by the millisecond: "to the second" holds for it as well
      expect(within(section).getByTestId('offers.billing')).toHaveTextContent(billing);
      // billing is off on the route (charged false): the page says so instead of implying a charge
      expect(within(section).getByTestId('offers.not-charged')).toHaveTextContent(notCharged);
      // calm pages C3: the five sizes stand in the one calm table of the app, no list of the page has more than
      // ten rows
      const table = within(section).getByTestId('offers.table');
      expect(table.tagName).toBe('TABLE');
      expect(table).toHaveAttribute('aria-label', sizes);
      expect(within(section).getByRole('heading', { level: 3, name: sizes })).toBeInTheDocument();
      expect(table.querySelectorAll('tbody > tr')).toHaveLength(5);
      expect(within(table).getAllByRole('columnheader')).toHaveLength(4);
      for (const list of screen.getByTestId('offers.screen').querySelectorAll('ul, ol, tbody, [role="list"]')) {
        expect(list.children.length).toBeLessThanOrEqual(10);
      }
      // the texts name no count of sizes, no range of cores and no whole device memory for the largest size
      const text = screen.getByTestId('offers.screen').textContent!;
      expect(text).not.toMatch(/12 (sizes|Grössen)|1 (to|bis) 12/);
      expect(text).not.toMatch(/whole memory|ganzen Arbeitsspeicher/);
      // the whole Mac mini: its hour; with the switch on the workgroup booking and its minimum, never "to the second"
      const macOffer = within(section).getByTestId('offers.mac');
      expect(within(macOffer).getByTestId('offers.mac.price')).toHaveTextContent(money(MAC.hour, locale));
      expect(within(macOffer).getByTestId('offers.mac.price')).toHaveTextContent(mac);
      expect(within(macOffer).getByTestId('offers.mac.booking')).toHaveTextContent(booking);
      expect(within(macOffer).getByTestId('offers.mac.minimum')).toHaveTextContent(minimum);
      expect(within(macOffer).getByTestId('offers.mac.minimum')).toHaveTextContent(money(MAC.charge, locale));
      expect(within(macOffer).queryByTestId('offers.mac.task')).toBeNull();
      expect(macOffer.textContent).not.toMatch(/second|sekunden/i);
      // one anonymous request with the calculator's start values: 8 GiB, 10 agents
      expect(offerRequests(made)).toEqual([['8', '10']]);
    },
  );

  it.each([
    {
      languages: ['en-US'],
      locale: 'en' as const,
      task: 'A Mac mini is held for one task or session and erased completely before the next one gets it.',
      minimum: 'Because of the macOS licence, each assignment of a Mac mini is charged for at least 24 hours',
    },
    {
      languages: ['de-CH'],
      locale: 'de' as const,
      task: 'Ein Mac mini gehört einem Task oder einer Session und wird vollständig gelöscht',
      minimum: 'Wegen der macOS-Lizenz wird jede Zuteilung eines Mac mini mit mindestens 24 Stunden berechnet',
    },
  ])('shows the Mac of a task or session with its minimum while mac_booking is off ($languages)', async (row) => {
    // with the switch of E-86 off: no workgroup booking; the hub still charges the minimum once per assignment
    // (12-billing.md section 2), so the page shows it, and the hour stays
    await openOffers(row.languages, { mac_booking: false });
    const macOffer = await screen.findByTestId('offers.mac');
    expect(within(macOffer).getByTestId('offers.mac.task')).toHaveTextContent(row.task);
    expect(within(macOffer).queryByTestId('offers.mac.booking')).toBeNull();
    expect(within(macOffer).getByTestId('offers.mac.minimum')).toHaveTextContent(row.minimum);
    expect(within(macOffer).getByTestId('offers.mac.minimum')).toHaveTextContent(money(MAC.charge, row.locale));
    expect(macOffer.textContent).not.toMatch(/without a minimum|ohne Mindestdauer/);
    expect(within(macOffer).getByTestId('offers.mac.price')).toHaveTextContent(money(MAC.hour, row.locale));
  });

  it('shows no minimum while the hub names no minimum hours (mac_booking false)', async () => {
    // only with the switch off: a booking costs at least the 24 hours of the macOS licence, so while the switch is on
    // the hub never names 0 hours (`agent_hub.billing.mac.minimum_hours`)
    await openOffers(['en-US'], { mac_booking: false, mac_minimum_hours: 0, mac_minimum_charge_usd: 0 });
    const macOffer = await screen.findByTestId('offers.mac');
    expect(within(macOffer).queryByTestId('offers.mac.minimum')).toBeNull();
    expect(within(macOffer).getByTestId('offers.mac.task')).toBeInTheDocument();
  });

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
      // a price list in force (charged), with a Mac hour other than the largest VM's
      const made = await openOffers(languages, {
        charged: true,
        price_list_valid_from: VALID_FROM,
        mac_per_hour_usd: 1,
      });
      const calc = await openCalculator();
      // the result as the figures of the calm overview
      const summary = within(calc).getByTestId('offers.calc.summary.figures');
      expect(within(summary).getByTestId('offers.calc.total')).toHaveTextContent(/^40$/);
      // 8 GiB is a size offered: nothing is rounded
      expect(within(calc).queryByTestId('offers.calc.rounded')).toBeNull();
      // 12 GiB needs 6 cores: the route rounds up to the next size offered, 8 cores, and the page says so
      fireEvent.change(within(calc).getByTestId('offers.calc.ram'), { target: { value: '12' } });
      fireEvent.change(within(calc).getByTestId('offers.calc.agents'), { target: { value: '25' } });
      fireEvent.click(within(calc).getByTestId('offers.calc.submit'));
      await waitFor(() => expect(offerRequests(made).at(-1)).toEqual(['12', '25']));
      const answer = offersAnswer(12, 25).estimate;
      expect([answer.requested_packages, answer.rounded_up]).toEqual([6, true]);
      await waitFor(() => expect(within(calc).getByTestId('offers.calc.total')).toHaveTextContent(/^200$/));
      expect(within(calc).getByTestId('offers.calc.month')).toHaveTextContent(money(answer.cost_per_month_usd, locale));
      expect(within(calc).getByTestId('offers.calc.summary.figure.month')).toHaveTextContent(month);
      expect(within(calc).getByTestId('offers.calc.rounded')).toHaveTextContent(rounded);
      // the breakdown is closed until it is asked for (calm pages, criterion C2)
      expect(within(calc).getByTestId('offers.calc.details.toggle')).toHaveAttribute('aria-expanded', 'false');
      expect(within(calc).queryByTestId('offers.calc.per-agent')).toBeNull();
      expect(within(calc).queryByTestId('offers.calc.hour')).toBeNull();
      fireEvent.click(within(calc).getByTestId('offers.calc.details.toggle'));
      expect(within(calc).getByTestId('offers.calc.per-agent')).toHaveTextContent(/^8$/);
      expect(within(calc).getByTestId('offers.calc.size')).toHaveTextContent('16 GiB');
      expect(within(calc).getByTestId('offers.calc.size')).toHaveTextContent('120 GiB');
      expect(within(calc).getByTestId('offers.calc.hour')).toHaveTextContent(money(answer.cost_per_hour_usd, locale));
      expect(within(calc).getByTestId('offers.calc.day')).toHaveTextContent(money(answer.cost_per_day_usd, locale));
      // closed and opened again, the calculator keeps the values chosen and the hub's figures for them
      const toggle = within(calc).getByTestId('offers.calc.disclosure.toggle');
      fireEvent.click(toggle);
      expect(within(calc).queryByTestId('offers.calc.total')).toBeNull();
      fireEvent.click(toggle);
      expect(within(calc).getByTestId('offers.calc.ram')).toHaveValue('12');
      expect(within(calc).getByTestId('offers.calc.agents')).toHaveValue(25);
      expect(within(calc).getByTestId('offers.calc.total')).toHaveTextContent(/^200$/);
      // charged: no note that billing has not started
      expect(screen.queryByTestId('offers.not-charged')).toBeNull();
      // a Mac hour other than that of the largest VM: its price alone, no comparison with a VM
      const macPrice = screen.getByTestId('offers.mac.price');
      expect(macPrice).toHaveTextContent(money(1, locale));
      expect(macPrice.textContent).not.toMatch(/Ubuntu/);
      // a number outside the field's bounds, an empty field and a fraction are not sent
      for (const value of ['0', '', '1.5']) {
        fireEvent.change(within(calc).getByTestId('offers.calc.agents'), { target: { value } });
        expect(within(calc).getByTestId('offers.calc.submit')).toBeDisabled();
        expect(within(calc).getByTestId('offers.calc.agents')).toHaveAttribute('aria-invalid', 'true');
        expect(within(calc).getByTestId('offers.calc.invalid')).toBeInTheDocument();
      }
      expect(offerRequests(made)).toHaveLength(2);
    },
  );

  it('sends nothing when the form is submitted by Enter with an invalid number of agents', async () => {
    const made = await openOffers(['en-US']);
    const calc = await openCalculator();
    fireEvent.change(within(calc).getByTestId('offers.calc.agents'), { target: { value: '0' } });
    // the button is disabled, but Enter in the field still submits the form (`noValidate`)
    fireEvent.submit(within(calc).getByTestId('offers.calc.agents').closest('form')!);
    expect(within(calc).getByTestId('offers.calc.invalid')).toBeInTheDocument();
    expect(offerRequests(made)).toEqual([['8', '10']]);
  });

  it('shows the answer of the newest calculation when an older answer comes later', async () => {
    const made = await openOffers(['en-US']);
    // the answer for 20 agents is held back until the answer for 30 agents is shown
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    made.hub.override.set(OFFERS, async () => {
      const target = made.hub.log.filter((entry) => entry.target.startsWith(OFFERS_PATH)).at(-1)!.target;
      const agents = Number(new URL(target, ORIGIN).searchParams.get('agents'));
      if (agents === 20) await held;
      return offersAnswer(8, agents);
    });
    const calc = await openCalculator();
    for (const agents of ['20', '30']) {
      fireEvent.change(within(calc).getByTestId('offers.calc.agents'), { target: { value: agents } });
      fireEvent.click(within(calc).getByTestId('offers.calc.submit'));
      await waitFor(() => expect(offerRequests(made).at(-1)).toEqual(['8', agents]));
    }
    // 30 agents of 4 packages each
    await waitFor(() => expect(within(calc).getByTestId('offers.calc.total')).toHaveTextContent(/^120$/));
    release();
    await held;
    // the held answer passes the simulated hub, the client and the parser
    await new Promise((resolve) => setTimeout(resolve, 50));
    // the older answer (80 packages) never replaces the newer one
    expect(within(calc).getByTestId('offers.calc.total')).toHaveTextContent(/^120$/);
  });

  it.each([
    ['second', true],
    ['millisecond', true],
    ['minute', false],
  ])('says "billed to the second" for the granularity %s: %s', async (granularity, toTheSecond) => {
    await openOffers(['en-US'], { vm_billing_granularity: granularity });
    const billing = await screen.findByTestId('offers.billing');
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
    // the shape before the switch was named: a Mac without `mac_booking` is no answer of this route
    ['the route names no booking switch', offersAnswer(8, 10, { mac_booking: undefined })],
    ['the booking switch is no boolean', offersAnswer(8, 10, { mac_booking: 'on' })],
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
    await renderApp('/offers', {}, async (app) => {
      if (answer === null) app.hub.override.set(OFFERS, new HubFailure(503, 'unavailable'));
      else app.hub.override.set(OFFERS, () => answer);
      await app.app.restore();
    });
    const notice = await screen.findByTestId('offers.unavailable');
    expect(notice).toHaveTextContent('The prices cannot be shown right now.');
    const section = screen.getByTestId('offers.prices');
    expect(within(section).queryAllByTestId('offers.offer')).toHaveLength(0);
    expect(within(section).queryByTestId('offers.calc')).toBeNull();
    expect(section.textContent).not.toMatch(/\$|USD/);
  });
});
