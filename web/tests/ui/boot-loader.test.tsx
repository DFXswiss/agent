import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { BootLoader } from '../../src/ui/app/BootLoader';
import { I18nProvider } from '../../src/ui/i18n';

const originalMatchMedia = window.matchMedia;

function loader(locale: 'de' | 'en') {
  return render(
    <I18nProvider value={createI18n(locale)}>
      <BootLoader />
    </I18nProvider>,
  );
}

function smilStubs() {
  const pauseDescriptor = Object.getOwnPropertyDescriptor(SVGSVGElement.prototype, 'pauseAnimations');
  const timeDescriptor = Object.getOwnPropertyDescriptor(SVGSVGElement.prototype, 'setCurrentTime');
  const pauseAnimations = vi.fn();
  const setCurrentTime = vi.fn();
  Object.defineProperty(SVGSVGElement.prototype, 'pauseAnimations', { configurable: true, value: pauseAnimations });
  Object.defineProperty(SVGSVGElement.prototype, 'setCurrentTime', { configurable: true, value: setCurrentTime });
  return {
    pauseAnimations,
    setCurrentTime,
    restore: () => {
      if (pauseDescriptor === undefined)
        delete (SVGSVGElement.prototype as unknown as { pauseAnimations?: () => void }).pauseAnimations;
      else Object.defineProperty(SVGSVGElement.prototype, 'pauseAnimations', pauseDescriptor);
      if (timeDescriptor === undefined)
        delete (SVGSVGElement.prototype as unknown as { setCurrentTime?: (seconds: number) => void }).setCurrentTime;
      else Object.defineProperty(SVGSVGElement.prototype, 'setCurrentTime', timeDescriptor);
    },
  };
}

afterEach(() => {
  if (originalMatchMedia === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
  else window.matchMedia = originalMatchMedia;
});

describe('BootLoader', () => {
  it('uses the active English and German catalog labels', () => {
    const view = loader('en');
    expect(screen.getByRole('status', { name: 'Loading' })).toBeInTheDocument();
    view.rerender(
      <I18nProvider value={createI18n('de')}>
        <BootLoader />
      </I18nProvider>,
    );
    expect(screen.getByRole('status', { name: 'Wird geladen' })).toBeInTheDocument();
  });

  it('gives the mark a length as its height, never "auto", which the browser refuses for an svg attribute', () => {
    loader('en');
    const mark = screen.getByTestId('boot.loader.mark');
    // 136 wide at the viewBox's 552:178, so the browser logs no "attribute height: Expected length" error
    expect(mark.getAttribute('width')).toBe('136');
    expect(mark.getAttribute('height')).toMatch(/^[0-9]+$/);
    expect(Math.round((136 * 178) / 552)).toBe(Number(mark.getAttribute('height')));
  });

  it('does not pause the loader without matchMedia', () => {
    const stubs = smilStubs();
    try {
      delete (window as { matchMedia?: unknown }).matchMedia;
      loader('en');
      expect(stubs.pauseAnimations).not.toHaveBeenCalled();
      expect(stubs.setCurrentTime).not.toHaveBeenCalled();
    } finally {
      stubs.restore();
    }
  });

  it('does not pause the loader when reduced motion is not requested', () => {
    const stubs = smilStubs();
    try {
      window.matchMedia = vi.fn(() => ({ matches: false }) as MediaQueryList);
      loader('en');
      expect(stubs.pauseAnimations).not.toHaveBeenCalled();
      expect(stubs.setCurrentTime).not.toHaveBeenCalled();
    } finally {
      stubs.restore();
    }
  });

  it('pauses the loader on its first frame when reduced motion is requested', () => {
    const stubs = smilStubs();
    try {
      window.matchMedia = vi.fn(() => ({ matches: true }) as MediaQueryList);
      loader('en');
      expect(window.matchMedia).toHaveBeenCalledWith('(prefers-reduced-motion: reduce)');
      expect(stubs.pauseAnimations).toHaveBeenCalledOnce();
      expect(stubs.setCurrentTime).toHaveBeenCalledExactlyOnceWith(0);
    } finally {
      stubs.restore();
    }
  });
});
