// What the overview `/subscriptions` and the list `/subscriptions/all` share: the switch "Fable" with its key in the
// address, the key of the waiting ones and "Add subscription".
import { useCallback } from 'react';
import { Link } from 'react-router-dom';
import { useQueryParam } from '../../calm/useQuery';
import { useTexts } from '../../subscriptions/texts';

export const LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline';
/** The key of the switch "Fable" in the address. */
export const FABLE_KEY = 'fable';
/** The key of the waiting ones in the address of the list: exactly the ones that ask for a login or a check. */
export const WAITING_KEY = 'waiting';

/** The switch "Fable" of the address (ADR-091 section 3a): off, no Fable information; on, everything as if only Fable
 *  were used. */
export function useFable(): readonly [boolean, (on: boolean) => void] {
  const [value, setValue] = useQueryParam(FABLE_KEY);
  const set = useCallback((on: boolean) => setValue(on ? '1' : null), [setValue]);
  return [value === '1', set];
}

/** The switch "Fable" (ADR-091 section 3a). */
export function FableSwitch({ fable, onFable }: { readonly fable: boolean; readonly onFable: (on: boolean) => void }) {
  const { t } = useTexts();
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm text-gray-700">
      <input
        type="checkbox"
        checked={fable}
        onChange={(event) => onFable(event.target.checked)}
        className="h-4 w-4"
        data-testid="subscriptions.fable"
      />
      {t('subscriptions.fable')}
    </label>
  );
}

/** Adding one or several is the form of the page "Manage subscriptions", its one place (rule E-61, ADR-642). */
export function AddLink() {
  const { t } = useTexts();
  return (
    <Link className={LINK} to="/subscriptions/manage" data-testid="subscriptions.add">
      {t('subscriptions.add')}
    </Link>
  );
}
