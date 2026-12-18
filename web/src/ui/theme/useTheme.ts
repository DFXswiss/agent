// The theme on the page (06-web.md section 12.3a; ADR-906 section 10, work package WM-04): the look of the person's
// choice (`core/theme/theme.ts`) is the attribute `data-theme` of the document's root, which the stylesheet's dark
// set of tokens answers to, and the browser's `theme-color`. The look applies on every hub, whatever its switch
// `work_management` says (owner decision of 2026-12-18): with the switch off the hub names no choice
// (`core/theme/theme.ts`), so the look follows the device. No look is applied while a page that keeps its own look is
// shown (`ownLook.tsx`: the landing page, and the dark page of a
// task's text protocol only while it is in full screen; in the page frame the frame keeps the theme and only the
// protocol box is dark, since pull request #1014 of 2026-12-12): no look is applied to the document, so its canvas,
// the scheme of its scroll bar and the browser's `theme-color` are those of before as well.
// Before the hub's configuration is read (the start loader, the blocking error pages) nothing is applied either.
import { useEffect, useSyncExternalStore } from 'react';
import type { PlatformConfig } from '../../core/config/check';
import type { Store } from '../../core/store';
import { type Look, lookOf, THEME_COLOR } from '../../core/theme/theme';
import { useStore } from '../hooks/useStore';
import { useOwnLookShown } from './ownLook';

export const DARK_QUERY = '(prefers-color-scheme: dark)';

const device = (): MediaQueryList | null =>
  typeof window.matchMedia === 'function' ? window.matchMedia(DARK_QUERY) : null;

function watchDevice(notify: () => void): () => void {
  const list = device();
  if (list === null) return () => undefined;
  list.addEventListener('change', notify);
  return () => list.removeEventListener('change', notify);
}

/** Whether the device asks for a dark page; follows a change. Without `matchMedia` it does not. */
export function useDeviceDark(): boolean {
  return useSyncExternalStore(watchDevice, () => device()?.matches === true);
}

/** The look to apply once the hub's configuration `config` is read, on every hub whatever its feature switches; null
 *  before that and while a page that keeps its own look is shown. */
export function useLook(config: PlatformConfig | null, store: Store): Look | null {
  const choice = useStore((state) => state.session.theme, store);
  const dark = useDeviceDark();
  const own = useOwnLookShown();
  return config !== null && !own ? lookOf(choice, dark) : null;
}

/** Puts `look` on the document: `data-theme` of its root (absent for null) and the browser's `theme-color`. */
export function applyLook(look: Look | null, page: Document = document): void {
  const root = page.documentElement;
  if (look === null) delete root.dataset.theme;
  else root.dataset.theme = look;
  page.querySelector('meta[name="theme-color"]')?.setAttribute('content', THEME_COLOR[look ?? 'light']);
}

/** Keeps the document in the look of `useLook`. */
export function useAppliedTheme(config: PlatformConfig | null, store: Store): void {
  const look = useLook(config, store);
  useEffect(() => applyLook(look), [look]);
}

function watchRoot(notify: () => void): () => void {
  const observer = new MutationObserver(notify);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  return () => observer.disconnect();
}

/** The look the document's root carries (`''`: none applied); for a part that draws with colours it reads from the
 *  stylesheet and must draw again when they change (`ui/charts/colors.ts`). */
export function useRootLook(): string {
  return useSyncExternalStore(watchRoot, () => document.documentElement.dataset.theme ?? '');
}
