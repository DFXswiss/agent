// Where a passkey that can open the user's data is created, and where not (06-web.md section 3.3): the one place of the
// browser and provider list (lazily added area `prf-places`), shown by the message after a refused passkey
// (`PrfRequired`) and by the warning before a passkey is created (`PrfWarning`). What works is named only with a vendor
// source; statements without one (Windows Hello, iOS 18.4) are worded as "not reliably" or as a recommendation (KOR-22
// decision 6 and its amendment).
import '../../core/i18n/lazy/prf-places';
import { useI18n } from '../i18n';

export function PrfPlaces() {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-2" data-testid="prf-places">
      <h3 className="font-semibold">{t('prf-places.works')}</h3>
      <ul className="list-disc pl-6" data-testid="prf-places.works">
        <li>{t('prf-places.apple')}</li>
        <li>{t('prf-places.google')}</li>
        <li>{t('prf-places.security-key')}</li>
      </ul>
      <h3 className="font-semibold">{t('prf-places.not')}</h3>
      <ul className="list-disc pl-6" data-testid="prf-places.not">
        <li>{t('prf-places.managers')}</li>
        <li>{t('prf-places.windows')}</li>
        <li>{t('prf-places.chrome-profile')}</li>
      </ul>
      <p>{t('prf-places.choose')}</p>
    </div>
  );
}
