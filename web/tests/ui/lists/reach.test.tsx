// The scroll helper of the web tests (`tests/ui/reach.ts`): a step at the end of a list counts also when the rows are on
// screen and React has not run their effects yet, as on a slow machine. No test of this file clicks before it: in its
// development build React sets `window.event` after a click, where it stays, and then takes every later change for one
// of a click, whose effects it runs at once.
import { act, render, screen } from '@testing-library/react';
import { useLayoutEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, onTestFinished, vi } from 'vitest';
import { WindowedList } from '../../../src/ui/lists/WindowedList';
import { readOn, toEnd, watched } from '../reach';

const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
const Row = ({ item }: { readonly item: string }) => <span data-testid="row">{item}</span>;
const key = (item: string) => item;

/** Holds React up when a change is on screen, for longer than the 5 ms it works at a time: the effects run later. */
function Slow() {
  useLayoutEffect(() => {
    const until = performance.now() + 20;
    while (performance.now() < until);
  });
  return null;
}

it('takes a step at an end whose effects have not run yet', async () => {
  const place = document.body.appendChild(document.createElement('div'));
  const root = createRoot(place);
  onTestFinished(() => {
    act(() => root.unmount());
    place.remove();
  });
  const onLoadMore = vi.fn();
  /** Renders as an answer of the hub does, outside of `act`, and goes on as soon as the change is on screen. */
  const show = async (items: readonly string[]) => {
    const shown = new Promise<void>((resolve) => {
      const observer = new MutationObserver(() => {
        observer.disconnect();
        resolve();
      });
      observer.observe(place, { childList: true, subtree: true });
    });
    env.IS_REACT_ACT_ENVIRONMENT = false;
    root.render(
      <>
        <WindowedList<string>
          listId="notifications"
          items={items}
          getKey={key}
          Row={Row}
          newest="start"
          page={5}
          maxRows={10}
          testId="list"
          hasMore
          onLoadMore={onLoadMore}
        />
        <Slow />
      </>,
    );
    await shown;
    env.IS_REACT_ACT_ENVIRONMENT = true;
  };
  await show(['a', 'b']);
  expect(screen.getAllByTestId('row')).toHaveLength(2);
  expect(watched(screen.getByTestId('list.older'))).toBe(false);
  readOn('list');
  expect(onLoadMore).toHaveBeenCalledTimes(1);
  // the observer of the rows before still watches the end, and has done its step
  await show(['a', 'b', 'c']);
  expect(screen.getAllByTestId('row')).toHaveLength(3);
  expect(watched(screen.getByTestId('list.older'))).toBe(true);
  readOn('list');
  expect(onLoadMore).toHaveBeenCalledTimes(2);
});

it('names a list that does not reach its end', () => {
  render(
    <>
      <ul data-testid="list" data-total="2" />
      <div data-testid="list.older" />
    </>,
  );
  // an end that is watched and brings no row; without the limit of `toEnd` the step after it ends the loop, which no
  // time limit of the test could
  let steps = 0;
  const observer = new IntersectionObserver(() => {
    steps += 1;
    if (steps > 60) throw new Error('a step after the limit');
  });
  onTestFinished(() => observer.disconnect());
  observer.observe(screen.getByTestId('list.older'));
  expect(() => toEnd('list')).toThrow('list does not reach its end');
  expect(steps).toBe(60);
});
