// The web's registry of the subscription kinds (`core/subscriptions/kinds.ts`) against its source, the contract file
// `contracts/subscriptions/kinds.json` (ADR-3383). No kind is typed here: they all come from the contract file.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { KINDS } from '../../../src/core/crypto/credential';
import {
  API_KEY_KINDS,
  isSubscriptionKind,
  SUBSCRIPTION_KINDS,
  SUBSCRIPTIONS,
  subscriptionOf,
} from '../../../src/core/subscriptions/kinds';
import { WEB_DIR } from '../../helpers';

interface Registry {
  readonly kinds: readonly Readonly<Record<string, string>>[];
}

const registry = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/subscriptions/kinds.json'), 'utf8')) as Registry;

describe('the subscription kinds', () => {
  it('are those of the contract file, in its order', () => {
    expect(SUBSCRIPTIONS).toEqual(registry.kinds);
    expect(SUBSCRIPTION_KINDS).toEqual(registry.kinds.map((entry) => entry.kind));
    expect(API_KEY_KINDS).toEqual(registry.kinds.map((entry) => entry.api_key_kind));
  });

  it.each(SUBSCRIPTIONS)('finds the entry of $kind', (entry) => {
    expect(subscriptionOf(entry.kind)).toBe(entry);
    expect(isSubscriptionKind(entry.kind)).toBe(true);
    expect(isSubscriptionKind(entry.api_key_kind)).toBe(false);
  });

  it('are kinds of credential records, each with the API key of its provider', () => {
    expect(KINDS).toEqual(expect.arrayContaining([...SUBSCRIPTION_KINDS, ...API_KEY_KINDS]));
    expect(new Set(KINDS).size).toBe(KINDS.length);
  });
});
