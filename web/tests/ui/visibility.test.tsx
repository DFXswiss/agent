// U-WEB-ui (ADR-1191, the hidden tabs of 2026-12-19): in a browser `onceShown` waits while the tab is hidden and runs
// once when it is shown, `subscribeVisibility` follows every change until it ends, and `usePageShown` follows the tab.
import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { onceShown, pageHidden, subscribeVisibility } from '../../src/core/net/visibility';
import { usePageShown } from '../../src/ui/hooks/usePageShown';

const visibility = (state: 'visible' | 'hidden') =>
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
const change = (state: 'visible' | 'hidden') => {
  visibility(state);
  document.dispatchEvent(new Event('visibilitychange'));
};

afterEach(() => visibility('visible'));

describe('visibility in a browser', () => {
  it('runs at once while the tab is shown', () => {
    const run = vi.fn();
    onceShown(run);
    expect(run).toHaveBeenCalledTimes(1);
  });

  it('waits while the tab is hidden and runs once when it is shown', () => {
    visibility('hidden');
    expect(pageHidden()).toBe(true);
    const run = vi.fn();
    onceShown(run);
    change('hidden');
    expect(run).not.toHaveBeenCalled();
    change('visible');
    change('hidden');
    change('visible');
    expect(run).toHaveBeenCalledTimes(1);
  });

  it('follows every change until the subscription ends', () => {
    const listener = vi.fn();
    const end = subscribeVisibility(listener);
    change('hidden');
    change('visible');
    end();
    change('hidden');
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it('usePageShown follows the tab', () => {
    const { result } = renderHook(() => usePageShown());
    expect(result.current).toBe(true);
    act(() => change('hidden'));
    expect(result.current).toBe(false);
    act(() => change('visible'));
    expect(result.current).toBe(true);
  });
});
