import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, beforeAll } from 'vitest';
import { LOCALES, loadErrorTexts } from '../../src/core/i18n';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { lazyScreensWanted } from './lazy-screens';
import { FakeResizeObserver } from './resize-observer';

// Screens are separate chunks in the build (src/ui/lazy/screen.tsx); the tests render them synchronously. A file that
// renders none says so and loads none (`lazy-screens.ts`): loading them all is the whole client, in the file's worker.
beforeAll(() => (lazyScreensWanted() ? preloadScreens() : undefined));
// The error texts are lazy chunks too, loaded by the start (src/ui/app/boot.tsx); the tests render them at once.
beforeAll(() => Promise.all(LOCALES.map((locale) => loadErrorTexts(locale))));
// jsdom has no ResizeObserver (a chart refits when its space changes)
globalThis.ResizeObserver ??= FakeResizeObserver as unknown as typeof ResizeObserver;
afterEach(() => cleanup());
