// The monthly prices per tier an organization admin edits (ADR-1164 section 4, 06-web.md section 9.3a): the fields a
// person changed and their save (`usePriceForm`, held by the assumptions page, so closing the editor or opening the
// full list of a provider keeps what was typed), one field (`PriceField`), the form with its save (`PricesForm`) and
// the editor of the assumptions page, one list of fields per provider (`PriceEditor`).
import '../../../../core/i18n/lazy/value';
import { type ReactNode, useId, useState } from 'react';
import {
  priceOf,
  priceText,
  saveValueSettings,
  type StoredSettings,
  type Tier,
  TIERS,
  type ValueAnswer,
  type Written,
} from '../../../../core/costs/value';
import { requestErrorCode } from '../../../../core/requests/client';
import { OVERVIEW_LIMIT } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import { useReason } from '../../../settings/sections/github/reason';
import { useAppEnv } from '../../../shell/context';
import type { CostRead } from '../useCosts';
import { byProvider, ProviderGroup, tierName } from './parts';

const BUTTON = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50';
const FIELD = 'min-h-11 w-32 min-w-0 rounded border bg-white px-2 text-right';

type Prices = Readonly<Record<Tier, string>>;

/** The stored price of each tier as a field's value ('' without one). */
const pricesOf = (stored: StoredSettings): Prices =>
  Object.fromEntries(TIERS.map((tier) => [tier, priceText(stored.prices[tier] ?? null)])) as Prices;

/** The outcome of the last save: what the hub wrote, or the reason it refused. */
type Outcome = { readonly written: Written } | { readonly code: string } | null;

export interface PriceForm {
  /** The ID of the form element its fields belong to. */
  readonly id: string;
  readonly values: Prices;
  /** The tiers whose field holds no price. */
  readonly invalid: readonly Tier[];
  /** The tiers whose field differs from the stored price. */
  readonly changed: readonly Tier[];
  readonly busy: boolean;
  readonly outcome: Outcome;
  readonly set: (tier: Tier, value: string) => void;
  readonly save: () => Promise<void>;
}

/** The fields of the monthly price per tier in US dollars, prefilled with the stored price
 *  (`GET /v1/orgs/{org}/costs/value/settings`); null until it is read. The save sends the tiers whose field changed,
 *  then reads the stored settings and the answer again. */
export function usePriceForm(
  org: string,
  stored: CostRead<StoredSettings>,
  read: CostRead<ValueAnswer>,
): PriceForm | null {
  const { app } = useAppEnv();
  const id = useId();
  // the fields the admin edits; null: the prices as read
  const [edited, setEdited] = useState<Prices | null>(null);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>(null);
  if (stored.answer === null) return null;
  const shown = pricesOf(stored.answer);
  const values = edited ?? shown;
  const changed = TIERS.filter((tier) => values[tier] !== shown[tier]);
  return {
    id,
    values,
    invalid: TIERS.filter((tier) => priceOf(values[tier]) === undefined),
    changed,
    busy,
    outcome,
    set: (tier, value) => {
      setEdited({ ...values, [tier]: value });
      setOutcome(null);
    },
    save: async () => {
      setBusy(true);
      setOutcome(null);
      try {
        const prices = changed.map((tier) => ({ tier, monthlyPriceMicroUsd: priceOf(values[tier]) as number | null }));
        const written = await saveValueSettings(app.tasks, org, { prices });
        setEdited(null);
        setOutcome({ written });
        // the settings and the figures are the hub's: read them again
        stored.reload();
        read.reload();
      } catch (error) {
        setOutcome({ code: requestErrorCode(error) });
      } finally {
        setBusy(false);
      }
    },
  };
}

/** The field of one tier, named by it. */
export function PriceField({ form, tier }: { readonly form: PriceForm; readonly tier: Tier }) {
  const { t } = useI18n();
  const id = useId();
  const invalid = form.invalid.includes(tier);
  return (
    <label
      htmlFor={id}
      className="flex min-h-11 min-w-0 flex-wrap items-center justify-between gap-2 text-sm"
      data-testid="value.prices.tier"
      data-tier={tier}
    >
      {tierName(t, tier)}
      <input
        id={id}
        form={form.id}
        inputMode="decimal"
        className={`${FIELD} ${invalid ? 'border-red-700' : 'border-gray-300'}`}
        value={form.values[tier]}
        placeholder={t('value.prices.placeholder')}
        aria-invalid={invalid}
        disabled={form.busy}
        onChange={(event) => form.set(tier, event.target.value)}
        data-testid={`value.prices.${tier}`}
      />
    </label>
  );
}

/** The form of the prices: its fields (`children`, or fields elsewhere on the page that name its ID), the save and what
 *  came of it. */
export function PricesForm({ form, children }: { readonly form: PriceForm; readonly children?: ReactNode }) {
  const { t } = useI18n();
  const reason = useReason();
  const { invalid, outcome } = form;
  return (
    <form
      id={form.id}
      className="flex min-w-0 flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        void form.save();
      }}
      data-testid="value.prices.form"
    >
      {children}
      {invalid.length > 0 && (
        <p role="alert" className="text-sm text-red-800" data-testid="value.prices.invalid">
          {t('value.prices.invalid')}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-4">
        <button
          type="submit"
          className={BUTTON}
          disabled={form.busy || invalid.length > 0 || form.changed.length === 0}
          data-testid="value.prices.save"
        >
          {t('value.prices.save')}
        </button>
        {outcome !== null && 'written' in outcome && (
          <p role="status" className="text-sm text-gray-700" data-testid="value.prices.saved">
            {t(outcome.written.prices === 0 ? 'value.saved.none' : 'value.saved')}
          </p>
        )}
        {outcome !== null && 'code' in outcome && (
          <p role="alert" className="text-sm text-red-800" data-testid="value.prices.failed" data-code={outcome.code}>
            {t('value.save.failed', { reason: reason(outcome.code) })}
          </p>
        )}
      </div>
    </form>
  );
}

/** The editor of the assumptions page: a list of fields per provider, each with at most ten and the way to its full
 *  list (`allTo`, `ProviderGroup`). */
export function PriceEditor({ form, allTo }: { readonly form: PriceForm; readonly allTo: string }) {
  return (
    <PricesForm form={form}>
      {byProvider(TIERS, (tier) => tier).map(({ provider, items }) => (
        <ProviderGroup key={provider} provider={provider} total={items.length} allTo={allTo} testId="value.prices">
          <div
            className="grid min-w-0 grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3"
            data-calm-list=""
            data-testid={`value.prices.fields.${provider}`}
          >
            {items.slice(0, OVERVIEW_LIMIT).map((tier) => (
              <PriceField key={tier} form={form} tier={tier} />
            ))}
          </div>
        </ProviderGroup>
      ))}
    </PricesForm>
  );
}
