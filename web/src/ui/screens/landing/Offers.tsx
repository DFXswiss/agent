// The prices of the public page (KONZEPT E-84 point 8, ADR-1085 D14): the price message, the sizes of a VM the route
// offers with their price per hour in one compact table (`ResponsiveTable`, at most ten rows), the whole Mac mini with
// its hour (E-84 point 10) and the 24-hour minimum of a booking (E-86), and the calculator for a number of autonomous
// agents, whose need the route rounds up to the next size offered; its breakdown is closed until it is asked for
// (`Disclosure`). "Billed to the second" is said of the Ubuntu VMs only, never of the Mac, and only while the route
// names a unit of a second or finer. Every figure is the answer of the public hub route (`offers.ts`); the page formats
// it and computes nothing (rule E-58). While the route does not answer, or answers something else, the section shows a
// neutral notice instead of any figure.
import { type FormEvent, type ReactNode, useEffect, useId, useState } from 'react';
import { formatMoney, formatNumber } from '../../../core/i18n/format';
import { Disclosure } from '../../calm/Disclosure';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import {
  AGENT_RAM_PRESETS,
  agentsOf,
  DEFAULT_AGENT_RAM_GIB,
  DEFAULT_AGENTS,
  loadOffers,
  MAX_AGENTS,
  MIN_AGENTS,
  type MacOffer,
  type OffersAnswer as Offers,
  TO_THE_SECOND,
  type VmEstimate,
  type VmOffer,
} from './offers';

const PANEL = 'rounded-lg border border-dfx-line bg-dfx-panel';
const LEAD = 'text-lg font-light leading-relaxed text-gray-200';
const FIELD = 'min-h-11 rounded border border-dfx-line bg-dfx-navy px-3 text-white';

type Loaded =
  | { readonly state: 'loading' }
  | { readonly state: 'ready'; readonly offers: Offers }
  | { readonly state: 'unavailable' };

interface Query {
  readonly agentRamGib: number;
  readonly agents: number;
}

/** Figures of the estimate as a list of terms (`landing.calc.<id>`) and values. */
function Figures({ rows }: { readonly rows: readonly (readonly [string, ReactNode])[] }) {
  const { t } = useI18n();
  return (
    <dl className="grid gap-3 sm:grid-cols-2">
      {rows.map(([id, value]) => (
        <div key={id} className="flex flex-col gap-1">
          <dt className="text-sm text-gray-200">{t(`landing.calc.${id}`)}</dt>
          <dd className="text-lg font-semibold text-white" data-testid={`landing.calc.${id}`}>
            {value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * The figures the hub calculated for the chosen agents: the packages in total and the cost per month at once, with
 * the note when the route rounded up; the breakdown (per agent, the VM per agent, per hour and per day) is closed
 * until it is asked for, so the page grows by as little as possible (calm pages, criterion C2).
 */
function Estimate({ estimate }: { readonly estimate: VmEstimate }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  const month = (
    <>
      {formatMoney(estimate.costPerMonthUsd, locale)}
      <span className="block text-sm font-normal text-gray-200">
        {t('landing.calc.month.hint', { hours: formatNumber(estimate.hoursPerMonth, locale) })}
      </span>
    </>
  );
  return (
    <div className="flex flex-col gap-3 text-white" aria-live="polite" data-testid="landing.calc.result">
      <Figures
        rows={[
          ['total', formatNumber(estimate.packagesTotal, locale)],
          ['month', month],
        ]}
      />
      {estimate.roundedUp && (
        <p className="text-sm text-gray-200" data-testid="landing.calc.rounded">
          {t('landing.calc.rounded')}
        </p>
      )}
      <Disclosure summary={t('landing.calc.details')} testId="landing.calc.details">
        <Figures
          rows={[
            ['per-agent', formatNumber(estimate.packagesPerAgent, locale)],
            [
              'size',
              t('landing.calc.size.value', {
                cores: formatNumber(estimate.cores, locale),
                memory: gib(estimate.memoryGib),
                disk: gib(estimate.diskGib),
              }),
            ],
            ['hour', formatMoney(estimate.costPerHourUsd, locale)],
            ['day', formatMoney(estimate.costPerDayUsd, locale)],
          ]}
        />
      </Disclosure>
    </div>
  );
}

/** The calculator: the RAM of one agent and the number of agents; the hub answers packages and cost. */
function Calculator({ loaded, onQuery }: { readonly loaded: Loaded; readonly onQuery: (query: Query) => void }) {
  const { t, locale } = useI18n();
  const id = useId();
  const [agentRamGib, setAgentRamGib] = useState<number>(DEFAULT_AGENT_RAM_GIB);
  const [agentsText, setAgentsText] = useState(String(DEFAULT_AGENTS));
  const agents = agentsOf(agentsText);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (agents !== null) onQuery({ agentRamGib, agents });
  };
  return (
    <div className={`flex flex-col gap-6 p-6 ${PANEL}`} data-testid="landing.calc">
      <div className="flex flex-col gap-2">
        <h3 className="text-2xl font-semibold text-white">{t('landing.calc.title')}</h3>
        <p className="leading-relaxed text-gray-200">{t('landing.calc.lead')}</p>
      </div>
      <form className="flex flex-wrap items-end gap-4" onSubmit={submit} noValidate>
        <label className="flex flex-col gap-1 text-sm text-gray-200" htmlFor={`${id}-ram`}>
          {t('landing.calc.ram')}
          <select
            id={`${id}-ram`}
            className={FIELD}
            value={agentRamGib}
            onChange={(event) => setAgentRamGib(Number(event.target.value))}
            data-testid="landing.calc.ram"
          >
            {AGENT_RAM_PRESETS.map((gib) => (
              <option key={gib} value={gib}>
                {t('landing.gib', { amount: formatNumber(gib, locale) })}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-sm text-gray-200" htmlFor={`${id}-agents`}>
          {t('landing.calc.agents')}
          <input
            id={`${id}-agents`}
            className={`${FIELD} w-32`}
            type="number"
            inputMode="numeric"
            min={MIN_AGENTS}
            max={MAX_AGENTS}
            step={1}
            value={agentsText}
            aria-invalid={agents === null}
            aria-describedby={agents === null ? `${id}-invalid` : undefined}
            onChange={(event) => setAgentsText(event.target.value)}
            data-testid="landing.calc.agents"
          />
        </label>
        <button
          type="submit"
          className="inline-flex min-h-11 items-center justify-center rounded bg-dfx-button px-5 font-semibold text-white hover:bg-dfx-button-hover"
          disabled={agents === null}
          data-testid="landing.calc.submit"
        >
          {t('landing.calc.submit')}
        </button>
      </form>
      {agents === null && (
        <p id={`${id}-invalid`} className="text-sm text-white" data-testid="landing.calc.invalid">
          {t('landing.calc.agents.invalid', {
            min: formatNumber(MIN_AGENTS, locale),
            max: formatNumber(MAX_AGENTS, locale),
          })}
        </p>
      )}
      {loaded.state === 'ready' && <Estimate estimate={loaded.offers.estimate} />}
    </div>
  );
}

/** An amount of GiB as the hub names it. */
function useGib(): (amount: number) => string {
  const { t, locale } = useI18n();
  return (amount) => t('landing.gib', { amount: formatNumber(amount, locale) });
}

/**
 * The sizes with their price per hour, as the hub lists them, in the calm table of the app (`ResponsiveTable`: a table
 * from `md`, a card per size below it, at most ten rows - calm pages, criterion C3). It stands on a light panel, the
 * colours the table is made for.
 */
function Sizes({ offers }: { readonly offers: Offers }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  const columns: readonly Column<VmOffer>[] = [
    {
      id: 'cores',
      header: t('landing.offers.cores'),
      cell: (offer) => <span data-testid="landing.offer.cores">{formatNumber(offer.cores, locale)}</span>,
    },
    {
      id: 'memory',
      header: t('landing.offers.memory'),
      cell: (offer) => <span data-testid="landing.offer.memory">{gib(offer.memoryGib)}</span>,
    },
    {
      id: 'disk',
      header: t('landing.offers.disk'),
      cell: (offer) => <span data-testid="landing.offer.disk">{gib(offer.diskGib)}</span>,
    },
    {
      id: 'price',
      header: t('landing.offers.price'),
      align: 'end',
      cell: (offer) => (
        <span className="font-semibold" data-testid="landing.offer.price">
          {formatMoney(offer.pricePerHourUsd, locale)}
        </span>
      ),
    },
  ];
  return (
    <div
      className="flex max-w-3xl flex-col gap-3 rounded-lg bg-white p-4 text-gray-900"
      data-testid="landing.offers.sizes"
    >
      <h3 className="text-xl font-semibold">{t('landing.offers.group')}</h3>
      <ResponsiveTable
        label={t('landing.offers.group')}
        columns={columns}
        rows={offers.offers}
        getKey={(offer) => String(offer.cores)}
        limit={10}
        rowAttributes={(offer) => ({ 'data-testid': 'landing.offer', 'data-cores': offer.cores })}
        testId="landing.offers.table"
      />
    </div>
  );
}

/**
 * The whole Mac mini: its hour and the minimum of one booking, as the hub names them. "As much as an Ubuntu VM with
 * N cores" (KONZEPT E-84 point 10: the hour of the largest VM) is said only while the hub names the same price for
 * both - a comparison of two figures of the answer, nothing computed. The minimum of 24 hours is E-86 point 1.
 */
function MacOfferLine({ mac, largest }: { readonly mac: MacOffer; readonly largest: VmOffer }) {
  const { t, locale } = useI18n();
  const price = formatMoney(mac.perHourUsd, locale);
  return (
    <div className={`flex flex-col gap-2 p-6 ${PANEL}`} data-testid="landing.offers.mac">
      <h3 className="text-xl font-semibold text-white">{t('landing.offers.mac.title')}</h3>
      <p className="leading-relaxed text-gray-200" data-testid="landing.offers.mac.price">
        {mac.perHourUsd === largest.pricePerHourUsd
          ? t('landing.offers.mac.price', { price, cores: formatNumber(largest.cores, locale) })
          : t('landing.offers.mac.price.only', { price })}
      </p>
      <p className="leading-relaxed text-gray-200" data-testid="landing.offers.mac.minimum">
        {t('landing.offers.mac.minimum', {
          hours: formatNumber(mac.minimumHours, locale),
          charge: formatMoney(mac.minimumChargeUsd, locale),
        })}
      </p>
    </div>
  );
}

/** The price message: from the price of one package, how it is billed and that only held time is charged. */
function PriceMessage({ offers }: { readonly offers: Offers }) {
  const { t, locale } = useI18n();
  const smallest = offers.offers[0]!;
  const gib = useGib();
  return (
    <div className="flex max-w-3xl flex-col gap-2" data-testid="landing.offers.message">
      <p className={LEAD} data-testid="landing.offers.from">
        {t('landing.offers.from', {
          price: formatMoney(offers.perPackageHourUsd, locale),
          cores: formatNumber(smallest.cores, locale),
          memory: gib(smallest.memoryGib),
          disk: gib(smallest.diskGib),
        })}
      </p>
      <p className="leading-relaxed text-gray-200" data-testid="landing.offers.billing">
        {TO_THE_SECOND.has(offers.vmBillingGranularity) && `${t('landing.offers.granularity.second')} `}
        {t('landing.offers.held')}
      </p>
      {!offers.charged && (
        <p className="leading-relaxed text-gray-200" data-testid="landing.offers.not-charged">
          {t('landing.offers.not-charged')}
        </p>
      )}
    </div>
  );
}

/** The offers section's content: loads the route at first and again for every calculation. */
export function VmOffers() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [query, setQuery] = useState<Query>({ agentRamGib: DEFAULT_AGENT_RAM_GIB, agents: DEFAULT_AGENTS });
  const [loaded, setLoaded] = useState<Loaded>({ state: 'loading' });
  useEffect(() => {
    // a new calculation keeps the figures shown so far until the hub's answer replaces them
    let current = true;
    void loadOffers(app.anon, query.agentRamGib, query.agents).then((offers) => {
      if (current) setLoaded(offers === null ? { state: 'unavailable' } : { state: 'ready', offers });
    });
    return () => {
      current = false;
    };
  }, [app, query]);
  if (loaded.state !== 'ready') {
    return (
      <p className={LEAD} role="status" data-testid={`landing.offers.${loaded.state}`}>
        {t(`landing.offers.${loaded.state}`)}
      </p>
    );
  }
  return (
    <>
      <PriceMessage offers={loaded.offers} />
      <Sizes offers={loaded.offers} />
      <MacOfferLine mac={loaded.offers.mac} largest={loaded.offers.offers.at(-1)!} />
      <Calculator loaded={loaded} onQuery={setQuery} />
    </>
  );
}
