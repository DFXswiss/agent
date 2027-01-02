// The state of a VM in words, for the monitoring tree and the platform overview alike (06-web.md sections 7.6 and 9.1).

/** The states of a VM the catalog names (`monitoring.vm-state.*`), as the filters by state offer them. */
export const VM_STATES = ['assigning', 'running', 'stopping', 'stopped', 'deleted'] as const;

/** The catalog key of a VM's state in words; any other state is named as "another state", never shown as its code. */
export const vmStateKey = (state: string): string =>
  `monitoring.vm-state.${(VM_STATES as readonly string[]).includes(state) ? state : 'other'}`;
