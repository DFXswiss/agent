// "This passkey cannot open your data" (06-web.md section 3.3; KOR-22, ADR-055): a passkey whose sign-in gave no PRF
// output is not accepted for a new account, as a further passkey or as the new passkey of a recovery. One message for
// all three: what is missing in plain words, at registration the place where the passkey was saved (from its AAGUID),
// the line about what happened, the browsers and places that work and those
// that do not (`PrfPlaces`, the one place of that list), the hint to delete the unusable passkey in the password
// manager, and "Try again with a different passkey".
import '../../core/i18n/lazy/prf-places';
import type { PasskeyPlace } from '../../core/passkey/place';
import { useI18n } from '../i18n';
import { PrfPlaces } from './PrfPlaces';

export interface PrfRequiredProps {
  /** Where the passkey was refused (the line about what happened). */
  readonly context: 'register' | 'add' | 'recover';
  /** Registration only: false if the hub could not free the invitation at once (it does so after 24 h). */
  readonly released?: boolean;
  /** Adding and recovery: false if the refused passkey could not be removed from the account. */
  readonly removed?: boolean;
  /**
   * Registration: where the refused passkey was saved (`passkey/place.ts`), null when the browser did not say; the
   * message names the place and what to do there. Absent: no line about the place.
   */
  readonly place?: PasskeyPlace | null;
  readonly onRetry: () => void;
}

export function PrfRequired({ context, released = true, removed = true, place, onRetry }: PrfRequiredProps) {
  const { t } = useI18n();
  return (
    <section role="alert" className="flex flex-col gap-3" data-testid="prf-required" data-context={context}>
      <h2 className="text-xl font-semibold">{t('passkeys.prf-required.title')}</h2>
      <p className="font-semibold" data-testid="prf-required.why">
        {t('passkeys.prf-required.body')}
      </p>
      {place !== undefined && (
        <p className="font-semibold" data-testid="prf-required.place" data-place={place ?? 'unknown'}>
          {t(`prf-places.place.${place ?? 'unknown'}`)}
        </p>
      )}
      {released ? (
        <p>{t(`passkeys.prf-required.${context}`)}</p>
      ) : (
        <p data-testid="prf-required.later">{t('passkeys.prf-required.later')}</p>
      )}
      {!removed && <p data-testid="prf-required.not-removed">{t('passkeys.prf-required.not-removed')}</p>}
      <PrfPlaces />
      <p className="text-sm text-gray-700">{t('passkeys.prf-required.delete')}</p>
      <button
        type="button"
        className="min-h-11 self-start rounded bg-blue-700 px-4 text-white"
        onClick={onRetry}
        data-testid="prf-required.retry"
      >
        {t('passkeys.prf-required.retry')}
      </button>
    </section>
  );
}
