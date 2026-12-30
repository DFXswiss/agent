// The former page `/o/:org/pulls` showed several lists at once, so one of its addresses may name choices of more than one
// of them (ADR-1516 section 15, `OnePullsPage`). It opens one list page, and the choices of the other lists go along in
// the history entry (`location.state`): the list page offers each as a link, so none is dropped without a word.
import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { isPlainObject } from '../../../core/encoding/json';
import { useI18n } from '../../i18n';

/** The lists an address may name beside the one it opens: every open pull request, and the linked open ones. */
const TITLES = { open: 'pulls.every.all.title', all: 'pulls.one.summary.open' } as const;

export interface FormerList {
  readonly list: keyof typeof TITLES;
  /** The address of its list page with its choices. */
  readonly to: string;
}

/** The history entry that hands `former` on. */
export const formerState = (former: readonly FormerList[]): unknown => (former.length === 0 ? null : { former });

const isFormer = (value: unknown): value is FormerList =>
  isPlainObject(value) &&
  typeof value.list === 'string' &&
  Object.hasOwn(TITLES, value.list) &&
  typeof value.to === 'string' &&
  /^\/(?!\/)/.test(value.to);

const formerOf = (state: unknown): readonly FormerList[] =>
  isPlainObject(state) && Array.isArray(state.former) ? state.former.filter(isFormer) : [];

/** The links to the lists the opened address named as well; nothing for every other address. They stay while the list is
 *  open, also after a filter changed its address and after a reload: a change of the address hands the entry's state on
 *  (`calm/useQuery.ts`). */
export function FormerLists() {
  const { t } = useI18n();
  const { state } = useLocation();
  const [former] = useState(() => formerOf(state));
  return (
    <>
      {former.map(({ list, to }) => (
        <Link
          key={list}
          className="inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to={to}
          data-testid="pulls.former"
          data-list={list}
        >
          {t('pulls.one.former', { list: t(TITLES[list]) })}
        </Link>
      ))}
    </>
  );
}
