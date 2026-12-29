// The addresses of the devices of an organization (06-web.md section 7.3): the page with the newest ten of each list,
// the list pages it leads to, the page of one device and the list page of its VMs.
import { addressWith } from '../../../core/calm/query';

/** The key of the list page that chooses the retired devices, and its value. */
export const STATE_KEY = 'state';
export const RETIRED_STATE = 'retired';
/** The key of the list page of a device's VMs that shows one of them alone. */
export const VM_KEY = 'vm';
/** The key of the list page of the work VMs of one session on that VM. */
export const SESSION_KEY = 'session';

export const devicesPath = (org: string): string => `/o/${encodeURIComponent(org)}/devices`;
export const allDevicesPath = (org: string): string => `${devicesPath(org)}/all`;
export const retiredDevicesPath = (org: string): string =>
  addressWith(allDevicesPath(org), { [STATE_KEY]: RETIRED_STATE });
export const deviceInvitesPath = (org: string): string => `${devicesPath(org)}/invites`;
/** The page of one device. */
export const devicePath = (org: string, device: string): string => `${devicesPath(org)}/${encodeURIComponent(device)}`;
/** The list page of the VMs of a device, of one VM with its sessions (`vm`), or of one session with its work VMs. */
export const deviceVmsPath = (org: string, device: string, vm: string | null, session: string | null = null): string =>
  addressWith(`${devicePath(org, device)}/vms`, { [VM_KEY]: vm, [SESSION_KEY]: session });
