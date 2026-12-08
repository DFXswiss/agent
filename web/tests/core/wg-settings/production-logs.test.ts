// The answers of `GET`/`PUT /v1/workgroups/{wg}/logs` as the web client checks them (ADR-775 section 3).
import { describe, expect, it } from 'vitest';
import { RequestError } from '../../../src/core/requests/client';
import { parseLogs, setLogsRelease } from '../../../src/core/wg-settings/productionLogs';

const QUERY = {
  operation_id: 'o',
  attempt: 1,
  task_id: 't',
  session_id: 's',
  owner_id: 'u',
  triggered_by: null,
  query: 'q',
  start: 'a',
  end: 'b',
  limit: 1,
  direction: 'backward',
  outcome: null,
  entries: null,
  started_at: 'c',
  finished_at: null,
};
const VIEW = { released: false, set_by: null, set_at: null, configured: true, queries: [QUERY] };

const refused = (body: unknown) => {
  expect(() => parseLogs(body)).toThrow(RequestError);
};

describe('production logs answers', () => {
  it('reads a complete answer', () => {
    expect(parseLogs(VIEW)).toEqual({
      released: false,
      setBy: null,
      setAt: null,
      configured: true,
      nextBefore: null,
      queries: [
        {
          operationId: 'o',
          attempt: 1,
          taskId: 't',
          sessionId: 's',
          ownerId: 'u',
          triggeredBy: null,
          query: 'q',
          start: 'a',
          end: 'b',
          limit: 1,
          direction: 'backward',
          outcome: null,
          entries: null,
          startedAt: 'c',
          finishedAt: null,
        },
      ],
    });
    expect(
      parseLogs({ ...VIEW, next_before: 'n', queries: [{ ...QUERY, entries: 2, outcome: 'ok' }] }).nextBefore,
    ).toBe('n');
  });

  it('refuses answers outside the contract', () => {
    refused(null);
    refused({ ...VIEW, configured: 'yes' });
    refused({ ...VIEW, queries: {} });
    refused({ ...VIEW, next_before: 5 });
    refused({ ...VIEW, released: 'no' });
    refused({ ...VIEW, set_by: 5 });
    refused({ ...VIEW, set_at: 5 });
    refused({ ...VIEW, queries: ['x'] });
    for (const change of [
      { query: 5 },
      { direction: 5 },
      { started_at: 5 },
      { attempt: -1 },
      { limit: 1.5 },
      { triggered_by: 5 },
      { outcome: 5 },
      { finished_at: 5 },
      { entries: 'many' },
    ]) {
      refused({ ...VIEW, queries: [{ ...QUERY, ...change }] });
    }
  });

  it('refuses a change answer outside the contract', async () => {
    const client = { request: async () => 'no' };
    await expect(setLogsRelease({ client } as never, 'w', true)).rejects.toThrow(RequestError);
  });
});
