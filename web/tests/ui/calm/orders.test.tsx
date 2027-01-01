// The orders of a list page the hub answers in pages (`src/ui/calm/orders.ts`): the hub's own order compares nothing, an
// order by text puts the rows without one last, and any order but the first reads the further pages, one after the
// other, until the end or a failure.
import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { asGiven, byText, ofWhole, useWholeList } from '../../../src/ui/calm/orders';

const SORTS = [
  { id: 'newest', label: 'Newest first', compare: asGiven },
  { id: 'name', label: 'By name', compare: byText((name: string) => name, 'de') },
];

interface Read {
  readonly hasMore: boolean;
  readonly loading: boolean;
  readonly failed: boolean;
}

function Page(props: { readonly read: Read; readonly loadMore: () => void; readonly also?: boolean }) {
  useWholeList(SORTS, { ...props.read, loadMore: props.loadMore }, props.also);
  return null;
}

describe('the orders of a list page', () => {
  it('keeps the order of the hub, and sorts by a text with the rows without one last', () => {
    expect(['b', '', 'a'].sort(asGiven)).toEqual(['b', '', 'a']);
    expect(['Zug', '', 'Ä', 'b', ''].sort(byText((name) => name, 'de'))).toEqual(['Ä', 'b', 'Zug', '', '']);
  });

  it('marks an order by a text as one of the whole list alone, never that of the hub', () => {
    expect(byText((name: string) => name, 'de').whole).toBe(true);
    expect(ofWhole((a: number, b: number) => b - a).whole).toBe(true);
    expect([1, 3, 2].sort(ofWhole((a, b) => b - a))).toEqual([3, 2, 1]);
    expect('whole' in asGiven).toBe(false);
  });

  it('reads on for another order than the first, never beside a running read, after a failure or past the end', () => {
    const loadMore = vi.fn();
    const at = (read: Read, address = '/page?sort=name') => (
      <MemoryRouter initialEntries={[address]}>
        <Page read={read} loadMore={loadMore} />
      </MemoryRouter>
    );
    const idle = { hasMore: true, loading: false, failed: false };
    // the first order is the hub's, also for an address that names none of the page
    for (const address of ['/page', '/page?sort=newest', '/page?sort=other']) render(at(idle, address)).unmount();
    expect(loadMore).not.toHaveBeenCalled();
    const view = render(at(idle));
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.rerender(at({ ...idle, loading: true }));
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.rerender(at(idle));
    expect(loadMore).toHaveBeenCalledTimes(2);
    view.rerender(at({ ...idle, failed: true }));
    view.rerender(at({ ...idle, hasMore: false }));
    expect(loadMore).toHaveBeenCalledTimes(2);
  });

  it('reads on in the first order as well while the caller needs the whole list', () => {
    const loadMore = vi.fn();
    const read = { hasMore: true, loading: false, failed: false };
    render(
      <MemoryRouter initialEntries={['/page']}>
        <Page read={read} loadMore={loadMore} also />
      </MemoryRouter>,
    );
    expect(loadMore).toHaveBeenCalledTimes(1);
  });
});
