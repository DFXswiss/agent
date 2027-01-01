// U-WEB-platform-alerts (core part, ADR-4754): the parsing of `GET /v1/platform/alerts` in the hub's order, the oldest
// evaluation among its rows, the key of a row, and that an answer out of form is refused.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { ALERT_REASONS, ALERT_STATES, alertKey, loadAlerts, parseAlerts } from '../../../src/core/platform/alerts';
import { WEB_DIR } from '../../helpers';

interface Row {
  readonly rule: string;
  readonly severity: string;
}
interface Contract {
  readonly $defs: {
    readonly alert: {
      readonly properties: {
        readonly state: { readonly enum: readonly string[] };
        readonly reason: { readonly anyOf: readonly { readonly enum?: readonly string[] }[] };
      };
    };
  };
}

const contract = (name: string): unknown => JSON.parse(readFileSync(join(WEB_DIR, '../contracts', name), 'utf8'));
const basic = contract('fixtures/api/platform-alerts.response/valid/basic.json') as { readonly alerts: readonly Row[] };
const response = contract('api/platform-alerts.response.json') as Contract;

const row = (over: Record<string, unknown> = {}) => ({ ...basic.alerts[0]!, ...over });

describe('the alert rules of the platform', () => {
  it("are read in the hub's order", async () => {
    const asked: string[] = [];
    const request = async (method: string, target: string) => {
      asked.push(`${method} ${target}`);
      return basic;
    };
    const { alerts, evaluated } = await loadAlerts({ client: { request } as never });
    expect(asked).toEqual(['GET /v1/platform/alerts']);
    expect(alerts.map(({ rule }) => rule)).toEqual(basic.alerts.map(({ rule }) => rule));
    expect(alerts.map(({ critical }) => critical)).toEqual(basic.alerts.map((item) => item.severity === 'critical'));
    expect(evaluated).not.toBeNull();
    expect(new Set(alerts.map(alertKey)).size).toBe(alerts.length);
  });

  it('count from the oldest evaluation among them', () => {
    const older = { evaluated_at: '2026-12-31T08:00:00.000Z', stale_at: '2026-12-31T08:02:30.000Z' };
    const newer = { evaluated_at: '2026-12-31T09:00:00.000Z', stale_at: '2026-12-31T09:02:30.000Z' };
    const { alerts, evaluated } = parseAlerts({ alerts: [row(newer), row(older)] });
    expect(evaluated).toEqual({
      evaluatedAt: Date.parse(older.evaluated_at),
      staleAt: Date.parse(older.stale_at),
    });
    // and each of them until its own end
    expect(alerts.map(({ staleAt }) => staleAt)).toEqual([newer, older].map(({ stale_at }) => Date.parse(stale_at)));
    expect(parseAlerts({ alerts: [] })).toEqual({ alerts: [], evaluated: null });
  });

  it('know the states and reasons of the contract', () => {
    const { state, reason } = response.$defs.alert.properties;
    expect([...ALERT_STATES].sort()).toEqual([...state.enum].sort());
    expect([...ALERT_REASONS]).toEqual(reason.anyOf.flatMap((kind) => kind.enum ?? []));
  });

  it.each([
    ['no object', null],
    ['no list', { alerts: {} }],
    ['a row that is none', { alerts: ['x'] }],
    ['a rule without a name', { alerts: [row({ rule: 1 })] }],
    ['no title', { alerts: [row({ title: null })] }],
    ['an unknown severity', { alerts: [row({ severity: 'info' })] }],
    ['labels that are no texts', { alerts: [row({ labels: { device: 1 } })] }],
    ['a device name that is no text', { alerts: [row({ device_name: 1 })] }],
    ['an unknown state', { alerts: [row({ state: 'fine' })] }],
    ['an unknown reason', { alerts: [row({ reason: 'other' })] }],
    ['no time', { alerts: [row({ since: 'x' })] }],
    ['no end of the evaluation', { alerts: [row({ stale_at: null })] }],
  ])('refuse %s', (_name, body) => {
    expect(() => parseAlerts(body)).toThrow(expect.objectContaining({ code: 'unavailable' }));
  });
});
