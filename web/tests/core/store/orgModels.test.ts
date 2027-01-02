// U-WEB-org-models-slice (ADR-5092): the live frame `org_models` says that the hub stored the model list of an
// organization anew for the person; the slice counts it per organization and keeps nothing it carries.
import { expect, it } from 'vitest';
import frame from '../../../../contracts/fixtures/ws/sse/frame/valid/org-models.json';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

it('counts the frames per organization, as the frame of the contract names it', () => {
  const store = createStore();
  expect(store.getState().orgModels).toEqual({});
  const { data } = frame as { data: { org_id: string; computed_at: string } };
  expect(applyFrame(store, 'org_models', data, 0)).toBe(1);
  expect(applyFrame(store, 'org_models', { ...data, computed_at: '2027-01-01T12:01:00.000Z' }, 0)).toBe(1);
  applyFrame(store, 'org_models', { org_id: 'other', computed_at: data.computed_at }, 0);
  expect(store.getState().orgModels).toEqual({ [data.org_id]: 2, other: 1 });
});

it('changes nothing for a frame that names no organization', () => {
  const store = createStore();
  for (const data of [null, {}, { org_id: 7 }, { org_id: '' }, { computed_at: '2027-01-01T12:00:00.000Z' }]) {
    applyFrame(store, 'org_models', data, 0);
  }
  expect(store.getState().orgModels).toEqual({});
});
