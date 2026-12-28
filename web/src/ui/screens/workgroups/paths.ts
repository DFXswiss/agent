// The address of the outdated VMs of a workgroup (06-web.md section 7.2): the list page the row of a workgroup and the
// confirmation of "Switch now" lead to, with the filters they set.
import { type AddressChanges, addressWith } from '../../../core/calm/query';

/** The keys of the filters of the list page: one VM, and what is listed of it. */
export const VM_KEY = 'vm';
export const KIND_KEY = 'kind';

/** What holds a VM, the paused sessions that move along, and the sessions that continue without its state. */
export const VM_KINDS = ['held', 'moves', 'without'] as const;
export type VmKind = (typeof VM_KINDS)[number];

export const workgroupsPath = (org: string): string => `/o/${encodeURIComponent(org)}/workgroups`;
export const outdatedVmsPath = (org: string, wg: string, filters: AddressChanges = {}): string =>
  addressWith(`${workgroupsPath(org)}/${encodeURIComponent(wg)}/vms`, filters);
