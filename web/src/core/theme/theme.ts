// The theme of the web client (06-web.md section 12.3a; ADR-906 section 10, work package WM-04). A person's choice is
// a setting of the person at the hub (`settings.theme` of `GET /v1/me`, written with `PUT /v1/me/settings`): `light`,
// `dark`, or `system`, which follows the device and is what a person has who chose nothing. The client holds no
// choice of its own - nothing in a build or in the browser's storage (KONZEPT E-50) - so the look follows the device
// until the hub's answer names the choice.
//
// The look applies, and the choice is shown, sent and stored, on every hub whatever its switch `work_management` says
// (owner decisions of 2026-12-18, `ui/theme/useTheme.ts`); a hub from before the theme sends no `theme`, and the look
// then follows the device.
import { isRecord } from '../registry';

export const THEMES = ['system', 'light', 'dark'] as const;
export type ThemeChoice = (typeof THEMES)[number];

/** What the pages are drawn in. */
export type Look = 'light' | 'dark';

export const isTheme = (value: unknown): value is ThemeChoice => (THEMES as readonly unknown[]).includes(value);

/** The theme of the settings in a `GET /v1/me` body, null when the hub names none (or something else). */
export function settingsTheme(profile: Readonly<Record<string, unknown>> | null): ThemeChoice | null {
  const settings = profile?.settings;
  return isRecord(settings) && isTheme(settings.theme) ? settings.theme : null;
}

/** The look of a choice: `light` and `dark` are themselves; `system` and no choice yet follow the device. */
export function lookOf(choice: ThemeChoice | null, deviceDark: boolean): Look {
  if (choice === 'light' || choice === 'dark') return choice;
  return deviceDark ? 'dark' : 'light';
}

/** The surface of each look as the browser's `theme-color` (the token `surface` of `theme/tokens.ts`). */
export const THEME_COLOR: Readonly<Record<Look, string>> = { light: '#ffffff', dark: '#111b2e' };
