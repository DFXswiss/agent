// U-WEB-core-session-binding (ADR-791): the provider family and model a session is bound to, tolerant of hubs that do
// not send `binding` and of a session that has not reported its model access yet.
import { describe, expect, it } from 'vitest';
import { binding } from '../../../src/core/sessions/binding';
import type { SessionEntry } from '../../../src/core/store/slices/tasks';
import { SUBSCRIPTIONS } from '../../../src/core/subscriptions/kinds';

const entry = (fields: Record<string, unknown>): SessionEntry =>
  ({
    row: { session_id: 's', state: 'working', ...fields },
    transitions: [],
    estimatedAt: null,
  }) as unknown as SessionEntry;

describe('binding', () => {
  it('reports nothing without a row or without a binding (older hub, a session not bound yet)', () => {
    expect(binding(null)).toBeNull();
    expect(binding(undefined)).toBeNull();
    expect(binding({ row: null } as unknown as SessionEntry)).toBeNull();
    expect(binding(entry({}))).toBeNull();
    expect(binding(entry({ binding: null }))).toBeNull();
  });

  it('reports the family and the model, or the family default', () => {
    expect(binding(entry({ binding: { family: 'openrouter', model_id: 'vendor/model-1' } }))).toEqual({
      family: 'openrouter',
      modelId: 'vendor/model-1',
      label: undefined,
    });
    expect(binding(entry({ binding: { family: 'claude', model_id: null } }))).toEqual({
      family: 'claude',
      modelId: null,
      label: null,
    });
    for (const family of ['openai', 'google'])
      expect(binding(entry({ binding: { family, model_id: 'model-2' } }))).toEqual({ family, modelId: 'model-2' });
  });

  it.each(SUBSCRIPTIONS)('carries the name the hub sends with a model of $family', ({ family }) => {
    const found = binding(entry({ binding: { family, model_id: 'model-2', model_label: 'Model 2' } }));
    expect(found).toEqual({ family, modelId: 'model-2', label: 'Model 2' });
  });

  it('ignores a malformed family or model', () => {
    for (const family of ['other', '', 3, null, undefined])
      expect(binding(entry({ binding: { family, model_id: null } }))).toBeNull();
    for (const model of ['', ' model', 7, undefined])
      expect(binding(entry({ binding: { family: 'claude', model_id: model } }))).toBeNull();
    expect(binding(entry({ binding: 'claude' }))).toBeNull();
  });
});
