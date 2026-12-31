// U-WEB-ui-fresh-reload (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank steht."): a page that reads
// its data on mount reads it again on its interval while visible, when it becomes visible again and after a reconnect
// of the live channel, and on request when the window gets the focus - never while hidden, never after it closed.
import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createStore } from '../../src/core/store';
import { SAME_RETURN_MS, useFreshReload } from '../../src/ui/hooks/useFreshReload';

const visibility = (state: 'visible' | 'hidden') =>
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  visibility('visible');
});

describe('useFreshReload', () => {
  it('reads again on the interval, when visible again and after a reconnect, never while hidden or closed', () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const store = createStore();
    const reload = vi.fn();
    const view = renderHook(({ read }) => useFreshReload(store, read, 1000), { initialProps: { read: reload } });
    expect(reload).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(1000));
    expect(reload).toHaveBeenCalledTimes(1);
    // hidden: neither the interval nor the change of visibility reads
    visibility('hidden');
    act(() => {
      vi.advanceTimersByTime(1000);
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(reload).toHaveBeenCalledTimes(1);
    // visible again: it reads at once
    visibility('visible');
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(reload).toHaveBeenCalledTimes(2);
    // a reconnect of the live channel
    act(() => store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    expect(reload).toHaveBeenCalledTimes(3);
    // the newest closure reads (a page that changed its organization reads the new one), not the first one
    const later = vi.fn();
    view.rerender({ read: later });
    act(() => vi.advanceTimersByTime(1000));
    expect(later).toHaveBeenCalledTimes(1);
    expect(reload).toHaveBeenCalledTimes(3);
    // closed: nothing reads any more
    view.unmount();
    act(() => vi.advanceTimersByTime(5000));
    expect(later).toHaveBeenCalledTimes(1);
  });

  it('reads on the interval what `timed` names, and everything when visible again and after a reconnect', () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const store = createStore();
    const reload = vi.fn();
    const timed = vi.fn();
    renderHook(() => useFreshReload(store, reload, 1000, { timed }));
    act(() => vi.advanceTimersByTime(1000));
    expect([reload.mock.calls.length, timed.mock.calls.length]).toEqual([0, 1]);
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    act(() => store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    expect([reload.mock.calls.length, timed.mock.calls.length]).toEqual([2, 1]);
    visibility('hidden');
    act(() => vi.advanceTimersByTime(1000));
    expect(timed).toHaveBeenCalledTimes(1);
  });

  it('reads when the window gets the focus only when asked to, and never while hidden', () => {
    const store = createStore();
    const plain = vi.fn();
    const plainView = renderHook(() => useFreshReload(store, plain, 60_000));
    act(() => void window.dispatchEvent(new Event('focus')));
    expect(plain).not.toHaveBeenCalled();
    plainView.unmount();
    const focused = vi.fn();
    const view = renderHook(() => useFreshReload(store, focused, 60_000, { focus: true }));
    act(() => void window.dispatchEvent(new Event('focus')));
    expect(focused).toHaveBeenCalledTimes(1);
    visibility('hidden');
    act(() => void window.dispatchEvent(new Event('focus')));
    expect(focused).toHaveBeenCalledTimes(1);
    // closed: the focus reads no more
    visibility('visible');
    view.unmount();
    act(() => void window.dispatchEvent(new Event('focus')));
    expect(focused).toHaveBeenCalledTimes(1);
  });

  it('reads once for one return to the page that fires both the change of visibility and the focus', () => {
    const store = createStore();
    const start = Date.now();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(start);
    const focused = vi.fn();
    renderHook(() => useFreshReload(store, focused, 60_000, { focus: true }));
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
      window.dispatchEvent(new Event('focus'));
    });
    expect(focused).toHaveBeenCalledTimes(1);
    // a later return is a read of its own
    clock.mockReturnValue(start + SAME_RETURN_MS);
    act(() => void window.dispatchEvent(new Event('focus')));
    expect(focused).toHaveBeenCalledTimes(2);
    // without `focus` every change of visibility reads, as before
    const plain = vi.fn();
    renderHook(() => useFreshReload(store, plain, 60_000));
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(plain).toHaveBeenCalledTimes(2);
  });
});
