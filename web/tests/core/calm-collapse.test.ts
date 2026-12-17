// U-WEB-collapse-lock (06-web.md section 12.3c): the state a collapsible monitoring section shows and the locks that
// pin it, kept per user in this browser's preferences.
import { describe, expect, it, vi } from 'vitest';
import { collapseLocksKey, Prefs, type PrefStorage } from '../../src/core/account/prefs';
import {
  choiceAfterUnlock,
  choiceOf,
  deviceSection,
  isPin,
  orgSection,
  prefsCollapseLocks,
  shownOpen,
} from '../../src/core/calm/collapse';
import { countsNeedAttention, type OverviewCounts } from '../../src/core/subscriptions/overview-view';

function memory(): PrefStorage & { readonly map: Map<string, string> } {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => void map.set(key, value),
    removeItem: (key) => void map.delete(key),
  };
}

describe('the state a section shows', () => {
  it('follows its pin first, then the choice, then the automatic state', () => {
    expect(shownOpen('open', false, false)).toBe(true);
    expect(shownOpen('closed', true, true)).toBe(false);
    expect(shownOpen(null, false, true)).toBe(false);
    expect(shownOpen(null, true, false)).toBe(true);
    expect(shownOpen(null, null, true)).toBe(true);
    expect(shownOpen(null, null, false)).toBe(false);
  });

  it('keeps a choice only where it differs from the automatic state', () => {
    expect(choiceOf(true, true)).toBeNull();
    expect(choiceOf(false, false)).toBeNull();
    expect(choiceOf(false, true)).toBe(false);
    expect(choiceOf(true, false)).toBe(true);
  });

  it('opens by itself after unlocking while there is a warning, else keeps the pinned state', () => {
    expect(choiceAfterUnlock('closed', true)).toBeNull();
    expect(choiceAfterUnlock('open', true)).toBeNull();
    expect(choiceAfterUnlock('open', false)).toBe(true);
    expect(choiceAfterUnlock('closed', false)).toBe(false);
  });

  it('names the sections of an organization and of a device apart', () => {
    expect(orgSection('org-1', 'monitoring.capacity')).toBe('o:org-1:monitoring.capacity');
    expect(orgSection('org-2', 'monitoring.capacity')).not.toBe(orgSection('org-1', 'monitoring.capacity'));
    expect(deviceSection('dev-1', 'values')).toBe('d:dev-1:values');
    expect(isPin('open')).toBe(true);
    expect(isPin('closed')).toBe(true);
    expect(isPin('true')).toBe(false);
    expect(isPin(null)).toBe(false);
  });
});

describe('the locks of a user in the preferences', () => {
  it('pins, lists and unpins a section and tells every listener', () => {
    const storage = memory();
    const prefs = new Prefs(storage);
    const locks = prefsCollapseLocks(prefs, 'user-a');
    const listener = vi.fn();
    const stop = locks.subscribe(listener);
    expect(locks.pin('subscriptions.charts')).toBeNull();
    locks.setPin('subscriptions.charts', 'open');
    locks.setPin('o:org-1:monitoring.capacity', 'closed');
    expect(locks.pin('subscriptions.charts')).toBe('open');
    expect(locks.pin('o:org-1:monitoring.capacity')).toBe('closed');
    expect(JSON.parse(storage.map.get(collapseLocksKey('user-a'))!)).toEqual({
      'subscriptions.charts': 'open',
      'o:org-1:monitoring.capacity': 'closed',
    });
    expect(listener).toHaveBeenCalledTimes(2);
    locks.setPin('subscriptions.charts', null);
    locks.setPin('o:org-1:monitoring.capacity', null);
    expect(locks.pin('subscriptions.charts')).toBeNull();
    // nothing locked: the entry is gone
    expect(storage.map.has(collapseLocksKey('user-a'))).toBe(false);
    stop();
    locks.setPin('subscriptions.charts', 'open');
    expect(listener).toHaveBeenCalledTimes(4);
  });

  it('keeps the locks of two users of the same browser apart, also across a reload', () => {
    const storage = memory();
    prefsCollapseLocks(new Prefs(storage), 'user-a').setPin('subscriptions.charts', 'open');
    // a reload: a new page with the same storage
    const again = new Prefs(storage);
    expect(prefsCollapseLocks(again, 'user-a').pin('subscriptions.charts')).toBe('open');
    expect(prefsCollapseLocks(again, 'user-b').pin('subscriptions.charts')).toBeNull();
    expect(collapseLocksKey('user-a')).toBe('agent-platform.collapse-locks.user-a');
  });

  it('reads a malformed or foreign entry as no lock, and a refusing storage as empty', () => {
    const storage = memory();
    storage.map.set(collapseLocksKey('user-a'), JSON.stringify({ a: 'yes', b: 1, c: 'closed' }));
    const locks = prefsCollapseLocks(new Prefs(storage), 'user-a');
    expect(locks.pin('a')).toBeNull();
    expect(locks.pin('b')).toBeNull();
    expect(locks.pin('c')).toBe('closed');
    storage.map.set(collapseLocksKey('user-a'), '{broken');
    expect(locks.pin('c')).toBeNull();
    const refusing: PrefStorage = {
      getItem: () => {
        throw new Error('denied');
      },
      setItem: () => {
        throw new Error('denied');
      },
      removeItem: () => {
        throw new Error('denied');
      },
    };
    const none = prefsCollapseLocks(new Prefs(refusing), 'user-a');
    expect(() => none.setPin('c', 'open')).not.toThrow();
    expect(none.pin('c')).toBeNull();
    expect(prefsCollapseLocks(new Prefs(null), 'user-a').pin('c')).toBeNull();
  });
});

describe('the warning that opens the sections of the subscriptions', () => {
  const counts = (workspace: { counted: number; usable: number } | null, asking: number): OverviewCounts =>
    ({ all: 3, view: 0, asking, workspace }) as unknown as OverviewCounts;

  it('is the red of "Usable now" or "Action needed", nothing else', () => {
    expect(countsNeedAttention(counts({ counted: 3, usable: 2 }, 0))).toBe(false);
    expect(countsNeedAttention(counts({ counted: 3, usable: 0 }, 0))).toBe(true);
    // nothing counted is no warning (the figure shows a dash)
    expect(countsNeedAttention(counts({ counted: 0, usable: 0 }, 0))).toBe(false);
    expect(countsNeedAttention(counts(null, 0))).toBe(false);
    expect(countsNeedAttention(counts(null, 1))).toBe(true);
    expect(countsNeedAttention(counts({ counted: 3, usable: 3 }, 2))).toBe(true);
  });
});
