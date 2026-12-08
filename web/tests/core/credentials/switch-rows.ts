// The newest model switch of a task as the hub serves it (`model_switch` of `GET /v1/tasks/{task}`, KOR-50,
// contracts/changes/TASK-SESSION-FACTS.md) for the tests of the model switch line.
export const SESSION = '0190f000-0000-7000-8000-0000000000e1';
export const TASK = '0190f000-0000-7000-8000-0000000000f1';

export function servedSwitch(fields: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    at: '2026-11-24T13:05:00.000Z',
    session_id: SESSION,
    from_access: 'subscription',
    to_access: 'platform',
    from_model: null,
    to_model: 'deepseek/flash',
    cause: 'exhausted',
    until: '2026-11-24T14:05:00.000Z',
    ...fields,
  };
}
