// U-WEB-monitoring (06-web.md sections 7.6 and 9): the state of a VM in words, the same on the monitoring pages and on the
// platform overview; a state the client does not know has one word of its own, never its code.
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { VM_STATES, vmStateKey } from '../../../src/core/monitoring/vm-state';

describe('the state of a VM in words', () => {
  it('has a name for every state it knows and one word for every other', () => {
    expect(VM_STATES.map(vmStateKey)).toEqual(VM_STATES.map((state) => `monitoring.vm-state.${state}`));
    expect(vmStateKey('running')).toBe('monitoring.vm-state.running');
    expect(vmStateKey('hibernating')).toBe('monitoring.vm-state.other');
  });

  it('reads the state `pool` of an older runner as another state: there is no warm pool', async () => {
    await import('../../../src/core/i18n/lazy/monitoring');
    expect(VM_STATES).not.toContain('pool');
    expect(createI18n('en').t(vmStateKey('pool'))).toBe('Another state');
    expect(createI18n('de').t(vmStateKey('pool'))).toBe('Anderer Zustand');
  });
});
