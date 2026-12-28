// The addresses of the devices of an organization (06-web.md section 7.3): the page with the newest ten of each list,
// the list pages it leads to, and the page of one device with its VMs.
import { addressWith } from '../../../core/calm/query';

/** The key of the list page that chooses the retired devices, and its value. */
export const STATE_KEY = 'state';
export const RETIRED_STATE = 'retired';
/** The key of the page of one device that shows one of its VMs alone. */
export const VM_KEY = 'vm';

export const devicesPath = (org: string): string => `/o/${encodeURIComponent(org)}/devices`;
export const allDevicesPath = (org: string): string => `${devicesPath(org)}/all`;
export const retiredDevicesPath = (org: string): string =>
  addressWith(allDevicesPath(org), { [STATE_KEY]: RETIRED_STATE });
export const deviceInvitesPath = (org: string): string => `${devicesPath(org)}/invites`;
/** The page of one device, or of one VM on it (`vm`). */
export const devicePath = (org: string, device: string, vm: string | null = null): string =>
  addressWith(`${devicesPath(org)}/${encodeURIComponent(device)}`, { [VM_KEY]: vm });
