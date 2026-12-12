// U-WEB-core-theme (06-web.md section 12.3a; ADR-906 section 10, work package WM-04): the person's theme as the hub
// answers it, and the look it stands for.
import { describe, expect, it } from 'vitest';
import { createStore } from '../../../src/core/store';
import { setTheme } from '../../../src/core/store/slices/session';
import { isTheme, lookOf, settingsTheme, THEME_COLOR, THEMES } from '../../../src/core/theme/theme';

describe('the theme of a person', () => {
  it('knows exactly the three choices of the hub', () => {
    expect(THEMES).toEqual(['system', 'light', 'dark']);
    expect(THEMES.every(isTheme)).toBe(true);
    for (const other of ['auto', 'Dark', '', null, undefined, 1, true, ['dark']]) expect(isTheme(other)).toBe(false);
  });

  it('reads the theme of the settings, and none from a hub that names none', () => {
    expect(settingsTheme({ settings: { theme: 'dark' } })).toBe('dark');
    expect(settingsTheme({ settings: { theme: 'system' } })).toBe('system');
    // a hub with work management switched off, an older hub, a malformed answer
    expect(settingsTheme({ settings: { locale: 'de' } })).toBeNull();
    expect(settingsTheme({ settings: { theme: 'sepia' } })).toBeNull();
    expect(settingsTheme({ settings: 'dark' })).toBeNull();
    expect(settingsTheme({})).toBeNull();
    expect(settingsTheme(null)).toBeNull();
  });

  it('follows the device until the person chose, and then the choice', () => {
    expect(lookOf(null, false)).toBe('light');
    expect(lookOf(null, true)).toBe('dark');
    expect(lookOf('system', false)).toBe('light');
    expect(lookOf('system', true)).toBe('dark');
    expect(lookOf('light', true)).toBe('light');
    expect(lookOf('dark', false)).toBe('dark');
  });

  it('names a browser theme colour per look', () => {
    expect(Object.keys(THEME_COLOR)).toEqual(['light', 'dark']);
    expect(THEME_COLOR.light).toBe('#ffffff');
  });

  it('keeps the theme in the session slice, null until the hub named it', () => {
    const store = createStore();
    expect(store.getState().session.theme).toBeNull();
    setTheme(store, 'dark');
    expect(store.getState().session.theme).toBe('dark');
    const before = store.getState().session;
    setTheme(store, 'dark');
    expect(store.getState().session).toBe(before);
    setTheme(store, null);
    expect(store.getState().session.theme).toBeNull();
  });
});
