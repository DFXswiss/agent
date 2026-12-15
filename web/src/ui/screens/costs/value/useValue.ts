// What the pages of the AI value overview share (ADR-1164 section 7, 06-web.md section 9.3a): the view in the address
// (`?view=api`; the default view "Subscription value" leaves the address as it is), kept beside the period of the cost
// monitoring (`useCostPeriod`), so a link and a reload open the same view and the sub-pages keep both; and the hub's
// answer for the period, view, list and order, read as the pages of the cost monitoring read theirs (`useReads`: on
// every visit and change, again on the credit badge's interval, when the page is visible again and after a reconnect;
// an answer only for the request it was read for; nothing kept between two visits).
import { useState } from 'react';
import type { CostQuery } from '../../../../core/costs/period';
import {
  readStoredSettings,
  readValue,
  type StoredSettings,
  VALUE_VIEWS,
  type ValueAnswer,
  type ValueScope,
  valueTarget,
  type ValueView,
} from '../../../../core/costs/value';
import { withAddress } from '../../../../core/calm/query';
import { useQueryParam } from '../../../calm/useQuery';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { REFRESH_MS as CREDIT_REFRESH_MS } from '../../../shell/header/billing';
import { useAppEnv } from '../../../shell/context';
import { costsPath } from '../parts';
import type { CostRead } from '../useCosts';
import { useReads, useTasksContext } from '../useCosts';

/** The key of the view in the address. */
export const VIEW_KEY = 'view';

/** The address of the overview of `org`. */
export const valuePath = (org: string): string => `${costsPath(org)}/value`;

export interface ValueViewState {
  readonly view: ValueView;
  readonly setView: (view: ValueView) => void;
}

/** The view of the page in its address (module comment). */
export function useValueView(): ValueViewState {
  const [value, set] = useQueryParam(VIEW_KEY);
  const view = (VALUE_VIEWS as readonly string[]).includes(value) ? (value as ValueView) : VALUE_VIEWS[0];
  return { view, setView: (next) => set(next === VALUE_VIEWS[0] ? null : next) };
}

/** The query of an address on another page of the overview: the period `search` with the view. */
export const viewSearch = (search: string, view: ValueView): string =>
  withAddress({ search, hash: '' }, { [VIEW_KEY]: view === VALUE_VIEWS[0] ? null : view }).search;

/** The answer for `query` in `view` (`scope`: the first rows of each list, or every row of one list in `sort`). */
export function useValueRead(
  org: string,
  query: CostQuery | null,
  view: ValueView,
  scope: ValueScope = 'top',
  sort: string | null = null,
): CostRead<ValueAnswer> {
  const context = useTasksContext();
  const { app } = useAppEnv();
  const target = query === null ? null : valueTarget(org, query, view, scope, sort);
  const [round, setRound] = useState(0);
  // "Reload" and a save keep the figures of the same request shown until the new ones are read
  const { state, again } = useReads(context, target, round, true, readValue);
  useFreshReload(app.store, again, CREDIT_REFRESH_MS);
  const failure = state.error;
  return {
    answer: state.value,
    error: failure?.code ?? null,
    refused: failure?.refused ?? null,
    reload: () => setRound((old) => old + 1),
  };
}

/** The stored settings of `org` (the prices per tier and the tier of each subscription), read only for an admin
 *  (`admin`; a member is refused by the hub and never asks), on every visit and again after every save (`reload`,
 *  which keeps the settings shown until the new ones are read). */
export function useStoredSettings(org: string, admin: boolean): CostRead<StoredSettings> {
  const context = useTasksContext();
  const [round, setRound] = useState(0);
  const { state } = useReads(context, admin ? org : null, round, true, readStoredSettings);
  return {
    answer: state.value,
    error: state.error?.code ?? null,
    refused: null,
    reload: () => setRound((old) => old + 1),
  };
}
