// The bodies of `browser.action` and `browser.state` (13-work-vm.md section 13.5): every field present and valid, no
// other field; a masked password stays as stored; the former picture fields of an older stored action are left out.
import { describe, expect, it } from 'vitest';
import {
  BROWSER_REASONS,
  BROWSER_STATES,
  LEGACY_FIELDS,
  parseBrowserAction,
  parseBrowserState,
} from '../../../src/core/browser/shape';
import { action, legacyAction, state } from './world';

describe('browser.action', () => {
  it('accepts a valid action without picture and keeps a masked password as stored', () => {
    expect(parseBrowserAction(action(1))).toEqual(action(1));
    const typed = action(2, { tool: 'browser_type', action: 'type', text: '••••' });
    expect(parseBrowserAction(typed)?.text).toBe('••••');
    expect(
      parseBrowserAction(action(4, { ok: false, error: 'timeout', notice: 'Dialog accepted', target: null })),
    ).not.toBeNull();
  });

  it('reads an older stored action like any other one, without its former picture fields, whatever they hold', () => {
    expect(LEGACY_FIELDS).toEqual(['image', 'image_omitted']);
    const stored = legacyAction(1);
    expect(parseBrowserAction(stored)).toEqual(action(1));
    // the stored body itself stays as it is
    expect(stored).toHaveProperty('image');
    expect(parseBrowserAction(legacyAction(3, { image: null, image_omitted: 'too_large' }))).toEqual(action(3));
    expect(parseBrowserAction(legacyAction(5, { image: 'anything', image_omitted: 7 }))).toEqual(action(5));
    expect(parseBrowserAction(action(6, { image: null }))).toEqual(action(6));
    // the other fields are still checked
    expect(parseBrowserAction(legacyAction(7, { seq: 0 }))).toBeNull();
    expect(parseBrowserAction(legacyAction(8, { extra: 1 }))).toBeNull();
  });

  it.each([
    ['extra field', { extra: 1 }],
    ['browser id', { browser_id: 'br-XYZ' }],
    ['tool', { tool: 'click' }],
    ['seq', { seq: 0 }],
    ['empty action', { action: '' }],
    ['tab', { tab: 64 }],
    ['ok', { ok: 'yes' }],
    ['time', { at: 'yesterday' }],
    ['text', { text: 'x'.repeat(1025) }],
  ])('refuses a wrong %s', (_name, overrides) => {
    expect(parseBrowserAction(action(1, overrides))).toBeNull();
  });

  it('refuses a missing field', () => {
    const { url: _url, ...rest } = action(1);
    expect(parseBrowserAction(rest)).toBeNull();
    expect(parseBrowserAction(null)).toBeNull();
    expect(parseBrowserAction('browser.action')).toBeNull();
  });
});

describe('browser.state', () => {
  it('accepts every state and reason, an implicit start without operation and a starting state without VM', () => {
    for (const name of BROWSER_STATES) expect(parseBrowserState(state({ state: name }))).not.toBeNull();
    for (const reason of BROWSER_REASONS) expect(parseBrowserState(state({ state: 'closed', reason }))).not.toBeNull();
    const starting = state({
      state: 'starting',
      implicit: true,
      operation_id: null,
      workvm_id: null,
      url: null,
      ready_ms: null,
      opened_at: null,
    });
    expect(parseBrowserState(starting)).toEqual(starting);
  });

  it.each([
    ['state', { state: 'gone' }],
    ['reason', { reason: 'bored' }],
    ['idle', { idle_seconds: 59 }],
    ['operation', { operation_id: 'op' }],
    ['VM', { workvm_id: 'vm-1' }],
    ['implicit', { implicit: null }],
    ['extra field', { extra: true }],
  ])('refuses a wrong %s', (_name, overrides) => {
    expect(parseBrowserState(state(overrides))).toBeNull();
  });
});
