// The prices of the page `/offers` (KONZEPT E-84 point 8, ADR-1085 D14): the price message, the sizes of a VM the
// route offers with their price per hour (`ResponsiveTable`, at most ten rows), the whole Mac mini with its hour
// (E-84 point 10), its minimum whenever the hub names minimum hours, and, only while the hub switch
// `mac_booking` is on, the booking by the workgroup (E-86), otherwise the Mac of a task or session (ADR-325) - and
// the calculator for a number of autonomous agents, whose need the route rounds up to the next size offered: its
// heading open, its fields and result closed until they are asked for (`Disclosure`, calm pages C2), the result as the
// figures of an `Overview`, its breakdown closed again until it is asked for. "Billed to the second" is said of the
// Ubuntu VMs only, never of the Mac, and only while the route names a unit of a second or finer. Every figure is the
// answer of the public hub route (`offers.ts`); the page formats it and computes nothing (rule E-58). While the route
// does not answer, or answers something else, the section shows a neutral notice instead of any figure.
import { type FormEvent, useEffect, useId, useState } from 'react';
import { formatMoney, formatNumber } from '../../../core/i18n/format';
import { Disclosure } from '../../calm/Disclosure';
import { Info, InfoRow } from '../../calm/Info';
import { Overview } from '../../calm/Overview';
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

const PANEL = 'flex flex-col gap-4 rounded-lg border border-gray-200 bg-white p-4';
const FIELD = 'min-h-11 rounded border border-gray-300 bg-white px-4';
const BUTTON = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50';

type Loaded =
  | { readonly state: 'loading' }
  | { readonly state: 'ready'; readonly offers: Offers }
  | { readonly state: 'unavailable' };

interface Query {
  readonly agentRamGib: number;
  readonly agents: number;
}

/** An amount of GiB as the hub names it. */
function useGib(): (amount: number) => string {
  const { t, locale } = useI18n();
  return (amount) => t('offers.gib', { amount: formatNumber(amount, locale) });
}

/** The value of a figure of the estimate, with its own test id (`offers.calc.<id>`). */
function figure(id: string, text: string) {
  return <span data-testid={`offers.calc.${id}`}>{text}</span>;
}

/**
 * The figures the hub calculated for the chosen agents: the packages in total and the cost per month at once, with
 * the note when the route rounded up; the breakdown (per agent, the VM per agent, per hour and per day) is closed
 * until it is asked for.
 */
function Estimate({ estimate }: { readonly estimate: VmEstimate }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  const size = t('offers.calc.size.value', {
    cores: formatNumber(estimate.cores, locale),
    memory: gib(estimate.memoryGib),
    disk: gib(estimate.diskGib),
  });
  return (
    <div className="flex flex-col gap-4" aria-live="polite" data-testid="offers.calc.result">
      <Overview
        testId="offers.calc.summary"
        figures={[
          {
            id: 'total',
            label: t('offers.calc.total'),
            value: figure('total', formatNumber(estimate.packagesTotal, locale)),
          },
          {
            id: 'month',
            label: t('offers.calc.month'),
            value: figure('month', formatMoney(estimate.costPerMonthUsd, locale)),
            hint: t('offers.calc.month.hint', { hours: formatNumber(estimate.hoursPerMonth, locale) }),
          },
        ]}
      />
      {estimate.roundedUp && (
        <p className="text-sm text-gray-700" data-testid="offers.calc.rounded">
          {t('offers.calc.rounded')}
        </p>
      )}
      <Disclosure summary={t('offers.calc.details')} testId="offers.calc.details">
        <Overview
          testId="offers.calc.breakdown"
          figures={[
            {
              id: 'per-agent',
              label: t('offers.calc.per-agent'),
              value: figure('per-agent', formatNumber(estimate.packagesPerAgent, locale)),
            },
            { id: 'size', label: t('offers.calc.size'), value: figure('size', size) },
            {
              id: 'hour',
              label: t('offers.calc.hour'),
              value: figure('hour', formatMoney(estimate.costPerHourUsd, locale)),
            },
            {
              id: 'day',
              label: t('offers.calc.day'),
              value: figure('day', formatMoney(estimate.costPerDayUsd, locale)),
            },
          ]}
        />
      </Disclosure>
    </div>
  );
}

/**
 * The calculator: the RAM of one agent and the number of agents; the hub answers packages and cost. Its heading stands
 * open, its fields and figures are closed until they are asked for (calm pages C2, C6); the chosen values live here, so
 * they stay when it is closed and opened again.
 */
function Calculator({ offers, onQuery }: { readonly offers: Offers; readonly onQuery: (query: Query) => void }) {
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
    <section className={PANEL} aria-labelledby={`${id}-title`} data-testid="offers.calc">
      <InfoRow
        info={
          <Info topic={t('offers.calc.title')} testId="offers.calc.info">
            {t('offers.calc.lead')}
          </Info>
        }
      >
        <h3 id={`${id}-title`} className="text-lg font-semibold">
          {t('offers.calc.title')}
        </h3>
      </InfoRow>
      <Disclosure summary={t('offers.calc.open')} testId="offers.calc.disclosure">
        <div className="flex flex-col gap-4">
          <form className="flex flex-wrap items-end gap-4" onSubmit={submit} noValidate>
            <label className="flex flex-col gap-1 text-sm" htmlFor={`${id}-ram`}>
              {t('offers.calc.ram')}
              <select
                id={`${id}-ram`}
                className={FIELD}
                value={agentRamGib}
                onChange={(event) => setAgentRamGib(Number(event.target.value))}
                data-testid="offers.calc.ram"
              >
                {AGENT_RAM_PRESETS.map((gib) => (
                  <option key={gib} value={gib}>
                    {t('offers.gib', { amount: formatNumber(gib, locale) })}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-sm" htmlFor={`${id}-agents`}>
              {t('offers.calc.agents')}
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
                data-testid="offers.calc.agents"
              />
            </label>
            <button type="submit" className={BUTTON} disabled={agents === null} data-testid="offers.calc.submit">
              {t('offers.calc.submit')}
            </button>
          </form>
          {agents === null && (
            <p id={`${id}-invalid`} className="text-sm text-red-800" data-testid="offers.calc.invalid">
              {t('offers.calc.agents.invalid', {
                min: formatNumber(MIN_AGENTS, locale),
                max: formatNumber(MAX_AGENTS, locale),
              })}
            </p>
          )}
          <Estimate estimate={offers.estimate} />
        </div>
      </Disclosure>
    </section>
  );
}

/** The sizes with their price per hour, as the hub lists them, in the calm table of the app (at most ten rows). */
function Sizes({ offers }: { readonly offers: Offers }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  const columns: readonly Column<VmOffer>[] = [
    {
      id: 'cores',
      header: t('offers.cores'),
      cell: (offer) => <span data-testid="offers.offer.cores">{formatNumber(offer.cores, locale)}</span>,
    },
    {
      id: 'memory',
      header: t('offers.memory'),
      cell: (offer) => <span data-testid="offers.offer.memory">{gib(offer.memoryGib)}</span>,
    },
    {
      id: 'disk',
      header: t('offers.disk'),
      cell: (offer) => <span data-testid="offers.offer.disk">{gib(offer.diskGib)}</span>,
    },
    {
      id: 'price',
      header: t('offers.price'),
      align: 'end',
      cell: (offer) => (
        <span className="font-semibold" data-testid="offers.offer.price">
          {formatMoney(offer.pricePerHourUsd, locale)}
        </span>
      ),
    },
  ];
  return (
    <section className="flex flex-col gap-2" aria-labelledby="offers-sizes" data-testid="offers.sizes">
      <h3 id="offers-sizes" className="text-lg font-semibold">
        {t('offers.sizes')}
      </h3>
      <ResponsiveTable
        label={t('offers.sizes')}
        columns={columns}
        rows={offers.offers}
        getKey={(offer) => String(offer.cores)}
        limit={10}
        rowAttributes={(offer) => ({ 'data-testid': 'offers.offer', 'data-cores': offer.cores })}
        testId="offers.table"
      />
    </section>
  );
}

/**
 * The whole Mac mini: its hour, as the hub names it - "as much as an Ubuntu VM with N cores" (E-84 point 10: the hour
 * of the largest VM) only while the hub names the same price for both, a comparison of two figures of the answer -
 * and how it is held: while the hub switch `mac_booking` is on, booked by the workgroup and shared by its agents
 * (E-86); otherwise held by one task or session (ADR-325). The minimum shows whenever the hub names minimum hours,
 * as the hub charges them: while the switch is on once per booking, at least 24 hours (ADR-1106 sections 1 and 4),
 * while it is off once per assignment (12-billing.md section 2).
 */
function MacOfferLine({ mac, largest }: { readonly mac: MacOffer; readonly largest: VmOffer }) {
  const { t, locale } = useI18n();
  const price = formatMoney(mac.perHourUsd, locale);
  return (
    <section className={PANEL} aria-labelledby="offers-mac" data-testid="offers.mac">
      <h3 id="offers-mac" className="text-lg font-semibold">
        {t('offers.mac.title')}
      </h3>
      <p data-testid="offers.mac.price">
        {mac.perHourUsd === largest.pricePerHourUsd
          ? t('offers.mac.price', { price, cores: formatNumber(largest.cores, locale) })
          : t('offers.mac.price.only', { price })}
      </p>
      {mac.booking ? (
        <p className="text-gray-700" data-testid="offers.mac.booking">
          {t('offers.mac.booking')}
        </p>
      ) : (
        <p className="text-gray-700" data-testid="offers.mac.task">
          {t('offers.mac.task')}
        </p>
      )}
      {mac.minimumHours > 0 && (
        <p className="text-gray-700" data-testid="offers.mac.minimum">
          {t(mac.booking ? 'offers.mac.minimum' : 'offers.mac.task.minimum', {
            hours: formatNumber(mac.minimumHours, locale),
            charge: formatMoney(mac.minimumChargeUsd, locale),
          })}
        </p>
      )}
    </section>
  );
}

/** The price message: from the price of one package, how it is billed and that only held time is charged. */
function PriceMessage({ offers }: { readonly offers: Offers }) {
  const { t, locale } = useI18n();
  const smallest = offers.offers[0]!;
  const gib = useGib();
  return (
    <div className="flex flex-col gap-1" data-testid="offers.message">
      <p className="text-lg" data-testid="offers.from">
        {t('offers.from', {
          price: formatMoney(offers.perPackageHourUsd, locale),
          cores: formatNumber(smallest.cores, locale),
          memory: gib(smallest.memoryGib),
          disk: gib(smallest.diskGib),
        })}
      </p>
      <p className="text-gray-700" data-testid="offers.billing">
        {TO_THE_SECOND.has(offers.vmBillingGranularity) && `${t('offers.granularity.second')} `}
        {t('offers.held')}
      </p>
      {!offers.charged && (
        <p className="text-gray-700" data-testid="offers.not-charged">
          {t('offers.not-charged')}
        </p>
      )}
    </div>
  );
}

/** The prices: loads the route at first and again for every calculation. */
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
      <p role="status" data-testid={`offers.${loaded.state}`}>
        {t(`offers.${loaded.state}`)}
      </p>
    );
  }
  return (
    <>
      <PriceMessage offers={loaded.offers} />
      <Sizes offers={loaded.offers} />
      <MacOfferLine mac={loaded.offers.mac} largest={loaded.offers.offers.at(-1)!} />
      <Calculator offers={loaded.offers} onQuery={setQuery} />
    </>
  );
}
