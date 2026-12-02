// The warning before a passkey is created for a new account (06-web.md section 3.3): when this browser says it does
// not pass the PRF extension on (`prfSupport`, `getClientCapabilities`), the registration would fail at gesture 2, so
// the page says so before the passkey exists, names the browsers and places that work (`PrfPlaces`) and still lets the
// user try. Otherwise (pending, supported, cannot tell) a one-line hint names the places to save the passkey in: with
// Chrome the place decides (Google Password Manager or iCloud Keychain, not the Chrome profile, an extension or Windows
// Hello before the Windows 11 update of February 2026), which no browser reports in advance.
import { useEffect, useState } from 'react';
import '../../core/i18n/lazy/prf-places';
import { prfSupport, type PrfSupport } from '../../core/passkey/capabilities';
import { useI18n } from '../i18n';
import { PrfPlaces } from './PrfPlaces';

export interface PrfWarningProps {
  /** The check; default the page's `PublicKeyCredential.getClientCapabilities()`. */
  readonly check?: () => Promise<PrfSupport>;
}

export function PrfWarning({ check = prfSupport }: PrfWarningProps) {
  const { t } = useI18n();
  const [support, setSupport] = useState<PrfSupport | null>(null);
  useEffect(() => {
    let live = true;
    void check().then((answer) => {
      if (live) setSupport(answer);
    });
    return () => {
      live = false;
    };
  }, [check]);
  if (support !== 'unsupported') {
    // the browser forwards PRF or cannot tell: whether the passkey delivers it depends on the place where it is saved
    return (
      <p role="note" className="rounded border border-gray-300 p-3 text-sm" data-testid="prf-hint">
        {t('prf-places.hint')}
      </p>
    );
  }
  return (
    <section
      role="note"
      className="flex flex-col gap-2 rounded border border-amber-600 bg-amber-50 p-3"
      data-testid="prf-warning"
    >
      <h3 className="font-semibold">{t('prf-places.warning.title')}</h3>
      <p>{t('prf-places.warning.body')}</p>
      <PrfPlaces />
      <p className="text-sm text-gray-700">{t('prf-places.warning.anyway')}</p>
    </section>
  );
}
