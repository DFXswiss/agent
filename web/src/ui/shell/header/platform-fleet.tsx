// Header link to the platform overview of devices and VMs (06-web.md section 7.6): rendered only for platform admins,
// whose verified platform log grants the role `operator` or `inviter` (06-web.md section 1.2).
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { usePlatformAdmin } from '../../screens/platform-fleet/usePlatformAdmin';

export function PlatformFleetLink() {
  const { t } = useI18n();
  if (usePlatformAdmin() !== true) return null;
  return (
    <Link className="flex min-h-11 items-center underline" to="/platform/fleet" data-testid="shell.platform-fleet">
      {t('platform-fleet.link')}
    </Link>
  );
}

export const headerItem = { id: 'platform-fleet', order: 81, slot: 'footer', Component: PlatformFleetLink };
