import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, beforeAll } from 'vitest';
import { LOCALES, loadErrorTexts } from '../../src/core/i18n';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { FakeResizeObserver } from './resize-observer';

// Screens are separate chunks in the build (src/ui/lazy/screen.tsx); the tests render them synchronously.
beforeAll(() => preloadScreens());
// The error texts are lazy chunks too, loaded by the start (src/ui/app/boot.tsx); the tests render them at once.
beforeAll(() => Promise.all(LOCALES.map((locale) => loadErrorTexts(locale))));
// jsdom has no ResizeObserver (a chart refits when its space changes)
globalThis.ResizeObserver ??= FakeResizeObserver as unknown as typeof ResizeObserver;
afterEach(() => cleanup());
