// U-WEB-credentials (KOR-50, ADR-081 section 5): the newest model switch of a task as the hub names it
// (`model_switch` of `GET /v1/tasks/{task}`); a malformed one counts as none.
import { describe, expect, it } from 'vitest';
import { modelSwitch } from '../../../src/core/credentials/switches';
import { SESSION, servedSwitch } from './switch-rows';

describe('model switches', () => {
  it('reads the switch the hub names', () => {
    expect(modelSwitch(servedSwitch())).toEqual({
      at: Date.parse('2026-11-24T13:05:00.000Z'),
      sessionId: SESSION,
      fromAccess: 'subscription',
      toAccess: 'platform',
      fromModel: null,
      toModel: 'deepseek/flash',
      cause: 'exhausted',
      until: Date.parse('2026-11-24T14:05:00.000Z'),
    });
    expect(modelSwitch(servedSwitch({ until: null, cause: 'released', session_id: null }))).toMatchObject({
      until: null,
      sessionId: null,
    });
    for (const broken of [
      null,
      'switch',
      servedSwitch({ at: null }),
      servedSwitch({ at: 'soon' }),
      servedSwitch({ session_id: 5 }),
      servedSwitch({ from_access: '' }),
      servedSwitch({ to_access: 3 }),
      servedSwitch({ cause: null }),
      servedSwitch({ cause: 'later' }),
      servedSwitch({ from_access: 'auto' }),
      servedSwitch({ to_access: 'other' }),
      servedSwitch({ from_model: 5 }),
      servedSwitch({ to_model: '' }),
      servedSwitch({ until: 'soon' }),
      servedSwitch({ until: 5 }),
    ]) {
      expect(modelSwitch(broken)).toBeNull();
    }
  });
});
