// The prices of the public page (KONZEPT E-83, ADR-1085 D14): the price message, the sizes of a VM the route offers
// with their price per hour in one compact table, the whole Mac mini with its hour and the 24-hour minimum of a
// booking, and the calculator for a number of autonomous agents, whose need the route rounds up to the next size
// offered. "Billed to the second" is said of the Ubuntu VMs only, never of the Mac. Every figure is the answer of the
// public hub route (`offers.ts`); the page formats it and computes nothing (rule E-58). While the route does not answer, or answers
// something else, the section shows a neutral notice instead of any figure.
import { type FormEvent, useEffect, useId, useState } from 'react';
import { formatMoney, formatNumber } from '../../../core/i18n/format';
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
  type VmEstimate,
  type VmOffer,
} from './offers';

const PANEL = 'rounded-lg border border-dfx-line bg-dfx-panel';
const LEAD = 'text-lg font-light leading-relaxed text-gray-200';
/** A column header of the sizes: a long German word ("Arbeitsspeicher") breaks inside a narrow phone column. */
const HEAD = 'hyphens-auto break-words px-3 py-2 text-left text-xs font-normal text-gray-200';
const CELL = 'border-t border-dfx-line px-3 py-2 text-left text-white';
const FIELD = 'min-h-11 rounded border border-dfx-line bg-dfx-navy px-3 text-white';
/**
 * The most sizes one table shows: the sizes the route offers (today five) stand in one compact table; a longer answer
 * would be split, so no list of the page has more than ten rows (calm pages, criterion C3).
 */
export const SIZES_PER_TABLE = 10;

/** The sizes in tables of at most `SIZES_PER_TABLE`, in the order of the answer. */
export function groupsOf(offers: readonly VmOffer[]): VmOffer[][] {
  const groups: VmOffer[][] = [];
  for (let start = 0; start < offers.length; start += SIZES_PER_TABLE) {
    groups.push(offers.slice(start, start + SIZES_PER_TABLE));
  }
  return groups;
}

type Loaded =
  | { readonly state: 'loading' }
  | { readonly state: 'ready'; readonly offers: Offers }
  | { readonly state: 'unavailable' };

interface Query {
  readonly agentRamGib: number;
  readonly agents: number;
}

/** The figures the hub calculated for the chosen agents. */
function Estimate({ estimate }: { readonly estimate: VmEstimate }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  const rows = [
    ['per-agent', formatNumber(estimate.packagesPerAgent, locale)],
    [
      'size',
      t('landing.calc.size.value', {
        cores: formatNumber(estimate.cores, locale),
        memory: gib(estimate.memoryGib),
        disk: gib(estimate.diskGib),
      }),
    ],
    ['total', formatNumber(estimate.packagesTotal, locale)],
    ['hour', formatMoney(estimate.costPerHourUsd, locale)],
    ['day', formatMoney(estimate.costPerDayUsd, locale)],
    ['month', formatMoney(estimate.costPerMonthUsd, locale)],
  ] as const;
  return (
    <dl className="grid gap-3 sm:grid-cols-2" aria-live="polite" data-testid="landing.calc.result">
      {rows.map(([id, value]) => (
        <div key={id} className="flex flex-col gap-1">
          <dt className="text-sm text-gray-200">{t(`landing.calc.${id}`)}</dt>
          <dd className="text-lg font-semibold text-white" data-testid={`landing.calc.${id}`}>
            {value}
            {id === 'size' && estimate.roundedUp && (
              <span className="block text-sm font-normal text-gray-200" data-testid="landing.calc.rounded">
                {t('landing.calc.rounded')}
              </span>
            )}
            {id === 'month' && (
              <span className="block text-sm font-normal text-gray-200">
                {t('landing.calc.month.hint', { hours: formatNumber(estimate.hoursPerMonth, locale) })}
              </span>
            )}
          </dd>
        </div>
      ))}
    </dl>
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

/** An amount of GiB as the hub names it; a neutral text while the hub names none (no device reports its memory). */
function useGib(): (amount: number | null) => string {
  const { t, locale } = useI18n();
  return (amount) =>
    amount === null ? t('landing.offers.memory.unknown') : t('landing.gib', { amount: formatNumber(amount, locale) });
}

/** The sizes with their price per hour, as the hub lists them; the largest gets the whole VM memory of the device. */
function Sizes({ offers }: { readonly offers: Offers }) {
  const { t, locale } = useI18n();
  const gib = useGib();
  return (
    <div className="flex flex-col gap-3">
      <div className="grid max-w-3xl gap-6" data-testid="landing.offers.sizes">
        {groupsOf(offers.offers).map((group) => (
          <table
            key={group[0]!.cores}
            className={`w-full border-separate border-spacing-0 text-sm ${PANEL}`}
            data-testid="landing.offers.group"
          >
            <caption className="pb-2 text-left font-semibold text-white">{t('landing.offers.group')}</caption>
            <thead>
              <tr>
                <th scope="col" className={HEAD}>
                  {t('landing.offers.cores')}
                </th>
                <th scope="col" className={HEAD}>
                  {t('landing.offers.memory')}
                </th>
                <th scope="col" className={HEAD}>
                  {t('landing.offers.disk')}
                </th>
                <th scope="col" className={`${HEAD} text-right`}>
                  {t('landing.offers.price')}
                </th>
              </tr>
            </thead>
            <tbody>
              {group.map((offer) => (
                <tr key={offer.cores} data-testid="landing.offer" data-cores={offer.cores}>
                  <th scope="row" className={`${CELL} font-semibold`} data-testid="landing.offer.cores">
                    {formatNumber(offer.cores, locale)}
                  </th>
                  <td className={CELL} data-testid="landing.offer.memory">
                    {gib(offer.memoryGib)}
                  </td>
                  <td className={CELL} data-testid="landing.offer.disk">
                    {gib(offer.diskGib)}
                  </td>
                  <td className={`${CELL} text-right font-semibold`} data-testid="landing.offer.price">
                    {formatMoney(offer.pricePerHourUsd, locale)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      </div>
      <p className="text-sm leading-relaxed text-gray-200" data-testid="landing.offers.whole-device">
        {t('landing.offers.whole-device', { cores: formatNumber(offers.offers.at(-1)!.cores, locale) })}
      </p>
    </div>
  );
}

/** The whole Mac mini: its hour (that of the largest VM, owner rule E-83) and the minimum of one booking, as the hub
 *  names them. */
function MacOfferLine({ mac, largest }: { readonly mac: MacOffer; readonly largest: VmOffer }) {
  const { t, locale } = useI18n();
  return (
    <div className={`flex flex-col gap-2 p-6 ${PANEL}`} data-testid="landing.offers.mac">
      <h3 className="text-xl font-semibold text-white">{t('landing.offers.mac.title')}</h3>
      <p className="leading-relaxed text-gray-200" data-testid="landing.offers.mac.price">
        {t('landing.offers.mac.price', {
          price: formatMoney(mac.perHourUsd, locale),
          cores: formatNumber(largest.cores, locale),
        })}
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
        {offers.vmBillingGranularity === 'second' && `${t('landing.offers.granularity.second')} `}
        {t('landing.offers.held')}
      </p>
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
      {loaded.offers.mac !== null && <MacOfferLine mac={loaded.offers.mac} largest={loaded.offers.offers.at(-1)!} />}
      <Calculator loaded={loaded} onQuery={setQuery} />
    </>
  );
}
