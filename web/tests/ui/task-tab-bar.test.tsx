// The tab bar of the task and session pages (`screens/task/Tabs.tsx`) in a browser without `ResizeObserver`: the cue of
// a bar wider than its place (06-web.md section 12.3a) is still read on every scroll.
import { act, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Tabs } from '../../src/ui/screens/task/Tabs';

afterEach(() => vi.unstubAllGlobals());

describe('a tab bar in a browser without ResizeObserver', () => {
  it('shows its tabs and fades out the edge with more of them on scroll', () => {
    vi.stubGlobal('ResizeObserver', undefined);
    const tabs = ['Details', 'Chat', 'Sessions'].map((label) => ({ id: label.toLowerCase(), label }));
    const view = render(
      <MemoryRouter initialEntries={['/o/o1/t/t1']}>
        <Tabs tabs={tabs} label="Task" testId="cue" />
      </MemoryRouter>,
    );
    const bar = view.getByTestId('cue');
    expect(view.getAllByRole('link').map((link) => link.textContent)).toEqual(['Details', 'Chat', 'Sessions']);
    expect(bar).not.toHaveAttribute('data-more');
    // jsdom lays nothing out: the bar is told its sizes and scrolled by hand
    Object.defineProperty(bar, 'clientWidth', { value: 300, configurable: true });
    Object.defineProperty(bar, 'scrollWidth', { value: 500, configurable: true });
    act(() => {
      bar.dispatchEvent(new Event('scroll'));
    });
    expect(bar).toHaveAttribute('data-more', 'end');
    // the page is left without an error of the observer that is not there
    expect(() => view.unmount()).not.toThrow();
  });
});
