// One device of an organization, the page `/o/:org/devices/:device` below the page "Devices" (06-web.md section 7.3):
// its card with the first ten VMs of the user's workgroups on it, each opening its sessions and their work VMs, and one
// link with the hub's number to the list page of every VM (`DeviceVmsScreen.tsx`). It is the detail of the device
// table's dialog (`DeviceDetail.tsx`) with the VMs always in sight.
import '../../../core/i18n/lazy/devices';
import { useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { Page, PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import { BUTTON } from '../members/ActionDialog';
import { DeviceDialogs, DeviceGone, DevicesClosed, HubFailure, useDeviceOrg, useOneDevice } from './device-org';
import { DeviceDetail } from './DeviceDetail';
import { deviceName } from './parts';
import { devicesPath } from './paths';

export function DeviceScreen() {
  const { org, device } = useParams() as { readonly org: string; readonly device: string };
  const { t } = useI18n();
  const view = useDeviceOrg(org);
  const { row, retired, code } = useOneDevice(view, device);
  const context = useMemo(() => ({ ...view.context, whole: true }), [view.context]);
  if (view.state === null || !view.member) return <DevicesClosed view={view} />;
  // the dialogs stay: what the retirement of this device affected is shown once the device is gone
  if (row === null)
    return (
      <>
        <DeviceGone retired={retired} />
        <DeviceDialogs view={view} />
      </>
    );
  const back = (
    <Link className={BUTTON} to={devicesPath(org)} data-testid="devices.device.back">
      {t('devices.title')}
    </Link>
  );
  return (
    <Page head={<PageHead title={deviceName(t, row)} tools={back} />} testId="devices.device">
      <HubFailure code={code} />
      <div className="min-w-0 rounded-lg border border-gray-200 bg-white">
        <DeviceDetail key={device} org={org} row={row} context={context} />
      </div>
      <DeviceDialogs view={view} />
    </Page>
  );
}
