import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { ListCard } from '../../src/ui/design/ListCard';

const nativeObserver = globalThis.ResizeObserver;
const nativeScrollHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
const nativeClientHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');

afterEach(() => {
  cleanup();
  globalThis.ResizeObserver = nativeObserver;
  if (nativeScrollHeight === undefined) delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight;
  else Object.defineProperty(HTMLElement.prototype, 'scrollHeight', nativeScrollHeight);
  if (nativeClientHeight === undefined) delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight;
  else Object.defineProperty(HTMLElement.prototype, 'clientHeight', nativeClientHeight);
});

describe('ListCard', () => {
  it('shows the empty node and no optional header or footer content', () => {
    globalThis.ResizeObserver = undefined as unknown as typeof ResizeObserver;
    render(<ListCard title="Tasks" empty={<p>Nothing here</p>} testId="design.list" />);
    expect(screen.getByTestId('design.list').textContent).toBe('TasksNothing here');
    expect(screen.getByTestId('design.list.rows').className).toBe('dw-lc-rows');
  });

  it('treats null and boolean children as empty while preserving real children', () => {
    globalThis.ResizeObserver = undefined as unknown as typeof ResizeObserver;
    const view = render(
      <ListCard title="Tasks" empty={<p>Nothing here</p>} testId="design.list">
        {null}
        {false}
        {true}
      </ListCard>,
    );
    expect(screen.getByTestId('design.list.rows')).toHaveTextContent('Nothing here');
    view.rerender(
      <ListCard title="Tasks" empty={<p>Nothing here</p>} testId="design.list">
        {null}
        {false}
        <p>One task</p>
      </ListCard>,
    );
    expect(screen.getByTestId('design.list.rows')).toHaveTextContent('One task');
    expect(screen.queryByText('Nothing here')).toBeNull();
  });

  it('marks overflowing rows and follows resize changes', () => {
    let callback: () => void = () => undefined;
    class Observer {
      constructor(next: () => void) {
        callback = next;
      }
      observe() {}
      disconnect() {}
      unobserve() {}
    }
    globalThis.ResizeObserver = Observer as unknown as typeof ResizeObserver;
    let tall = true;
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get: () => (tall ? 600 : 40) });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 100 });
    render(
      <ListCard title="Tasks" fact="2 open" empty="Empty" foot={<button>More</button>} testId="design.list">
        <p>First</p>
      </ListCard>,
    );
    expect(screen.getByTestId('design.list.rows').className).toContain('dw-scrolls');
    expect(screen.getByText('2 open')).not.toBeNull();
    expect(screen.getByRole('button', { name: 'More' })).not.toBeNull();
    tall = false;
    act(callback);
    expect(screen.getByTestId('design.list.rows').className).toBe('dw-lc-rows');
  });
});
