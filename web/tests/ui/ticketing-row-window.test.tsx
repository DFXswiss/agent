// 06-web.md section 5.1: the sliding window of the grouped list and of the table (RowWindow.tsx) – whole windows, the
// move back when the entries become fewer, and no jump forward when they become more again.
import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useRowWindow } from '../../src/ui/screens/tasks/RowWindow';

describe('the row window', () => {
  it('moves by whole windows, back inside fewer entries, and stays there when they become more', () => {
    const view = renderHook(({ total }) => useRowWindow(total, 10), { initialProps: { total: 35 } });
    const at = () => [view.result.current.first, view.result.current.end];
    expect(at()).toEqual([0, 10]);
    expect(view.result.current.previous).toBeNull();
    act(() => view.result.current.next!());
    act(() => view.result.current.next!());
    act(() => view.result.current.next!());
    expect(at()).toEqual([30, 35]);
    expect(view.result.current.next).toBeNull();
    // a filter leaves 15 entries: the window moves back to the last whole window
    view.rerender({ total: 15 });
    expect(at()).toEqual([10, 15]);
    // the filter is cleared: the window stays where it moved back to, it does not jump forward to 30
    view.rerender({ total: 35 });
    expect(at()).toEqual([10, 20]);
    act(() => view.result.current.previous!());
    expect(at()).toEqual([0, 10]);
    view.rerender({ total: 0 });
    expect(at()).toEqual([0, 0]);
  });
});
